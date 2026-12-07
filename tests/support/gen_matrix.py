#!/usr/bin/env python3
"""维护 docs/testing.md 的测试矩阵（唯一事实来源）。

计数从测试源码推导，不手填：
  - tests/unit/**/test_*.cpp    static void test_* / CHECK*
  - tests/integration/**/test_*.py、tests/e2e/**/test_*.py   def test_*
  - tests/perf/stress.py        场景脚本（不计入 cases）

用法：
  python3 -m tests.support.gen_matrix --write   # 重写 TEST-MATRIX 区块
  python3 -m tests.support.gen_matrix --check   # 过期则退出 1（CI/评审用）
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTING = ROOT / "docs" / "testing.md"
BEGIN = "<!-- TEST-MATRIX:BEGIN -->"
END = "<!-- TEST-MATRIX:END -->"


@dataclass(frozen=True)
class Row:
    scope: str
    level: str
    runner: str
    args: str
    cases: int
    checks: int = 0
    extra: str = ""
    note: str = ""


# 相对 tests/ 的路径 → (ctest 名, 备注)
UNIT_META = {
    "unit/http/test_http_codec.cpp": ("codec_tests", "HTTP 编解码"),
    "unit/core/test_timer_wheel.cpp": ("timer_tests", "时间轮到期/取消/迁移"),
    "unit/realtime/test_realtime.cpp": ("realtime_tests", "SHA1/Base64/帧/SSE 格式"),
    "unit/realtime/test_ws_outbox.cpp": ("ws_outbox_tests", "有界 outbox/控制帧优先/慢消费者策略"),
    "unit/tls/test_tls_config.cpp": ("tls_config_tests", "SNI 列表/重复 host/ALPN 取值"),
    "unit/chat/test_hub_storage.cpp": ("hub_storage_tests", "SQLite 主键/增量补齐幂等"),
}

# 相对 tests/ 的路径 → (Scope, 备注)；Args 由路径自动生成 `python3 -m tests.<module> -v`
PY_META = {
    "integration/stability/test_server_stability.py": ("integration/stability", "崩溃、超限、slowloris、EMFILE"),
    "integration/http/test_http_protocol.py": ("integration/http/protocol", "HTTP/1.1 方法/头/keep-alive/pipelining"),
    "integration/http/test_http_delivery.py": ("integration/http/delivery", "ETag/304、gzip、sendfile、writev"),
    "integration/chat/test_chat_persistence.py": ("integration/chat", "SQLite 落库/重启恢复/id 游标"),
    "integration/realtime/test_sse_ws.py": ("integration/realtime", "SSE/WS 握手、单发布路径、1007"),
    "integration/realtime/test_ws_backpressure.py": ("integration/realtime/backpressure", "慢客户端关闭/正常客户端全量/指标"),
    "integration/runtime/test_multiprocess.py": ("integration/runtime", "共享 SQLite、跨 worker 长轮询/SSE/WS、进程清理"),
    "integration/frontend/test_frontend.py": ("integration/frontend", "前端接线与无第三方 CDN"),
    "integration/tls/test_tls.py": ("integration/tls", "TLS 握手与 HTTPS"),
    "integration/tls/test_wss.py": ("integration/tls/complete", "SNI 双证书/ALPN/WSS/close_notify"),
}


def count_cpp(path: Path) -> tuple[int, int]:
    text = path.read_text(encoding="utf-8")
    cases = len(re.findall(r"(?m)^static void test_\w+\s*\(", text))
    checks = len(re.findall(r"(?m)^\s*CHECK(?:_EQ)?\s*\(", text))
    return cases, checks


def count_py(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    return len(re.findall(r"(?m)^\s*def test_\w+\s*\(", text))


def module_of(rel: str) -> str:
    """tests/integration/http/test_x.py → tests.integration.http.test_x"""
    return "tests." + rel[:-3].replace("/", ".")


def discover() -> list[Row]:
    rows: list[Row] = []

    for path in sorted((ROOT / "tests" / "unit").rglob("test_*.cpp")):
        rel = path.relative_to(ROOT / "tests").as_posix()
        cases, checks = count_cpp(path)
        target, note = UNIT_META.get(rel, (path.stem, "未登记，请补 Scope/备注"))
        rows.append(
            Row(
                rel.rsplit("/", 1)[0],
                "unit",
                "ctest",
                f"ctest --test-dir build -R {target}",
                cases,
                checks,
                note=note,
            )
        )

    rows.append(
        Row(
            "unit/co_smoke",
            "unit",
            "ctest",
            "ctest --test-dir build -R co_smoke",
            0,
            extra="selftest=1",
            note="Task 组合/协程 sleep/线程池自检",
        )
    )

    for top in ("integration", "e2e"):
        base = ROOT / "tests" / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("test_*.py")):
            rel = path.relative_to(ROOT / "tests").as_posix()
            scope, note = PY_META.get(rel, (rel.rsplit("/", 1)[0], "未登记，请补 Scope/备注"))
            rows.append(
                Row(
                    scope,
                    top,
                    "python3",
                    f"python3 -m {module_of(rel)} -v",
                    count_py(path),
                    note=note,
                )
            )

    stress = ROOT / "tests" / "perf" / "stress.py"
    if stress.exists():
        rows.append(
            Row(
                "perf",
                "stress",
                "python3",
                "python3 -m tests.perf.stress",
                0,
                extra="scenario=1",
                note="连接/吞吐压测场景，非 unittest 用例",
            )
        )
    return rows


def render(rows: list[Row]) -> str:
    total_cases = sum(r.cases for r in rows)
    total_checks = sum(r.checks for r in rows)
    lines = [
        "| Scope 作用域 | Level 级别 | Runner 运行器 | Args 参数 | Metadata 元数据 |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        meta = []
        if r.cases:
            meta.append(f"cases={r.cases}")
        if r.checks:
            meta.append(f"checks={r.checks}")
        if r.extra:
            meta.append(r.extra)
        if r.note:
            meta.append(r.note)
        lines.append(f"| `{r.scope}` | {r.level} | `{r.runner}` | `{r.args}` | {'; '.join(meta)} |")

    extra = [x for r in rows for x in r.extra.split(";") if x]
    total_meta = [f"cases={total_cases}", f"checks={total_checks}"] + extra
    lines.append(f"| **合计** | — | — | — | {'; '.join(total_meta)} |")
    return "\n".join(lines)


def replace_block(text: str, table: str) -> str:
    if BEGIN not in text or END not in text:
        raise SystemExit(f"docs/testing.md 缺少标记 {BEGIN} / {END}")
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    return f"{head}{BEGIN}\n{table}\n{END}{tail}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="写入 docs/testing.md")
    parser.add_argument("--check", action="store_true", help="只检查是否过期")
    args = parser.parse_args()

    if not args.write and not args.check:
        parser.error("需要 --write 或 --check")

    rows = discover()
    table = render(rows)
    text = TESTING.read_text(encoding="utf-8")
    expected = replace_block(text, table)

    if args.check:
        if text != expected:
            print(
                "docs/testing.md 测试矩阵已过期；运行 python3 -m tests.support.gen_matrix --write",
                file=sys.stderr,
            )
            return 1
        print("docs/testing.md 测试矩阵一致")
        return 0

    TESTING.write_text(expected, encoding="utf-8", newline="\n")
    print(f"已更新 {TESTING.relative_to(ROOT)}（{sum(r.cases for r in rows)} cases）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
