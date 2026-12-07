# 测试策略（唯一事实来源）

> 本文是 co_http 测试作用域（Scope）、级别（Level）、运行器（Runner）、参数（Args）与用例计数的唯一事实来源。
> 表内数字由 `tests/support/gen_matrix.py` 从测试源码生成，禁止手改；新增/删除测试后运行 `python3 -m tests.support.gen_matrix --write`。

## 测试矩阵

<!-- TEST-MATRIX:BEGIN -->
| Scope 作用域 | Level 级别 | Runner 运行器 | Args 参数 | Metadata 元数据 |
|---|---|---|---|---|
| `unit/chat` | unit | `ctest` | `ctest --test-dir build -R hub_storage_tests` | cases=4; checks=14; SQLite 主键/增量补齐幂等 |
| `unit/core` | unit | `ctest` | `ctest --test-dir build -R timer_tests` | cases=5; checks=13; 时间轮到期/取消/迁移 |
| `unit/http` | unit | `ctest` | `ctest --test-dir build -R codec_tests` | cases=12; checks=41; HTTP 编解码 |
| `unit/realtime` | unit | `ctest` | `ctest --test-dir build -R realtime_tests` | cases=4; checks=23; SHA1/Base64/帧/SSE 格式 |
| `unit/realtime` | unit | `ctest` | `ctest --test-dir build -R ws_outbox_tests` | cases=7; checks=41; 有界 outbox/控制帧优先/慢消费者策略 |
| `unit/tls` | unit | `ctest` | `ctest --test-dir build -R tls_config_tests` | cases=3; checks=14; SNI 列表/重复 host/ALPN 取值 |
| `unit/co_smoke` | unit | `ctest` | `ctest --test-dir build -R co_smoke` | selftest=1; Task 组合/协程 sleep/线程池自检 |
| `integration/chat` | integration | `python3` | `python3 -m tests.integration.chat.test_chat_persistence -v` | cases=3; SQLite 落库/重启恢复/id 游标 |
| `integration/frontend` | integration | `python3` | `python3 -m tests.integration.frontend.test_frontend -v` | cases=4; 前端接线与无第三方 CDN |
| `integration/http/delivery` | integration | `python3` | `python3 -m tests.integration.http.test_http_delivery -v` | cases=11; ETag/304、gzip、sendfile、writev |
| `integration/http/protocol` | integration | `python3` | `python3 -m tests.integration.http.test_http_protocol -v` | cases=20; HTTP/1.1 方法/头/keep-alive/pipelining |
| `integration/realtime` | integration | `python3` | `python3 -m tests.integration.realtime.test_sse_ws -v` | cases=9; SSE/WS 握手、单发布路径、1007 |
| `integration/realtime/backpressure` | integration | `python3` | `python3 -m tests.integration.realtime.test_ws_backpressure -v` | cases=1; 慢客户端关闭/正常客户端全量/指标 |
| `integration/runtime` | integration | `python3` | `python3 -m tests.integration.runtime.test_multiprocess -v` | cases=3; 共享 SQLite、跨 worker 长轮询/SSE/WS、进程清理 |
| `integration/stability` | integration | `python3` | `python3 -m tests.integration.stability.test_server_stability -v` | cases=13; 崩溃、超限、slowloris、EMFILE |
| `integration/tls` | integration | `python3` | `python3 -m tests.integration.tls.test_tls -v` | cases=4; TLS 握手与 HTTPS |
| `integration/tls/complete` | integration | `python3` | `python3 -m tests.integration.tls.test_wss -v` | cases=5; SNI 双证书/ALPN/WSS/close_notify |
| `perf` | stress | `python3` | `python3 -m tests.perf.stress` | scenario=1; 连接/吞吐压测场景，非 unittest 用例 |
| **合计** | — | — | — | cases=108; checks=146; selftest=1; scenario=1 |
<!-- TEST-MATRIX:END -->

