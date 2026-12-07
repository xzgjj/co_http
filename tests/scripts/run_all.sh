#!/bin/bash
# 全套本地测试（回调版 + 协程版 + 多进程实验）。
# 集成入口仍是 `python3 tests/scripts/ci.py ci`（含构建/ASan/压测）。
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT" || exit 1

fail=0
run_suite() {
    local name="$1"
    shift
    local out rc
    out=$("$@" 2>&1)
    rc=$?
    echo "== ${name} rc=${rc}"
    echo "$out" | tail -3
    if [ "$rc" -ne 0 ]; then
        echo "$out" | tail -40
        fail=1
    fi
}

run_suite "stability-callback"  python3 -m tests.integration.stability.test_server_stability
run_suite "http-protocol"       python3 -m tests.integration.http.test_http_protocol
run_suite "http-delivery"       python3 -m tests.integration.http.test_http_delivery
run_suite "chat-persistence"    python3 -m tests.integration.chat.test_chat_persistence
# 回调版实时推送已冻结（/events、/ws 返回 501），realtime 只跑协程版。
run_suite "frontend"            python3 -m tests.integration.frontend.test_frontend
run_suite "tls"                 python3 -m tests.integration.tls.test_tls
run_suite "stability-co"        env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.stability.test_server_stability
run_suite "http-protocol-co"    env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.http.test_http_protocol
run_suite "http-delivery-co"    env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.http.test_http_delivery
run_suite "chat-persistence-co" env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.chat.test_chat_persistence
run_suite "realtime-co"         env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.realtime.test_sse_ws
run_suite "ws-backpressure-co"  env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.realtime.test_ws_backpressure
run_suite "frontend-co"         env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.frontend.test_frontend
run_suite "tls-co"              env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.tls.test_tls
run_suite "tls-complete-co"     env CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.tls.test_wss
run_suite "coroutine-selftest"  ./build/chat_server_co --selftest
run_suite "runtime-multiprocess" python3 -m tests.integration.runtime.test_multiprocess

echo "=================================="
if [ "$fail" -eq 0 ]; then
    echo "ALL SUITES PASSED"
    exit 0
fi
echo "SUITE FAILURES PRESENT"
exit 1
