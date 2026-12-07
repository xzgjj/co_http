// 聊天业务核心（回调版与协程版共用，保证"统一设计"）：
//   - 消息环形缓冲 + 绝对序号；
//   - chat_hub：长轮询等待者订阅/广播（回调与协程都用 callback<> 唤醒）；
//   - 静态文件启动加载；
//   - /send、/recv 的纯函数式校验与切片，不依赖具体服务器实现。
#pragma once

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <ctime>
#include <deque>
#include <fcntl.h>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <sqlite3.h>
#include <string>
#include <string_view>
#include <unistd.h>
#include <utility>
#include <vector>

#include "co_http/io_context.hpp"
#include "co_http/reflect.hpp"
#include "co_http/file_utils.hpp"
#include "co_http/http_delivery.hpp"

namespace chat {

struct Message {
    std::string user;
    std::string content;
    REFLECT(user, content);
};

struct RecvParams {
    uint32_t first;
    REFLECT(first);
};

// 长轮询等待者：respond 恰好执行一次（publish 或超时）。
struct waiter {
    callback<> respond;
    stop_source timer_stop;
    bool done = false;
};

// 持久化接口（SQLite）：实现放在 hub 之后。
inline bool storage_enabled();
inline std::optional<uint64_t> persist_message(Message const &msg);
inline bool init_storage(std::string const &path, int busy_timeout_ms = 5000, int sync_interval_ms = 0);
inline void load_storage_into_hub(class hub &h);

// 发布结果：供 HTTP/WS 映射状态码（存储失败不能只写内存）。
enum class publish_result : uint8_t { ok, invalid, storage_error };

// hub 的环形缓冲条目：id 是 SQLite 主键（纯内存模式为 0）。
// WS/长轮询/SSE 都只消费 hub_entry，因此多进程下无需额外补丁。
struct hub_entry {
    uint64_t id = 0;
    Message msg;
};

struct hub {
    std::deque<hub_entry> messages;
    size_t base = 0; // messages[0] 的本地绝对序号（无持久化时使用）
    size_t capacity = 1000;
    uint64_t last_seen_id = 0; // 已进入本地 hub 的最大 SQLite id
    std::vector<std::weak_ptr<waiter>> waiters;
    // 唯一发布出口的回调：应用层把它桥接到 ws_hub::broadcast。
    std::function<void(Message const &)> on_message;

    [[nodiscard]] size_t next_index() const {
        return base + messages.size();
    }

    void append(Message msg) {
        append(hub_entry{0, std::move(msg)});
    }

    void append(hub_entry entry) {
        last_seen_id = std::max(last_seen_id, entry.id);
        messages.push_back(std::move(entry));
        while (messages.size() > capacity) {
            messages.pop_front();
            ++base;
        }
    }

    std::string slice_json(size_t since) const {
        if (since < base) {
            since = base;
        }
        std::vector<Message> out;
        for (size_t i = since; i < next_index(); ++i) {
            out.push_back(messages[i - base].msg);
        }
        return reflect::json_encode(out);
    }

    // 订阅一次长轮询：返回 waiter，由调用方设置 respond 与超时。
    std::shared_ptr<waiter> subscribe(callback<> respond) {
        auto state = std::make_shared<waiter>();
        state->respond = std::move(respond);
        waiters.push_back(state);
        return state;
    }

    void notify_waiters() {
        auto old = std::move(waiters);
        waiters.clear();
        for (auto &weak : old) {
            auto state = weak.lock();
            if (!state || state->done) {
                continue;
            }
            state->done = true;
            state->timer_stop.request_stop();
            io_context::get().post([state] { state->respond(); });
        }
    }

    // 从 SQLite 按 id > after 补齐；每批最多 capacity 条，下一次从新
    // last_seen_id 继续。返回本次进入内存的条数。
    size_t sync_from_db(uint64_t after);