## 目录结构（当前）

```text
tests/
├── __init__.py
├── support/                     # 唯一共享夹具层；不放用例
│   ├── __init__.py
│   ├── harness.py               # 服务器启停、空闲端口、日志、原始 socket
│   ├── certs.py                 # openssl 自签证书生成（TLS/WSS 共用）
│   └── gen_matrix.py            # 本表生成器（从 tools/ 迁入）
├── unit/                        # 白盒：无网络、无子进程
│   ├── chat/test_hub_storage.cpp
│   ├── core/test_timer_wheel.cpp
│   ├── http/test_http_codec.cpp
│   ├── realtime/test_realtime.cpp
│   ├── realtime/test_ws_outbox.cpp
│   └── tls/test_tls_config.cpp
├── integration/                 # 黑盒：单进程或受控多进程
│   ├── http/test_http_protocol.py
│   ├── http/test_http_delivery.py
│   ├── chat/test_chat_persistence.py
│   ├── stability/test_server_stability.py
│   ├── realtime/test_sse_ws.py
│   ├── realtime/test_ws_backpressure.py
│   ├── tls/test_tls.py
│   ├── tls/test_wss.py
│   ├── frontend/test_frontend.py
│   └── runtime/test_multiprocess.py
├── perf/stress.py               # 压测/容量，不作为正确性门禁
└── scripts/                     # 本地批处理与 CI 入口
    ├── ci.py                    # build / test / asan / stress / ci
    ├── run_all.sh
    ├── run_stability.sh
    ├── run_coroutine_parity.sh
    └── run_stress.sh
```

`tests/e2e/` 不再预建：SPEC-C 的跨 worker 用例直接落在 `tests/integration/runtime/`，因为它仍然通过真实 TCP 端口驱动两个 worker，并共享一个临时 DB；不把“进程分流”和“状态共享”拆成两套夹具。

## 分类原则

| 层级 | 允许做什么 | 禁止做什么 | 运行方式 |
|---|---|---|---|
| `unit` | 直接链接被测库；纯内存断言 | 启服务器、连网络、起子进程 | `ctest` |
| `integration` | 启一个服务器；通过 TCP/HTTP/WS 黑盒断言；SPEC-C 用例启两个 worker 并共享临时 DB | 直接改内部状态；并行占同一端口 | `python3 -m ...` |
| `perf` | 压测、容量、延迟分布 | 作为正确性门禁 | `python3 -m tests.perf.stress` |
| `support` | 夹具、证书、矩阵生成 | 放 `test_*` 用例 | 被其他层 import |

## 模块边界

| 模块 | 代码边界 | 测试职责 | 套件 | 不覆盖 |
|---|---|---|---|---|
| core | `io_context`、`timer_context`、`stop_source` | 时间轮到期/取消/迁移、事件循环基础行为 | `unit/core` | HTTP、聊天语义 |
| http | `http_codec`、`http_server`、`co_http_server`、`http_delivery` | 编解码、HTTP/1.1 协议、静态交付、ETag/gzip/sendfile | `unit/http`、`integration/http/protocol`、`integration/http/delivery` | 聊天状态、WS 语义 |
| chat | `chat_business`、`hub_entry`、`store`、`reflect` | 唯一发布出口、SQLite 主键/增量补齐、`/send` `/recv` | `unit/chat`、`integration/chat` | 协议解析细节 |
| stability | 整机服务器、HTTP 边界、资源限制、信号 | 崩溃、超限、slowloris、EMFILE、SIGTERM、长轮询唤醒 | `integration/stability` | 单模块细节 |
| realtime | `realtime`、`ws_hub`、`ws_outbox` | SHA1/帧编解码、SSE 事件、WS 握手/广播/close、有界 outbox 与背压 | `unit/realtime`、`integration/realtime`、`integration/realtime/backpressure` | TLS 握手 |
| tls | `include/co_http/tls.hpp`、OpenSSL | 证书加载、SNI、ALPN、close_notify、WSS | `unit/tls`、`integration/tls` | HTTP/WS 业务语义 |
| frontend | `static/index.html` | 前端接线、无第三方 CDN、WS/SSE 回退 | `integration/frontend` | 真实浏览器 E2E |
| runtime | `chat_server_co`、`chat_server_app`、`chat_server_mp` | 协程自检、多进程 `SO_REUSEPORT`、共享 SQLite 跨 worker 传播、进程清理 | `unit/co_smoke`、`integration/runtime` | 单进程内部细节 |
| perf | 两版服务器 + harness | 连接/吞吐/长轮询唤醒延迟 | `perf` | 正确性断言 |

