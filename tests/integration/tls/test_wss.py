"""SPEC-B：SNI 多证书、ALPN、WSS 与 close_notify。"""
import os
import shutil
import socket
import ssl
import tempfile
import unittest
from pathlib import Path

from tests.support import certs, harness
from tests.integration.realtime.test_sse_ws import OP_TEXT, WSConn, client_frame


@unittest.skipUnless(certs.available(), "需要 openssl CLI 生成测试证书")
class TestTLSComplete(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="co_http_tls_b_")
        self.def_cert, self.def_key = certs.make_cert(
            self.tmp, cn="default", prefix="default")
        self.alt_cert, self.alt_key = certs.make_cert(
            self.tmp, cn="alt.localhost", prefix="alt")
        self.env = {
            "TLS_CERT": self.def_cert,
            "TLS_KEY": self.def_key,
            "TLS_SNI": "alt.localhost=%s,%s" % (self.alt_cert, self.alt_key),
            "TLS_SHUTDOWN_TIMEOUT_MS": "3000",
        }
        self.srv = harness.Server(env=self.env)
        self.addCleanup(self._cleanup)
        self.srv.wait_ready()

    def _cleanup(self):
        if self.srv.alive():
            self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def connect(self, hostname="localhost", alpn=None):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        if alpn is not None:
            ctx.set_alpn_protocols(alpn)
        raw = harness.connect(self.srv.port, timeout=5)
        return ctx.wrap_socket(raw, server_hostname=hostname)

    def peer_pem(self, sock):
        der = sock.getpeercert(binary_form=True)
        return ssl.DER_cert_to_PEM_cert(der).strip()

    def test_sni_selects_alt_and_default(self):
        alt = self.connect("alt.localhost")
        try:
            self.assertEqual(self.peer_pem(alt), Path(self.alt_cert).read_text().strip())
        finally:
            alt.close()
        default = self.connect("unknown.localhost")
        try:
            self.assertEqual(self.peer_pem(default), Path(self.def_cert).read_text().strip())
        finally:
            default.close()

    def test_alpn_http11(self):
        sock = self.connect("localhost", ["http/1.1"])
        try:
            self.assertEqual(sock.selected_alpn_protocol(), "http/1.1")
        finally:
            sock.close()
        both = self.connect("localhost", ["h2", "http/1.1"])
        try:
            self.assertEqual(both.selected_alpn_protocol(), "http/1.1")
        finally:
            both.close()

    def test_alpn_h2_only_fails(self):
        with self.assertRaises(ssl.SSLError):
            self.connect("localhost", ["h2"])

    def test_wss_handshake_text_and_close(self):
        sock = self.connect("localhost", ["http/1.1"])
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        sock.sendall(
            (
                "GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n" % key
            ).encode()
        )
        data = b""
        while b"\r\n\r\n" not in data:
            data += sock.recv(4096)
        head, rest = data.split(b"\r\n\r\n", 1)
        self.assertIn(b" 101 ", head.split(b"\r\n")[0])
        ws = WSConn(sock)
        ws.buffer = rest
        payload = b'{"user":"wss","content":"hello-wss"}'
        ws.send(OP_TEXT, payload)
        _, opcode, got = ws.recv(timeout=5)
        self.assertEqual(opcode, OP_TEXT)
        self.assertEqual(got, payload)
        ws.send(0x8, b"")
        _, opcode, _ = ws.recv(timeout=5)
        self.assertEqual(opcode, 0x8)
        # 服务端在 WS close 后发 close_notify；unwrap 会等待它。
        raw = sock.unwrap()
        raw.close()

    def test_duplicate_sni_host_startup_fails(self):
        bad = dict(self.env)
        bad["TLS_SNI"] = (
            "localhost=%s,%s;LOCALHOST=%s,%s"
            % (self.def_cert, self.def_key, self.alt_cert, self.alt_key)
        )
        proc = harness.Server(env=bad, port=18081)
        try:
            with self.assertRaises(Exception):
                proc.wait_ready(timeout=2)
            self.assertNotEqual(proc.returncode(), 0)
        finally:
            if proc.alive():
                proc.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