    // 唯一发布出口。存储模式：先 INSERT，再按 id 补齐（包含自己这条）；
    // INSERT 失败返回 storage_error，调用方必须拒绝，而不是只写内存。
    publish_result publish(Message msg) {
        if (storage_enabled()) {
            auto id = persist_message(msg);
            if (!id) {
                return publish_result::storage_error;
            }
            size_t guard = 0;
            while (last_seen_id < *id && guard++ < 64) {
                if (sync_from_db(last_seen_id) == 0) {
                    break;
                }
            }
            return publish_result::ok;
        }
        append(hub_entry{0, std::move(msg)});
        if (on_message) {
            on_message(messages.back().msg);
        }
        notify_waiters();
        return publish_result::ok;
    }
};

inline hub &get_hub() {
    static hub instance;
    return instance;
}

// ---------------- 可选持久化（SQLite）实现 ----------------
// 设置 CHAT_DB=<path> 时启用：所有 worker 共享同一 SQLite，WAL + busy_timeout。
// SQL 写失败作为 storage_error 上抛成 503，不降级为“只写内存”。

inline int g_sync_interval_ms = 0;

struct store {
    sqlite3 *db = nullptr;

    [[nodiscard]] bool is_open() const {
        return db != nullptr;
    }

    bool open(std::string const &path, int busy_timeout_ms) {
        if (sqlite3_open_v2(path.c_str(), &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX,
                            nullptr) != SQLITE_OK) {
            std::fprintf(stderr, "[chat] sqlite open failed: %s\n", sqlite3_errmsg(db));
            if (db) {
                sqlite3_close(db);
                db = nullptr;
            }
            return false;
        }
        if (busy_timeout_ms > 0) {
            sqlite3_busy_timeout(db, busy_timeout_ms);
        }
        char *err = nullptr;
        // 多 worker 同时首次创建库时，WAL 切换可能短暂 SQLITE_BUSY；
        // busy_timeout 对 PRAGMA 不总是生效，这里做有上限重试。
        int rc = SQLITE_BUSY;
        for (int attempt = 0; attempt < 50; ++attempt) {
            err = nullptr;
            rc = sqlite3_exec(db, "PRAGMA journal_mode=WAL;", nullptr, nullptr, &err);
            if (rc == SQLITE_OK) {
                break;
            }
            if (err) {
                sqlite3_free(err);
                err = nullptr;
            }
            if (rc != SQLITE_BUSY && rc != SQLITE_LOCKED) {
                break;
            }
            usleep(20000);
        }
        const char *sql = "PRAGMA synchronous=NORMAL;"
                          "CREATE TABLE IF NOT EXISTS messages ("
                          "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
                          "  user TEXT NOT NULL,"
                          "  content TEXT NOT NULL,"
                          "  ts INTEGER NOT NULL"
                          ");";
        if (rc == SQLITE_OK) {
            rc = sqlite3_exec(db, sql, nullptr, nullptr, &err);
        }
        if (rc != SQLITE_OK) {
            std::fprintf(stderr, "[chat] sqlite init failed: %s\n", err ? err : "?");
            sqlite3_free(err);
            sqlite3_close(db);
            db = nullptr;
            return false;
        }
        return true;
    }

    // 返回新行 id；失败返回 nullopt（由调用方映射 503）。
    std::optional<uint64_t> append(Message const &msg) {
        if (!db) {
            return std::nullopt;
        }
        sqlite3_stmt *stmt = nullptr;
        if (sqlite3_prepare_v2(db, "INSERT INTO messages(user, content, ts) VALUES(?,?,?);", -1, &stmt, nullptr) !=
            SQLITE_OK) {
            std::fprintf(stderr, "[chat] sqlite prepare failed: %s\n", sqlite3_errmsg(db));
            return std::nullopt;
        }
        sqlite3_bind_text(stmt, 1, msg.user.c_str(), -1, SQLITE_TRANSIENT);
        sqlite3_bind_text(stmt, 2, msg.content.c_str(), -1, SQLITE_TRANSIENT);
        sqlite3_bind_int64(stmt, 3, static_cast<sqlite3_int64>(std::time(nullptr)));
        int rc = sqlite3_step(stmt);
        if (rc != SQLITE_DONE) {
            std::fprintf(stderr, "[chat] sqlite insert failed (%d): %s\n", rc, sqlite3_errmsg(db));
            sqlite3_finalize(stmt);
            return std::nullopt;
        }
        sqlite3_finalize(stmt);
        return static_cast<uint64_t>(sqlite3_last_insert_rowid(db));
    }