## 测试文件清单

| 文件 | 职责 | 直接上游（依赖） | 下游（消费方） |
|---|---|---|---|
| `tests/support/harness.py` | 启停服务器、空闲端口、日志、原始 socket | 两版二进制、`static/`、`PORT/CHAT_DB/TLS_*` | 全部 `integration/*`、`perf` |
| `tests/support/certs.py` | 生成自签证书 | `openssl` CLI | `integration/tls` |
| `tests/support/gen_matrix.py` | 生成/校验本表 | `tests/**` 源码、`docs/testing.md` | 文档评审、CI |
| `tests/unit/core/test_timer_wheel.cpp` | 时间轮到期/取消/迁移 | `timer_context` | `ctest` |
| `tests/unit/http/test_http_codec.cpp` | HTTP 编解码 | `http_codec` | `ctest` |
| `tests/unit/realtime/test_realtime.cpp` | SHA1/Base64/帧/SSE 格式 | `realtime` | `ctest` |
| `tests/unit/realtime/test_ws_outbox.cpp` | 有界 outbox、控制帧优先、close 清数据、两种慢消费者策略 | `ws_outbox` / `ws_slow_policy` | `ctest`；SPEC-A |
| `tests/unit/tls/test_tls_config.cpp` | SNI 列表、大小写/重复 host、ALPN 只允许 http/1.1 | `tls_config` / `parse_tls_sni` | `ctest`；SPEC-B |
| `tests/unit/chat/test_hub_storage.cpp` | SQLite 主键、增量补齐幂等、内存环容量 | `chat_business` / `store` | `ctest`；SPEC-C |
| `tests/integration/http/test_http_protocol.py` | HTTP/1.1 方法/头/keep-alive/pipelining | `http_server` / `co_http_server` + 两版 | CI 发布门禁 |
| `tests/integration/http/test_http_delivery.py` | ETag/304、gzip、sendfile、writev | `http_delivery` + `static/` + zlib | CI 发布门禁 |
| `tests/integration/chat/test_chat_persistence.py` | SQLite 落库、重启恢复、id 游标 | `chat_business` / `store` + SQLite | CI；SPEC-C 前提 |
| `tests/integration/stability/test_server_stability.py` | 崩溃、超限、slowloris、EMFILE、信号 | 整机服务器 + 两版 | CI；ASan 门禁 |
| `tests/integration/realtime/test_sse_ws.py` | SSE/WS 握手、单发布路径、广播、1007、close | `realtime` / `ws_hub` + `chat_server_co` | CI 发布门禁 |
| `tests/integration/realtime/test_ws_backpressure.py` | 慢客户端关闭、正常客户端全量、outbox 指标 | `ws_outbox` / `chat_server_co` | CI；SPEC-A |
| `tests/integration/tls/test_tls.py` | TLS 握手与 HTTPS | `include/co_http/tls.hpp` + OpenSSL + 两版 | CI；WSS 前提 |
| `tests/integration/tls/test_wss.py` | SNI 双证书、ALPN、WSS、close_notify、重复 host 启动失败 | `include/co_http/tls.hpp` + OpenSSL + `chat_server_co` | CI；SPEC-B |
| `tests/integration/frontend/test_frontend.py` | 前端接线与无第三方 CDN | `static/index.html` + 两版 | CI 发布门禁 |
| `tests/integration/runtime/test_multiprocess.py` | 共享 SQLite、跨 worker 长轮询/SSE/WS、SO_REUSEPORT、孤儿清理 | `chat_server_mp` + `chat_server_co` | CI 多进程门禁 |
| `tests/perf/stress.py` | keep-alive 吞吐与长轮询广播 | 两版 + harness | 容量报告，不进正确性门禁 |

