// 每连接有界 WebSocket 发送队列（SPEC-A）。
//
// 设计约束：
//   - 只入队，不做 write / co_await，广播方永远不会被慢客户端阻塞；
//   - 字节上限是唯一硬边界，不限制帧数；
//   - pong 走独立优先队列；close 是终止项，数据排空后再写；
//   - 单线程事件循环使用，无锁。
#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <optional>
#include <string>
#include <utility>

#include "co_http/metrics.hpp"
#include "co_http/realtime.hpp"

enum class ws_slow_policy : uint8_t { close, drop_oldest };

enum class ws_push_result : uint8_t { accepted, overflow };

struct ws_out_item {
    std::string frame;
    bool control = false;
    bool close_after = false;
};

class ws_outbox {
  public:
    ws_outbox(size_t max_bytes, ws_slow_policy policy, std::function<void(bool)> wake = {})
        : m_max_bytes(max_bytes), m_policy(policy), m_wake(std::move(wake)) {}

    ws_outbox(ws_outbox const &) = delete;
    ws_outbox &operator=(ws_outbox const &) = delete;

    ~ws_outbox() {
        adjust_global_bytes(-static_cast<long long>(m_bytes));
    }

    // 只入队；overflow 表示调用方应关闭连接。
    ws_push_result push(std::string frame, bool control) {
        if (m_close_queued) {
            return ws_push_result::overflow;
        }
        if (m_bytes + frame.size() > m_max_bytes) {
            ++metrics().ws_outbox_overflow_total;
            if (m_policy == ws_slow_policy::close) {
                clear_data();
                request_close(1013);
                ++metrics().ws_slow_closed_total;
                return ws_push_result::overflow;
            }
            while (!m_data.empty() && m_bytes + frame.size() > m_max_bytes) {
                pop_data_front();
            }
            if (m_bytes + frame.size() > m_max_bytes) {
                clear_data();
                request_close(1013);
                ++metrics().ws_slow_closed_total;
                return ws_push_result::overflow;
            }
        }
        auto &queue = control ? m_control : m_data;
        queue.push_back(ws_out_item{std::move(frame), control, false});
        add_bytes(queue.back().frame.size());
        wake(false);
        return ws_push_result::accepted;
    }

    // 终止标志：数据排空后写 close；同时唤醒读协程让写循环先 flush。
    void request_close(uint16_t code) {
        if (m_close_queued) {
            return;
        }
        std::string payload(2, '\0');
        payload[0] = static_cast<char>((code >> 8) & 0xFF);
        payload[1] = static_cast<char>(code & 0xFF);
        std::string frame = realtime::ws_encode_frame(realtime::ws_close, payload);
        // close 也必须计入上限。若当前队列已满，先清数据，保证终止帧能放下。
        if (m_bytes + frame.size() > m_max_bytes) {
            clear_data();
        }
        if (m_bytes + frame.size() > m_max_bytes) {
            size_t dropped = m_bytes;
            m_control.clear();
            m_bytes = 0;
            adjust_global_bytes(-static_cast<long long>(dropped));
        }
        add_bytes(frame.size());
        m_close_item = ws_out_item{std::move(frame), true, true};
        m_close_queued = true;
        wake(true);
    }

    // pong 优先，其次数据，最后 close；空则 nullopt。
    std::optional<ws_out_item> pop() {
        if (!m_control.empty()) {
            auto item = std::move(m_control.front());
            m_control.pop_front();
            sub_bytes(item.frame.size());
            return item;
        }
        if (!m_data.empty()) {
            auto item = std::move(m_data.front());
            m_data.pop_front();
            sub_bytes(item.frame.size());
            return item;
        }
        if (m_close_item && !m_close_emitted) {
            m_close_emitted = true;
            auto item = std::move(*m_close_item);
            m_close_item.reset();
            sub_bytes(item.frame.size());
            return item;
        }
        return std::nullopt;
    }

    [[nodiscard]] bool empty() const noexcept {
        return m_control.empty() && m_data.empty() && !m_close_item;
    }
    [[nodiscard]] size_t bytes() const noexcept {
        return m_bytes;
    }
    [[nodiscard]] bool closing() const noexcept {
        return m_close_queued;
    }
    [[nodiscard]] size_t max_bytes() const noexcept {
        return m_max_bytes;
    }

    void clear_data() noexcept {
        size_t removed = 0;
        for (auto const &item : m_data) {
            removed += item.frame.size();
        }
        m_data.clear();
        m_bytes -= removed;
        adjust_global_bytes(-static_cast<long long>(removed));
    }

  private:
    void pop_data_front() {
        if (m_data.empty()) {
            return;
        }
        size_t n = m_data.front().frame.size();
        m_data.pop_front();
        m_bytes -= n;
        adjust_global_bytes(-static_cast<long long>(n));
    }

    void add_bytes(size_t n) {
        m_bytes += n;
        adjust_global_bytes(static_cast<long long>(n));
    }

    void sub_bytes(size_t n) {
        if (n > m_bytes) {
            n = m_bytes;
        }
        m_bytes -= n;
        adjust_global_bytes(-static_cast<long long>(n));
    }

    void adjust_global_bytes(long long delta) {
        if (delta == 0) {
            return;
        }
        auto &m = metrics();
        m.ws_outbox_bytes.fetch_add(delta);
        // 峰值按“单连接 outbox 的最大值”统计，保证不超过配置上限；
        // 总字节数仍由 ws_outbox_bytes 表示所有连接之和。
        auto now = static_cast<long long>(m_bytes);
        auto peak = m.ws_outbox_peak_bytes.load();
        while (now > peak && !m.ws_outbox_peak_bytes.compare_exchange_weak(peak, now)) {
        }
    }

    void wake(bool closing) {
        if (m_wake) {
            m_wake(closing);
        }
    }

    size_t m_max_bytes;
    ws_slow_policy m_policy;
    std::function<void(bool)> m_wake;
    std::deque<ws_out_item> m_data;
    std::deque<ws_out_item> m_control;
    std::optional<ws_out_item> m_close_item;
    size_t m_bytes = 0;
    bool m_close_queued = false;
    bool m_close_emitted = false;
};
