# 测试说明

本文档只描述测试入口、覆盖范围与运行方式；设计文档与阶段总结不入库（本地放在 `notes/`）。

## 目录

| 路径 | 内容 |
|---|---|
| `tests/harness.py` | 黑盒夹具：拉起服务器、原始 socket 收发 |
| `tests/unit/` | C++ 单元测试（HTTP 编解码、时间轮、SSE/WS 协议） |
| `tests/test_p0_stability.py` | 崩溃与资源耗尽回归 |
| `tests/test_p1_protocol.py` | HTTP/1.1 协议正确性 |
| `tests/test_p3_delivery.py` | 静态交付、ETag/304、gzip、sendfile |
| `tests/test_p4_persistence.py` | SQLite 持久化与重启恢复 |
| `tests/test_p4_realtime.py` | SSE / WebSocket（**仅协程版**） |
| `tests/test_p4_multiprocess.py` | `SO_REUSEPORT` 多进程实验 |
| `tests/test_p5_frontend.py` | 前端接线与无第三方 CDN |
| `tests/test_p5_tls.py` | TLS 握手与 HTTPS 访问 |
| `tests/stress.py` | 连接与吞吐压测 |

## 运行

```bash
# 构建 + 单元测试 + 两版黑盒 + ASan + 压测
python3 tools/ci.py ci

# 单独一步
python3 tools/ci.py build
python3 tools/ci.py test
python3 tools/ci.py asan
python3 tools/ci.py stress

# 本地全量脚本（含多进程）
bash tests/run_all.sh
```

回调版已冻结 SSE/WebSocket（`/events`、`/ws` 返回 501），实时推送用例只对
`chat_server_co` 运行。ASan 构建会跳过 `EMFILE` 用例：Sanitizer 运行时自身
依赖文件描述符，刻意耗尽 fd 会让它 `CHECK` 退出，这不是服务端问题。