## 上下游依赖

```text
代码层（被测对象）
core（io_context / timer_context / stop_source）
  → http（http_codec / http_server / co_http_server / http_delivery）
  → chat（chat_business / store / reflect）
  → realtime（realtime / ws_hub）
  → runtime（chat_server_co / chat_server_app / chat_server_mp）
tls（include/co_http/tls.hpp + OpenSSL）→ http/co_http_server
frontend（static/index.html）

构建层
codec_tests / timer_tests / realtime_tests / co_smoke
chat_server / chat_server_co / chat_server_mp

夹具层
tests/support/harness.py → build/、static/、PORT / CHAT_DB / TLS_*、临时目录
tests/support/certs.py   → openssl CLI
tests/support/gen_matrix.py → docs/testing.md、tests/ 源码
sqlite3 / Python ssl、socket、subprocess

测试层（门禁顺序）
unit → integration（单进程）→ integration/runtime（多进程 + 共享 DB）→ perf
```

| 套件 | 直接上游（被测/依赖） | 下游（被谁消费/门禁） | 隔离与外部依赖 |
|---|---|---|---|
| `unit/core` | `timer_context` | `ctest`；调度/超时用例 | 无进程、无网络 |
| `unit/http` | `http_codec` | `ctest`；`integration/http` 的协议前提 | 无进程、无网络 |
| `unit/realtime` | `realtime.hpp`、`include/co_http/ws_outbox.hpp` | `ctest`；`integration/realtime` 的帧/背压前提 | 无进程、无网络 |
| `unit/tls` | `include/co_http/tls.hpp` 的纯配置解析 | `ctest`；`integration/tls` 的配置前提 | 无网络、无证书文件 |
| `unit/chat` | `chat_business` / `store` | `ctest`；`integration/chat` 的 id 前提 | 临时 DB、单进程 |
| `integration/http/protocol` | `http_server` / `co_http_server` + 两版二进制 | 发布门禁；TLS/WSS 回归 | 单进程、独立端口 |
| `integration/http/delivery` | `http_delivery` + `static/` + zlib | 发布门禁 | 单进程、独立端口 |
| `integration/chat` | `chat_business` / `store` + SQLite + 两版 | SPEC-C 多进程前提 | 单进程、临时 DB |
| `integration/stability` | 整机服务器 + 两版 | ASan/UBSan 门禁 | 单进程、Linux `resource` |
| `integration/realtime` | `realtime` / `ws_hub` + `chat_server_co` | 发布门禁 | 仅协程版 |
| `integration/realtime/backpressure` | `ws_outbox` / `ws_hub` + `chat_server_co` | 发布门禁；慢消费者回归 | 仅协程版、1 MiB outbox |
| `integration/tls` | `include/co_http/tls.hpp` + OpenSSL + 两版 | 发布门禁；WSS 前提 | 临时证书、openssl CLI |
| `integration/tls/complete` | `include/co_http/tls.hpp` + OpenSSL + `chat_server_co` | 发布门禁；SPEC-B | 临时双证书 |
| `integration/frontend` | `static/index.html` + 两版 | 发布门禁 | 不启动浏览器 |
| `integration/runtime` | `chat_server_mp` → `chat_server_co` + SQLite | 多进程门禁；SPEC-C | 两 worker、共享临时 DB |
| `perf` | 两版 + harness | 容量报告，不作为正确性门禁 | 单机、可重复参数 |