    std::vector<hub_entry> load_after(uint64_t after, size_t limit) {
        std::vector<hub_entry> out;
        if (!db) {
            return out;
        }
        sqlite3_stmt *stmt = nullptr;
        if (sqlite3_prepare_v2(db,
                               "SELECT id, user, content FROM messages "
                               "WHERE id > ? ORDER BY id LIMIT ?;",
                               -1, &stmt, nullptr) != SQLITE_OK) {
            std::fprintf(stderr, "[chat] sqlite load failed: %s\n", sqlite3_errmsg(db));
            return out;
        }
        sqlite3_bind_int64(stmt, 1, static_cast<sqlite3_int64>(after));
        sqlite3_bind_int64(stmt, 2, static_cast<sqlite3_int64>(limit));
        while (sqlite3_step(stmt) == SQLITE_ROW) {
            auto text = [](sqlite3_stmt *s, int col) {
                auto *p = reinterpret_cast<char const *>(sqlite3_column_text(s, col));
                return std::string(p ? p : "");
            };
            hub_entry entry;
            entry.id = static_cast<uint64_t>(sqlite3_column_int64(stmt, 0));
            entry.msg.user = text(stmt, 1);
            entry.msg.content = text(stmt, 2);
            out.push_back(std::move(entry));
        }
        sqlite3_finalize(stmt);
        return out;
    }

    std::vector<hub_entry> load_recent(size_t limit) {
        std::vector<hub_entry> out;
        if (!db) {
            return out;
        }
        sqlite3_stmt *stmt = nullptr;
        if (sqlite3_prepare_v2(db,
                               "SELECT id, user, content FROM messages "
                               "ORDER BY id DESC LIMIT ?;",
                               -1, &stmt, nullptr) != SQLITE_OK) {
            std::fprintf(stderr, "[chat] sqlite load failed: %s\n", sqlite3_errmsg(db));
            return out;
        }
        sqlite3_bind_int64(stmt, 1, static_cast<sqlite3_int64>(limit));
        while (sqlite3_step(stmt) == SQLITE_ROW) {
            auto text = [](sqlite3_stmt *s, int col) {
                auto *p = reinterpret_cast<char const *>(sqlite3_column_text(s, col));
                return std::string(p ? p : "");
            };
            hub_entry entry;
            entry.id = static_cast<uint64_t>(sqlite3_column_int64(stmt, 0));
            entry.msg.user = text(stmt, 1);
            entry.msg.content = text(stmt, 2);
            out.push_back(std::move(entry));
        }
        sqlite3_finalize(stmt);
        std::reverse(out.begin(), out.end());
        return out;
    }

