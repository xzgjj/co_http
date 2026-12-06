#pragma once
// ============================================================================
// 回调版 SSE / WebSocket 流式状态机（已冻结，仅作教学参考）
//
// 迁移说明：
//   - 本文件内容已从 include/co_http/http_server.hpp 原样迁出；
//   - 用 #if 0 / #endif 冻结，永不参与编译，也不被任何源文件包含；
//   - 现行实时推送实现统一在协程版 include/co_http/co_http_server.hpp；
//   - 回调版只保留 HTTP/1.1 基线（含长轮询），/events 与 /ws 返回 501。
//
// 恢复参考：删除下面的 #if 0 / #endif，把三段内容分别并回 http_request、
// http_connection_handler，并在路由中重新注册 /events 与 /ws。
// ============================================================================
#if 0

// ---- 1) http_request 内的流式标记 ----

        // 实时推送：SSE / WebSocket 会把连接从"请求-响应"切成流式模式。
        enum class stream_kind { none, sse, websocket };
        stream_kind m_stream = stream_kind::none;
        std::string m_ws_accept;
        size_t m_sse_cursor = 0;

        void begin_sse(size_t cursor) {
            m_stream = stream_kind::sse;
            m_sse_cursor = cursor;
        }
        void begin_websocket(std::string accept) {
            m_stream = stream_kind::websocket;
            m_ws_accept = std::move(accept);
        }


// ---- 2) http_connection_handler 内的流式状态字段 ----

        // 流式（SSE / WebSocket）状态
        bool m_streaming = false;
        std::string m_stream_out; // 当前流式写缓冲（必须活到写出完成）
        std::string m_ws_buf;     // WebSocket 接收帧缓冲
        size_t m_sse_cursor = 0;
        std::deque<std::pair<std::string, bool>> m_ws_out; // {frame, close_after}
        std::shared_ptr<ws_subscriber> m_ws_sub;
        stop_source m_ws_read_stop;
        bool m_ws_reading = false;
        bool m_ws_writing = false;