### 构建产物对应

| 产物 | 编译/链接上游 | 使用它的测试 |
|---|---|---|
| `codec_tests` | `http_codec.hpp` | `unit/http` |
| `timer_tests` | `timer_context.hpp` | `unit/core` |
| `realtime_tests` | `realtime.hpp` | `unit/realtime` |
| `ws_outbox_tests` | `include/co_http/ws_outbox.hpp` | `unit/realtime` |
| `tls_config_tests` | `include/co_http/tls.hpp` 配置部分 | `unit/tls` |
| `hub_storage_tests` | `include/co_http/chat_business.hpp` / SQLite | `unit/chat` |
| `chat_server` | `http_server` + `chat_business` + `http_delivery` + zlib/SQLite | `integration/http`、`integration/chat`、`integration/stability`、`integration/frontend`、`integration/tls` |
| `chat_server_co` | `co_http_server` + 协程调度 + 同一套业务/交付库 | 上述套件 + `integration/realtime`、`integration/tls/complete` |
| `chat_server_mp` | 进程管理 + `exec build/chat_server_co` | `integration/runtime` |
| `static/` | 无编译，启动时加载 | `integration/frontend`、`integration/http/delivery` |

### 运行器依赖

| 入口 | 上游（构建/套件） | 下游（结果去向） |
|---|---|---|
| `ci/run.py --profile quick` | 静态检查 + CMake 构建 + `ctest` | 每次修改后的快速门禁 |
| `ci/run.py --profile full` | quick + 集成测试 + ASan/UBSan + 压测 | 发布门禁（CI 总入口） |
| `tests/scripts/ci.py build` | CMake + 三个入口 | 产出 `build/` 二进制 |
| `tests/scripts/ci.py test` | `ctest` + 黑盒套件 + `--selftest` + 多进程 | 测试门禁 |
| `tests/scripts/ci.py asan` | ASan/UBSan 构建 + 黑盒套件 | 内存/未定义行为门禁 |
| `tests/scripts/ci.py stress` | `tests.perf.stress`（两版） | 容量报告，不作为正确性门禁 |
| `tests/scripts/run_all.sh` | 全部黑盒套件 + 自检 + 多进程 | 本地全量结果 |
| `tests/scripts/run_stability.sh` | Release 构建 + `integration/stability` + ASan 构建 | 稳定性验收 |
| `tests/scripts/run_coroutine_parity.sh` | 构建 + `--selftest` + `integration/stability` + `integration/http/protocol` + `integration/http/delivery` | 协程版等价验收 |
| `tests/scripts/run_stress.sh` | `tests.perf.stress`（两版） | 两版压测对照 |

## 结构决策（已落地）

- **夹具唯一入口**：服务器启停、端口分配、原始 socket、证书生成都收在 `tests/support/`；测试用例之间不互相 import。
- **导入方式**：统一 `from tests.support import harness`，不再在每个文件里 `sys.path.insert`；所有命令从仓库根执行，使用 `python3 -m tests.<layer>.<module>.<suite>`。
- **命名**：`test_<module>_<behavior>.py` / `test_<module>_<behavior>.cpp`，不再使用 `P0/P1/P3/P4/P5` 阶段前缀；`P2` 只保留为 `run_coroutine_parity.sh` 的等价验收概念。
- **夹具根路径**：`harness.ROOT` 从 `tests/support/harness.py` 向上三级，仍指向仓库根，`build/`、`static/` 解析不变。
- **运行脚本**：全部放 `tests/scripts/`，`ROOT` 从脚本位置向上两级或三级；CI 总入口在 `ci/run.py`（Windows 用 `ci/run.ps1` 转交 WSL），`tests/scripts/ci.py` 只做构建/测试阶段执行器。
- **矩阵生成器**：原 `tools/test_matrix.py` 已迁到 `tests/support/gen_matrix.py`，发现规则改为 `unit/**`、`integration/**`、`e2e/**`、`perf/**`，不再按扁平 `tests/test_*.py` 计数。
- **文档分类**：不存在 `docs/test/**` 这个分类；测试策略只保留 `docs/testing.md`，测试运行细节并入本文。

