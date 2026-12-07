#!/bin/bash
# 协程版功能等价验收：同一套稳定性 + 协议 + 交付黑盒用例跑在 chat_server_co 上。
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT" || exit 1

echo "== 构建 =="
cmake -B build -DCMAKE_BUILD_TYPE=Release > /tmp/co-parity-cmake.log 2>&1 || { tail -20 /tmp/co-parity-cmake.log; exit 1; }
cmake --build build --target chat_server chat_server_co codec_tests -j > /tmp/co-parity-build.log 2>&1 || { tail -40 /tmp/co-parity-build.log; exit 1; }

echo "== 协程自检（Task / sleep / work-stealing）=="
./build/chat_server_co --selftest || exit 1

echo "== 稳定性用例（协程版）=="
CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.stability.test_server_stability 2>&1 | tail -4
stability=${PIPESTATUS[0]}

echo "== 协议用例（协程版）=="
CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.http.test_http_protocol 2>&1 | tail -4
protocol=${PIPESTATUS[0]}

echo "== 交付用例（协程版）=="
CHAT_SERVER_BIN="$ROOT/build/chat_server_co" python3 -m tests.integration.http.test_http_delivery 2>&1 | tail -4
delivery=${PIPESTATUS[0]}

if [ "$stability" -eq 0 ] && [ "$protocol" -eq 0 ] && [ "$delivery" -eq 0 ]; then
    echo "协程等价验收通过"
    exit 0
fi
echo "协程等价验收失败（stability=$stability protocol=$protocol delivery=$delivery）"
exit 1