// ---- 3) 流式写与 SSE / WebSocket 状态机 ----

        // ---------------- 流式推送（SSE / WebSocket） ----------------

        void start_stream() {
            if (m_dead) {
                return;
            }
            if (m_request.m_stream == http_request::stream_kind::sse) {
                return start_sse();
            }
            if (m_request.m_stream == http_request::stream_kind::websocket) {
                return start_websocket();
            }
            close_conn();
        }

        // 流式写：把待写数据留在成员里（异步写出期间保持有效）。
        void stream_write(std::string data, callback<> done) {
            m_stream_out = std::move(data);
            do_write(bytes_const_view{m_stream_out.data(), m_stream_out.size()},
                     std::move(done));
        }

        void start_sse() {
            m_streaming = true;
            ++metrics().sse_total;
            m_sse_cursor = m_request.m_sse_cursor;
            stream_write(realtime::sse_response_head(),
                         [self = shared_from_this()] { self->sse_replay(); });
        }

        // 连接建立后先重放历史（≤1000 条），再进入"新消息 + 心跳"订阅循环。
        void sse_replay() {
            if (m_dead) {
                return;
            }
            auto &hub = chat::get_hub();
            if (m_sse_cursor < hub.next_index()) {
                std::string chunk = realtime::sse_event(chat::recv_slice(m_sse_cursor));
                m_sse_cursor = hub.next_index();
                stream_write(std::move(chunk),
                             [self = shared_from_this()] { self->sse_subscribe(); });
                return;
            }
            sse_subscribe();
        }

        // 每次订阅只等待一次 publish 或心跳；被唤醒后写数据，再订阅下一轮。
        void sse_subscribe() {
            if (m_dead) {
                return;
            }
            std::weak_ptr<http_connection_handler> holder = shared_from_this();
            auto state = chat::subscribe_long_poll([holder] {
                auto conn = holder.lock();
                if (!conn || conn->m_dead) {
                    return;
                }
                conn->sse_pump();
            });
            state->timer_stop = stop_source::make();
            io_context::get().set_timeout(
                std::chrono::milliseconds(m_server->m_conf.sse_heartbeat_ms),
                [state] {
                    if (state->done) {
                        return;
                    }
                    state->done = true;
                    io_context::get().post([state] { state->respond(); });
                },
                state->timer_stop);
        }

        void sse_pump() {
            if (m_dead) {
                return;
            }
            auto &hub = chat::get_hub();
            std::string chunk;
            if (m_sse_cursor < hub.next_index()) {
                chunk = realtime::sse_event(chat::recv_slice(m_sse_cursor));
                m_sse_cursor = hub.next_index();
            } else {
                chunk = realtime::sse_comment("ping");
            }
            stream_write(std::move(chunk),
                         [self = shared_from_this()] { self->sse_subscribe(); });
        }

        void start_websocket() {
            m_streaming = true;
            ++metrics().ws_total;
            m_ws_sub = ws_clients().add([self = shared_from_this()](std::string text) {
                self->ws_enqueue(realtime::ws_text, std::move(text), false);
            });
            stream_write(realtime::ws_101_response(m_request.m_ws_accept),
                         [self = shared_from_this()] { self->ws_read(); });
        }

        // 把一帧放进发送队列；若当前正阻塞在 read，则取消 read 让它先写出去。
        void ws_enqueue(int opcode, std::string payload, bool close_after) {
            if (m_dead) {
                return;
            }
            m_ws_out.emplace_back(realtime::ws_encode_frame(opcode, payload),
                                  close_after);
            if (m_ws_writing) {
                return;
            }
            if (m_ws_reading) {
                m_ws_read_stop.request_stop(); // 唤醒读循环去 flush
                return;
            }
            ws_flush();
        }

        void ws_flush() {
            if (m_dead || m_ws_writing) {
                return;
            }
            if (m_ws_out.empty()) {
                ws_read();
                return;
            }
            m_ws_writing = true;
            auto item = std::move(m_ws_out.front());
            m_ws_out.pop_front();
            stream_write(std::move(item.first),
                         [self = shared_from_this(), close_after = item.second] {
                             self->m_ws_writing = false;
                             if (close_after) {
                                 return self->close_conn();
                             }
                             self->ws_flush();
                         });
        }

        void ws_read() {
            if (m_dead) {
                return;
            }
            m_ws_reading = true;
            m_ws_read_stop = stop_source::make();
            m_conn.async_read(
                m_readbuf,
                [self = shared_from_this()](expected<size_t> ret) {
                    self->m_ws_reading = false;
                    const bool canceled = self->m_ws_read_stop.stop_requested();
                    if (ret.error()) {
                        if (canceled) {
                            return self->ws_flush(); // 被广播唤醒：先发队列
                        }
                        return self->close_conn();
                    }
                    size_t n = ret.value();
                    if (n == 0) {
                        return self->close_conn();
                    }
                    auto view = self->m_readbuf.subspan(0, n);
                    self->m_ws_buf.append(view.data(), view.size());
                    self->ws_handle_frames();
                },
                m_ws_read_stop);
        }

        void ws_handle_frames() {
            if (m_dead) {
                return;
            }
            for (;;) {
                realtime::ws_frame frame;
                int r = realtime::ws_parse_frame(m_ws_buf, frame);
                if (r == 0) {
                    break;
                }
                if (r < 0) {
                    return close_conn();
                }
                if (frame.opcode == realtime::ws_text) {
                    // 聊天消息：发布到共享 hub（SSE/长轮询同样可见），
                    // 回显给自己，并广播给其他 WS 客户端。
                    chat::Message msg;
                    std::error_code ec;
                    if (reflect::json_decode(std::string_view(frame.payload), msg, ec)) {
                        if (!msg.user.empty() && !msg.content.empty()) {
                            chat::get_hub().publish(std::move(msg));
                        }
                    }
                    ws_clients().broadcast(frame.payload, m_ws_sub.get());
                    return ws_enqueue(realtime::ws_text, std::move(frame.payload), false);
                }
                if (frame.opcode == realtime::ws_ping) {
                    return ws_enqueue(realtime::ws_pong, std::move(frame.payload), false);
                }
                if (frame.opcode == realtime::ws_close) {
                    return ws_enqueue(realtime::ws_close, "", true);
                }
            }
            ws_read();
        }


#endif