    ~store() {
        if (db) {
            sqlite3_close(db);
            db = nullptr;
        }
    }
};

inline store &get_store() {
    static store instance;
    return instance;
}

inline bool storage_enabled() {
    return get_store().is_open();
}

inline std::optional<uint64_t> persist_message(Message const &msg) {
    if (!storage_enabled()) {
        return std::nullopt;
    }
    return get_store().append(msg);
}

inline bool init_storage(std::string const &path, int busy_timeout_ms, int sync_interval_ms) {
    g_sync_interval_ms = std::max(0, sync_interval_ms);
    if (path.empty()) {
        return false;
    }
    return get_store().open(path, busy_timeout_ms);
}

inline void load_storage_into_hub(hub &h) {
    if (!storage_enabled()) {
        return;
    }
    // 按 id 升序加载最近 1000 条；超出容量时 hub 自己保留尾部。
    for (auto &entry : get_store().load_recent(1000)) {
        h.append(std::move(entry));
    }
}

inline size_t hub::sync_from_db(uint64_t after) {
    if (!storage_enabled()) {
        return 0;
    }
    auto rows = get_store().load_after(after, capacity);
    size_t count = 0;
    for (auto &entry : rows) {
        if (entry.id <= last_seen_id) {
            continue;
        }
        Message msg = entry.msg;
        append(std::move(entry));
        if (on_message) {
            on_message(msg);
        }
        ++count;
    }
    if (count > 0) {
        notify_waiters();
    }
    return count;
}

// 启动周期补齐：每个事件循环一个；stop 由调用方在退出时触发。
inline void start_storage_sync(stop_source &stop) {
    if (!storage_enabled() || g_sync_interval_ms <= 0) {
        return;
    }
    // 用函数静态对象保存可重排的回调，避免 shared_ptr 自引用造成永久泄漏。
    static std::function<void()> tick;
    tick = [&stop] {
        try {
            get_hub().sync_from_db(get_hub().last_seen_id);
        } catch (std::exception const &e) {
            std::fprintf(stderr, "[chat] storage sync failed: %s\n", e.what());
        }
        io_context::get().set_timeout(std::chrono::milliseconds(g_sync_interval_ms), tick, stop);
    };
    io_context::get().set_timeout(std::chrono::milliseconds(g_sync_interval_ms), tick, stop);
}

// ---------------- 静态文件 ----------------

// 静态资源（含 ETag / Last-Modified，供条件请求与压缩协商使用）
using static_file = static_asset;

inline std::map<std::string, static_file> &static_files() {
    static std::map<std::string, static_file> files;
    return files;
}

inline void load_static_file(std::string const &path, std::string const &url, std::string const &content_type) {
    try {
        std::string content = file_get_content(path);
        int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
        static_files()[url] = {content, content_type, make_etag(content), http_date_from_time(std::time(nullptr)), fd};
    } catch (std::exception const &e) {
        std::fprintf(stderr, "[chat] load '%s' failed: %s\n", path.c_str(), e.what());
    }
}

inline static_file const *find_static(std::string_view url) {
    auto it = static_files().find(std::string(url));
    if (it == static_files().end()) {
        return nullptr;
    }
    return &it->second;
}

// ---------------- /send、/recv 的纯逻辑 ----------------

inline publish_result send_message(std::string_view json_body) {
    Message msg;
    std::error_code ec;
    if (!reflect::json_decode(json_body, msg, ec)) {
        return publish_result::invalid;
    }
    if (msg.user.empty() || msg.user.size() > 64 || msg.content.empty() || msg.content.size() > 4096) {
        return publish_result::invalid;
    }
    return get_hub().publish(std::move(msg));
}

enum class recv_result { ok, invalid };

// 解析 /recv 请求；成功时 since 为游标。返回 ok 表示参数合法（不代表有增量）。
inline recv_result parse_recv(std::string_view json_body, size_t &since) {
    RecvParams params{};
    std::error_code ec;
    if (!reflect::json_decode(json_body, params, ec)) {
        return recv_result::invalid;
    }
    since = params.first;
    auto &h = get_hub();
    if (since > h.next_index() || since < h.base) {
        return recv_result::invalid;
    }
    return recv_result::ok;
}

inline std::string recv_slice(size_t since) {
    return get_hub().slice_json(since);
}

inline bool recv_immediate(size_t since) {
    return since < get_hub().next_index();
}

// 解析 query 里的游标参数（如 "first=12" / "since=3"），非法或缺失返回 0。
inline size_t parse_cursor_query(std::string_view query, std::string_view name = "first") {
    size_t pos = 0;
    while (pos < query.size()) {
        size_t end = query.find('&', pos);
        if (end == std::string_view::npos) {
            end = query.size();
        }
        std::string_view pair = query.substr(pos, end - pos);
        size_t eq = pair.find('=');
        if (eq != std::string_view::npos && pair.substr(0, eq) == name) {
            std::string_view value = pair.substr(eq + 1);
            size_t number = 0;
            bool digits = !value.empty();
            for (char c : value) {
                if (c < '0' || c > '9') {
                    digits = false;
                    break;
                }
                number = number * 10 + static_cast<size_t>(c - '0');
            }
            if (digits) {
                return number;
            }
            return 0;
        }
        pos = end + 1;
    }
    return 0;
}

// 注册一个长轮询等待者（respond 由调用方决定如何"完成响应"）。
inline std::shared_ptr<waiter> subscribe_long_poll(callback<> respond) {
    return get_hub().subscribe(std::move(respond));
}

} // namespace chat
