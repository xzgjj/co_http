"""SPEC-A 背压：一个不读的慢客户端 + 一个正常客户端，广播 10000 条。

慢客户端应在多次溢出后被 1013/EOF 关闭；正常客户端应全部收到；服务存活。
"""
import json
import socket
import threading
import unittest

from tests.support import harness
from tests.integration.realtime.test_sse_ws import (
    OP_CLOSE,
    OP_TEXT,
    WSConn,
    client_frame,
)


class TestWSBackpressure(unittest.TestCase):
    def setUp(self):
        self.srv = harness.Server(
            env={
                # 给正常客户端留出跨调度抖动的余量；慢客户端仍会因 40MB
                # 广播量超过该上限而触发 close 策略。
                "WS_OUTBOX_MAX_BYTES": str(16 * 1024 * 1024),
                "WS_SLOW_POLICY": "close",
                "WRITE_TIMEOUT_MS": "5000",
            }
        )
        self.srv.wait_ready()
        self.addCleanup(lambda: self.srv.alive() and self.srv.stop())

    def open_ws(self, rcvbuf=None):
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        s = harness.connect(self.srv.port, timeout=10)
        if rcvbuf:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
            clamp = getattr(socket, "TCP_WINDOW_CLAMP", 10)
            try:
                s.setsockopt(socket.IPPROTO_TCP, clamp, rcvbuf)
            except OSError:
                pass
        s.sendall(
            (
                "GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
                "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n" % key
            ).encode()
        )
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                self.fail("WS handshake failed")
            data += chunk
        head, rest = data.split(b"\r\n\r\n", 1)
        self.assertIn(b" 101 ", head.split(b"\r\n")[0])
        ws = WSConn(s)
        ws.buffer = rest
        return ws

    def test_slow_consumer_is_closed_and_fast_client_gets_all(self):
        slow = self.open_ws(rcvbuf=1024)
        fast = self.open_ws()
        publisher = self.open_ws()
        total = 10000
        content = "x" * 4096
        body = json.dumps({"user": "p", "content": content}).encode()
        errors = []
        got = []
        pub_got = []

        def read_all(ws, bucket):
            try:
                while len(bucket) < total:
                    _, opcode, payload = ws.recv(timeout=30)
                    if opcode == OP_TEXT:
                        bucket.append(json.loads(payload)["content"])
            except Exception as exc:  # noqa: BLE001 - 线程内记录后由主线程断言
                errors.append(exc)

        threads = [
            threading.Thread(target=read_all, args=(fast, got), daemon=True),
            threading.Thread(target=read_all, args=(publisher, pub_got),
                             daemon=True),
        ]
        for thread in threads:
            thread.start()
        try:
            for _ in range(total):
                publisher.send(OP_TEXT, body)
            for thread in threads:
                thread.join(timeout=40)
            self.assertFalse(errors, "正常客户端读取失败: %r" % (errors,))
            self.assertEqual(len(got), total)
            self.assertEqual(len(pub_got), total)
            self.assertTrue(all(x == content for x in got))
            self.assertTrue(self.srv.alive())

            # 慢客户端已被服务端判定溢出并关闭。客户端内核里可能仍有大量
            # 已排队帧，不必在测试里全部读空；以服务端计数作为事实来源。
            metrics = json.loads(harness.get(self.srv.port, b"/metrics")[2])
            self.assertGreaterEqual(metrics["ws_outbox_overflow_total"], 1)
            self.assertGreaterEqual(metrics["ws_slow_closed_total"], 1)
            self.assertLessEqual(
                metrics["ws_outbox_peak_bytes"], 16 * 1024 * 1024
            )
        finally:
            slow.sock.close()
            fast.sock.close()
            publisher.sock.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
