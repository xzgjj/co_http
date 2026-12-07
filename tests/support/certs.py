"""测试用自签证书生成（TLS / WSS 共用）。

依赖外部 openssl CLI；不引入 Python 证书库，保持与产品构建环境一致。
"""
import os
import shutil
import subprocess


def openssl_bin():
    """返回可用的 openssl 可执行文件路径；找不到返回 None。"""
    return "/usr/bin/openssl" if os.path.exists("/usr/bin/openssl") else shutil.which("openssl")


def available():
    """当前环境是否能生成测试证书。"""
    return openssl_bin() is not None


def make_cert(directory, cn="localhost", days=2, prefix="cert"):
    """在 directory 下生成自签 <prefix>.pem / <prefix>.key，返回 (cert, key)。"""
    binary = openssl_bin()
    if not binary:
        raise RuntimeError("需要 openssl CLI 生成测试证书")
    cert = os.path.join(directory, prefix + ".pem")
    key = os.path.join(directory, prefix + ".key")
    subprocess.run(
        [binary, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", key, "-out", cert, "-days", str(days), "-subj", "/CN=" + cn],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return cert, key
