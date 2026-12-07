"""T1-T4：单元测试、集成测试、测试清单保护、测试矩阵一致性。"""

from __future__ import annotations

import json
from pathlib import Path

from . import RULES_BY_ID
from .common import ROOT, files_under, new_result, read_text, sha1
from .code import run_cmd


def check_unit(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("tests", {})
    result = new_result(RULES_BY_ID["T1"])
    cmd = conf.get("unit_cmd", ["ctest", "--test-dir", "build", "--output-on-failure"])
    code, out = run_cmd(cmd, int(conf.get("unit_timeout_s", 300)), ctx["log_dir"] / "unit.log")
    if code != 0:
        result.fail("单元测试失败")
        result.details.append("\n".join(out.strip().splitlines()[-30:]))
    summary = [line for line in out.splitlines() if "tests passed" in line or "tests failed" in line]
    result.measured = summary[-1] if summary else ("exit %d" % code)
    result.limit = "ctest 全绿"
    return [result]


def check_integration(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("tests", {})
    result = new_result(RULES_BY_ID["T2"])
    cmd = conf.get("integration_cmd", ["python3", "tests/scripts/ci.py", "test"])
    code, out = run_cmd(cmd, int(conf.get("integration_timeout_s", 600)),
                        ctx["log_dir"] / "integration.log")
    if code != 0:
        result.fail("集成测试失败")
        result.details.append("\n".join(out.strip().splitlines()[-40:]))
    result.measured = "exit %d" % code
    result.limit = "项目测试总入口全绿"
    return [result]


def inventory(conf: dict) -> dict[str, str]:
    files = files_under(conf.get("protected_globs", ["tests/**"]))
    return {path: sha1((ROOT / path).read_bytes()) for path in files}


def _write_inventory(path: Path, files: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "note": "protected test inventory; regenerate with ci/run.py --update-baseline",
        "files": files,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8", newline="\n")


def check_inventory(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("tests", {})
    result = new_result(RULES_BY_ID["T3"])
    path = ROOT / conf.get("inventory_source", "ci/tests/inventory.json")
    current = inventory(conf)
    result.data["files"] = current

    if mode == "init":
        _write_inventory(path, current)
        result.measured = f"{len(current)} 个测试文件（已生成清单）"
        result.limit = "清单由 --init 生成"
        return [result]
    if not path.exists():
        result.fail("测试清单缺失；先运行 ci/run.py --init")
        return [result]

    data = json.loads(read_text(path))
    recorded: dict[str, str] = data.get("files", {})
    missing = sorted(set(recorded) - set(current))
    added = sorted(set(current) - set(recorded))
    changed = sorted(p for p in set(recorded) & set(current) if recorded[p] != current[p])
    approved = ctx.get("approved_rules", set())

    if mode == "update":
        ok = True
        if missing and "T3" not in approved:
            result.fail(f"拒绝静默删除测试：{len(missing)} 个清单文件缺失；需 T3 审批")
            ok = False
        if ok:
            _write_inventory(path, current)
            result.measured = f"{len(current)} 个测试文件（已更新）"
            return [result]

    for item in missing[:10]:
        result.fail(f"受保护测试缺失：{item}（删除/改名需 T3 审批）")
    for item in added[:10]:
        result.details.append(f"新增测试未入清单：{item}（运行 --update-baseline 登记）")
    if changed:
        result.details.append(f"{len(changed)} 个测试内容已变更（允许，行为变更需人工评审）")
    result.measured = f"清单 {len(recorded)}，现存 {len(current)}，缺失 {len(missing)}，新增 {len(added)}"
    result.limit = "清单内文件必须存在；删除需审批"
    return [result]


def check_matrix(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    result = new_result(RULES_BY_ID["T4"])
    code, out = run_cmd(["python3", "-m", "tests.support.gen_matrix", "--check"],
                        120, ctx["log_dir"] / "matrix.log")
    if code != 0:
        result.fail("docs/testing.md 测试矩阵与源码不一致")
        result.details.append(out.strip()[-600:])
    result.measured = out.strip().splitlines()[-1] if out.strip() else "exit %d" % code
    result.limit = "gen_matrix --check 通过"
    return [result]