## 迁移映射（已完成）

| 原路径 | 新路径 |
|---|---|
| `tests/harness.py` | `tests/support/harness.py` |
| `tests/unit/test_http_codec.cpp` | `tests/unit/http/test_http_codec.cpp` |
| `tests/unit/test_timer_wheel.cpp` | `tests/unit/core/test_timer_wheel.cpp` |
| `tests/unit/test_realtime.cpp` | `tests/unit/realtime/test_realtime.cpp` |
| `tests/test_p0_stability.py` | `tests/integration/stability/test_server_stability.py` |
| `tests/test_p1_protocol.py` | `tests/integration/http/test_http_protocol.py` |
| `tests/test_p3_delivery.py` | `tests/integration/http/test_http_delivery.py` |
| `tests/test_p4_persistence.py` | `tests/integration/chat/test_chat_persistence.py` |
| `tests/test_p4_realtime.py` | `tests/integration/realtime/test_sse_ws.py` |
| `tests/test_p4_multiprocess.py` | `tests/integration/runtime/test_multiprocess.py` |
| `tests/test_p5_frontend.py` | `tests/integration/frontend/test_frontend.py` |
| `tests/test_p5_tls.py` | `tests/integration/tls/test_tls.py` |
| `tests/stress.py` | `tests/perf/stress.py` |
| `tests/run_all.sh` | `tests/scripts/run_all.sh` |
| `tests/run_p0.sh` | `tests/scripts/run_stability.sh` |
| `tests/run_p2.sh` | `tests/scripts/run_coroutine_parity.sh` |
| `tests/run_stress.sh` | `tests/scripts/run_stress.sh` |
| `tools/test_matrix.py` | `tests/support/gen_matrix.py` |
| `tools/ci.py` | `tests/scripts/ci.py` |

## 落地状态与仍需收口

- Windows 主机仍只做编辑与静态检查；C++/集成测试在 WSL Ubuntu-26.04 执行。SPEC-A/B/C 落地后，`ctest` 已扩展到 7 个目标。
- `integration/runtime/test_multiprocess.py` 已改用独立端口 `18080`、临时 SQLite，并按 `kill_strays()` 清理 `chat_server_mp` 与 `chat_server_co`；仍依赖 Linux `SO_REUSEPORT`、`/proc/self/exe`、`pgrep/pkill`，非 Linux 平台应跳过。
- `resource`、`pkill`、`openssl` 的 Linux 假设尚未统一封装为 skip 标记；`certs.py` 已统一证书生成入口。
- 跨 worker 用例直接放在 `tests/integration/runtime/`，不再新建 `tests/e2e/` 空目录；运行上游见上表。
- `docs/SPEC-*` 仍按文档纪律本地保留、不入库；本文只描述测试策略，不替代 SPEC。

## 关键参数与来源

| 参数 | 默认/约束 | 来源与说明 |
|---|---|---|
| `WS_OUTBOX_MAX_BYTES` | `max(MAX_BODY, 1 MiB)`，且不得低于该值 | SPEC-A 下限取自“单帧最大合法负载”推导；小于 `MAX_BODY` 时一帧就可能丢 |
| `WS_SLOW_POLICY` | `close` 或 `drop_oldest`，默认 `close` | SPEC-A；两种策略都有单测/集成用例 |
| `WRITE_TIMEOUT_MS` | 沿用服务器既有配置 | 不新增魔法值；WS 写超时复用同一配置 |
| `TLS_SHUTDOWN_TIMEOUT_MS` | 未设置时继承 `WRITE_TIMEOUT_MS` | SPEC-B；避免 close_notify 无限等待 |
| `SYNC_INTERVAL_MS` | 多进程必填正整数 | SPEC-C；单进程可选，缺省 0 表示不启周期补齐 |
| `SQLITE_BUSY_TIMEOUT_MS` | 多进程必填正整数 | SPEC-C；单进程可选，缺省 5000 ms |
| `hub.capacity` | 1000 | 既有环形缓冲容量，SQLite 每次补齐上限同值 |
| `max_body` | 服务器既有配置 | 未在本轮引入新数值；outbox 下限由它推导 |

