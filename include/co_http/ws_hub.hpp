// WebSocket 广播注册表（两版服务器共用）：
//   - 每个连接注册一个 push(text)：只把编码后的帧放进该连接的有界 outbox；
//   - broadcast 只遍历订阅者并入队，不执行写 syscall / co_await；
//   - 单线程事件循环下无锁；订阅者用 weak_ptr 管理生命周期。
#pragma once

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "co_http/metrics.hpp"
#include "co_http/ws_outbox.hpp"

struct ws_subscriber {
    std::function<bool(std::string)> push; // false = 该连接 outbox 溢出
    std::function<void()> closed;
    bool active = true;
};

struct ws_hub {
    std::vector<std::weak_ptr<ws_subscriber>> clients;
    size_t max_bytes = 1u << 20;
    ws_slow_policy policy = ws_slow_policy::close;

    void configure(size_t outbox_max_bytes, ws_slow_policy slow_policy) {
        max_bytes = outbox_max_bytes;
        policy = slow_policy;
    }

    std::shared_ptr<ws_subscriber> add(std::function<bool(std::string)> push, std::function<void()> closed = {}) {
        auto sub = std::make_shared<ws_subscriber>();
        sub->push = std::move(push);
        sub->closed = std::move(closed);
        clients.push_back(sub);
        ++metrics().ws_clients_gauge;
        return sub;
    }

    void remove(ws_subscriber *which) {
        if (!which) {
            return;
        }
        for (auto it = clients.begin(); it != clients.end(); ++it) {
            auto sub = it->lock();
            if (sub.get() == which) {
                clients.erase(it);
                if (sub->active) {
                    sub->active = false;
                    --metrics().ws_clients_gauge;
                }
                return;
            }
        }
    }

    // 广播给除 except 外的所有在线 WS 客户端；返回成功入队数。
    size_t broadcast(std::string const &text, ws_subscriber *except = nullptr) {
        ++metrics().ws_broadcast_total;
        metrics().ws_broadcast_bytes += text.size();

        auto old = std::move(clients);
        clients.clear();
        size_t delivered = 0;
        for (auto &weak : old) {
            auto sub = weak.lock();
            if (!sub) {
                // 已析构但未来得及 remove：这里补记一次 gauge。
                --metrics().ws_clients_gauge;
                continue;
            }
            if (!sub->active) {
                --metrics().ws_clients_gauge;
                continue;
            }
            clients.push_back(sub);
            if (sub.get() != except && sub->push(text)) {
                ++delivered;
            }
        }
        return delivered;
    }

    [[nodiscard]] size_t size() const {
        size_t count = 0;
        for (auto &weak : clients) {
            if (!weak.expired()) {
                ++count;
            }
        }
        return count;
    }
};

inline ws_hub &ws_clients() {
    static ws_hub instance;
    return instance;
}

// 从环境变量读取 SPEC-A 配置并写入全局 ws_hub。
// 返回 false 时 err 给出启动期错误；调用方应直接启动失败。
inline bool configure_ws_from_env(size_t max_body, std::string &err) {
    size_t floor = std::max(max_body, static_cast<size_t>(1u << 20));
    size_t outbox = floor;
    if (char const *v = std::getenv("WS_OUTBOX_MAX_BYTES"); v && *v) {
        try {
            outbox = static_cast<size_t>(std::stoull(v));
        } catch (std::exception const &) {
            err = "WS_OUTBOX_MAX_BYTES is not a valid size";
            return false;
        }
    }
    if (outbox < floor) {
        err = "WS_OUTBOX_MAX_BYTES must be >= max(MAX_BODY, 1 MiB)";
        return false;
    }
    auto policy = ws_slow_policy::close;
    if (char const *v = std::getenv("WS_SLOW_POLICY"); v && *v) {
        std::string text(v);
        if (text == "drop_oldest") {
            policy = ws_slow_policy::drop_oldest;
        } else if (text != "close") {
            err = "WS_SLOW_POLICY must be close or drop_oldest";
            return false;
        }
    }
    ws_clients().configure(outbox, policy);
    return true;
}
