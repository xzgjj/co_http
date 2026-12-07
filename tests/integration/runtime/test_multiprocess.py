"""SPEC-C 多进程：N 个 worker 共享 SQLite；A 发消息，B 的三种通道都收到。"""
import json
import os
import signal
import socket
import subprocess
import tempfile
import time
import unittest

from tests.support import harness
from tests.integration.realtime.test_sse_ws import OP_TEXT, WSConn, client_frame

BIN = os.path.join(harness.BUILD, "chat_server_mp")
PORT = 18080


def kill_strays():
    for pattern in ("build/chat_server_mp", "build/chat_server_co"):
        subprocess.run(["pkill", "-f", pattern],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class TestMultiProcess(unittest.TestCase):
    def setUp(self):
        kill_strays()
        time.sleep(0.1)
        self.tmp = tempfile.mkdtemp(prefix="co_http_mp_")
        self.db = os.path.join(self.tmp, "chat.db")
        env = dict(os.environ)
        env.update({
            "PORT": str(PORT),
            "CHAT_DB": self.db,
            "SYNC_INTERVAL_MS": "50",
            "SQLITE_BUSY_TIMEOUT_MS": "1000",
            "POLL_TIMEOUT_MS": "500",
            "STATIC_ROOT": os.path.join(harness.ROOT, "static"),
        })
        self.proc = subprocess.Popen(
            [BIN, "--workers", "2"],
            cwd=harness.BUILD,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(self._cleanup)
        self._wait_ready()
        self._wait_workers()

    def _wait_workers(self, timeout=8.0):
        """端口一旦可连不代表两个 worker 都已监听；跨 worker 用例需先等齐。"""
        seen = set()
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                status, headers, _ = self.healthz()
            except (OSError, AssertionError):
                time.sleep(0.03)
                continue
            if status == 200 and b"x-pid" in headers:
                seen.add(headers[b"x-pid"])
                if len(seen) >= 2:
                    return
            time.sleep(0.03)
        self.fail("only one worker became ready: %r" % (seen,))

    def _cleanup(self):
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        kill_strays()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wait_ready(self, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read() if self.proc.stdout else ""
                self.fail("mp parent exited early rc=%r: %s"
                          % (self.proc.returncode, out[-2000:]))
            try:
                s = socket.create_connection(("127.0.0.1", PORT), timeout=0.3)
                s.close()
                return
            except OSError:
                time.sleep(0.03)
        self.fail("mp server not ready")

    def healthz(self):
        s = harness.connect(PORT, timeout=3)
        try:
            s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
            status, headers, body, _ = harness.read_response_ex(s)
            return status, headers, body
        finally:
            s.close()

    def _read_head(self, sock):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                raise AssertionError("connection closed before headers")
            data += chunk
        head, rest = data.split(b"\r\n\r\n", 1)
        headers = {}
        for line in head.split(b"\r\n")[1:]:
            if b":" in line:
                k, v = line.split(b":", 1)
                headers[k.strip().lower()] = v.strip()
        return head, headers, rest

    def _open_sse(self, avoid_pid=None):
        for _ in range(30):
            s = harness.connect(PORT, timeout=3)
            s.sendall(b"GET /events?cursor=100000 HTTP/1.1\r\nHost: x\r\n\r\n")
            head, headers, rest = self._read_head(s)
            if b" 200 " not in head.split(b"\r\n")[0]:
                s.close()
                continue
            pid = headers.get(b"x-pid")
            if avoid_pid is None or pid != avoid_pid:
                return s, rest, pid
            s.close()
        self.fail("cannot select a distinct worker for SSE")

    def _open_ws(self):
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        s = harness.connect(PORT, timeout=3)
        s.sendall((
            "GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % key
        ).encode())
        head, headers, rest = self._read_head(s)
        self.assertIn(b" 101 ", head.split(b"\r\n")[0])
        ws = WSConn(s)
        ws.buffer = rest
        return ws, headers.get(b"x-pid")

    def _send_on_other(self, avoid_pid, body):
        for _ in range(30):
            status, headers, _ = harness.post(PORT, "/send", body)
            self.assertEqual(status, 200)
            if headers.get(b"x-pid") != avoid_pid:
                return
        self.fail("cannot select a distinct worker for /send")

    def _recv_sse(self, sock, rest, needle):
        data = rest
        deadline = time.time() + 5
        while time.time() < deadline:
            while b"\n\n" in data:
                block, data = data.split(b"\n\n", 1)
                if needle in block:
                    return block
            sock.settimeout(max(0.1, deadline - time.time()))
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        self.fail("SSE did not receive %r; buffer=%r" % (needle, data[-500:]))

    def test_workers_share_port_and_parent_cleans_up(self):
        status, headers, body = self.healthz()
        self.assertEqual(status, 200)
        self.assertEqual(body, b"ok")
        self.assertIn(b"x-pid", headers)

        pids = set()
        deadline = time.time() + 8
        while time.time() < deadline and len(pids) < 2:
            status, headers, _ = self.healthz()
            self.assertEqual(status, 200)
            pids.add(headers[b"x-pid"])
            time.sleep(0.02)
        self.assertGreaterEqual(
            len(pids), 2, "SO_REUSEPORT 未分到多个进程: %r" % (pids,)
        )

        self.proc.send_signal(signal.SIGTERM)
        rc = self.proc.wait(timeout=5)
        self.assertEqual(rc, 0)
        time.sleep(0.4)
        for pattern in ("build/chat_server_mp", "build/chat_server_co"):
            out = subprocess.run(["pgrep", "-f", pattern],
                                 capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "",
                             "父进程退出后仍有 %s: %s" % (pattern, out.stdout))

    def test_cross_worker_sse_and_ws(self):
        sse, rest, sse_pid = self._open_sse()
        ws, ws_pid = self._open_ws()
        body = b'{"user":"mp","content":"cross-worker"}'
        self._send_on_other(sse_pid, body)
        self._recv_sse(sse, rest, b"cross-worker")
        ws.sock.settimeout(5)
        got = b""
        for _ in range(20):
            _, opcode, payload = ws.recv(timeout=5)
            if opcode == OP_TEXT:
                got = payload
                break
        self.assertIn(b"cross-worker", got)
        sse.close()
        ws.sock.close()

    def test_cross_worker_long_poll(self):
        # 同一 keep-alive 连接先 /healthz 固定 worker，再发 /recv；另一 worker /send。
        s = harness.connect(PORT, timeout=3)
        s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        status, headers, body, rest = harness.read_response_ex(s)
        self.assertEqual(status, 200)
        pid = headers.get(b"x-pid")
        self.assertIsNotNone(pid)
        s.sendall(
            b'POST /recv HTTP/1.1\r\nHost: x\r\nContent-Length: 11\r\n\r\n'
            b'{"first":1}'
        )
        self._send_on_other(pid, b'{"user":"mp","content":"long-poll"}')
        status, _, body, _ = harness.read_response_ex(s)
        self.assertEqual(status, 200)
        self.assertIn(b"long-poll", body)
        s.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