## 运行

```bash
# 单元测试
ctest --test-dir build --output-on-failure

# 单模块集成测试（从仓库根执行）
python3 -m tests.integration.http.test_http_protocol -v
python3 -m tests.integration.http.test_http_delivery -v
python3 -m tests.integration.chat.test_chat_persistence -v
python3 -m tests.integration.stability.test_server_stability -v
python3 -m tests.integration.realtime.test_sse_ws -v
python3 -m tests.integration.tls.test_tls -v
python3 -m tests.integration.frontend.test_frontend -v
python3 -m tests.integration.runtime.test_multiprocess -v

# 压测
python3 -m tests.perf.stress --conns 20 --duration 3

# 构建 + 单元 + 黑盒 + ASan + 压测（CI 总入口）
python3 ci/run.py --profile full

# 本地全量脚本（含多进程）
bash tests/scripts/run_all.sh

# 测试矩阵一致性
python3 -m tests.support.gen_matrix --check
```

## 运行说明

回调版已冻结 SSE/WebSocket（`/events`、`/ws` 返回 501），实时推送用例只对 `chat_server_co` 运行。ASan 构建会跳过 `EMFILE` 用例：Sanitizer 运行时自身依赖文件描述符，刻意耗尽 fd 会让它 `CHECK` 退出，这不是服务端问题。

## 计数规则

- `cases`：可执行用例数。C++ 单元测试按 `static void test_*` 计；Python 按 `def test_*` 计。
- `checks`：C++ 单元测试的 `CHECK` / `CHECK_EQ` 断言数，不含宏定义行。
- `selftest`：`chat_server_co --selftest` 自检，作为 1 个 ctest 目标，不拆成 cases。
- `scenario`：压测/场景脚本，不是 unittest 用例，不计入 `cases`。
- 覆盖率、性能阈值不进入本表；阈值放 `ci/policy.toml`，功能验收放对应 SPEC。

## 增量测试落地（SPEC-A/B/C）

已进入矩阵，不再作为“计划”：

- **SPEC-A**：`tests/unit/realtime/test_ws_outbox.cpp`（入队/溢出/控制帧优先/close 清数据/两种策略）；`tests/integration/realtime/test_ws_backpressure.py`（慢客户端 + 正常客户端 + 指标）；`test_sse_ws.py` 裸文本用例改合法 JSON，并新增 1007、单发布路径用例。
- **SPEC-B**：`tests/unit/tls/test_tls_config.cpp`（SNI/ALPN 解析）；`tests/integration/tls/test_wss.py`（双证书 SNI、ALPN、WSS、close_notify、重复 host 启动失败）。
- **SPEC-C**：`tests/integration/runtime/test_multiprocess.py`（跨 worker 长轮询/SSE/WS、共享 SQLite、pid、进程清理）；`test_chat_persistence.py` 回归 id 游标；`tests/unit/chat/test_hub_storage.cpp` 校验主键去重。

## 文档入库纪律

- `docs/` 下只有 `docs/testing.md`、`docs/ci/**` 入库。
- 其余 md（含 SPEC、设计稿、演进方案）只保留本地，不追踪、不推送；`.gitignore` 已按此规则拦截，新建文件同样生效。
- 需要长期共享的测试/CI 结论写入本文或 `docs/ci/`；一次性分析留在 `notes/`。
