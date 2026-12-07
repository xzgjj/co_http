"""M1-M5：规则一致性、重试预算、基线棘轮、CI 自测、内存/并发检测任务。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from . import RULE_IDS, RULES_BY_ID
from .common import ROOT, git_head, new_result, read_text, sha1
from .code import run_cmd


def _class_max(policy: dict, name: str, fallback: int = 0) -> int:
    for klass in policy.get("documents", {}).get("classes", []):
        if klass.get("name") == name:
            return int(klass.get("max", fallback))
    return fallback


def metric(policy: dict, key: str):
    conf = policy
    try:
        if key == "retry.max_attempts":
            return policy["retry"]["max_attempts"]
        if key == "doc.planning_chars":
            return _class_max(policy, "planning", 3000)
        if key == "doc.entry_bytes":
            return _class_max(policy, "entry", 20480)
        if key == "doc.default_bytes":
            return _class_max(policy, "default", 20480)
        if key == "code.warning_budget":
            return policy["code"]["build"]["warning_budget"]
        if key == "code.max_cognitive":
            return policy["code"]["complexity"]["max_cognitive"]
        if key == "code.max_function_lines":
            return policy["code"]["complexity"]["max_function_lines"]
        if key == "diff.max_changed_lines":
            return policy["diff"]["max_changed_lines"]
        if key == "diff.max_files":
            return policy["diff"]["max_files"]
        if key == "tests.integration_timeout_s":
            return policy["tests"]["integration_timeout_s"]
        if key == "documents.dedupe.max_reports":
            return policy["documents"]["dedupe"]["max_reports"]
        if key == "code.duplicates.max_reports":
            return policy["code"]["duplicates"]["max_reports"]
        if key == "code.unused.max_reports":
            return policy["code"]["unused"]["max_reports"]
        if key == "documents.dedupe.min_chars":
            return policy["documents"]["dedupe"]["min_chars"]
        if key == "documents.dedupe.near_min_chars":
            return policy["documents"]["dedupe"]["near_min_chars"]
        if key == "documents.dedupe.ratio":
            return policy["documents"]["dedupe"]["ratio"]
        if key == "code.duplicates.min_tokens":
            return policy["code"]["duplicates"]["min_tokens"]
        if key == "code.unused.min_symbol_length":
            return policy["code"]["unused"]["min_symbol_length"]
    except KeyError:
        return None
    return None


def policy_floor(policy: dict) -> dict:
    keys = list(policy.get("ratchet", {}).get("max_keys", [])) + \
        list(policy.get("ratchet", {}).get("min_keys", []))
    return {key: metric(policy, key) for key in keys if metric(policy, key) is not None}


def check_spec(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    result = new_result(RULES_BY_ID["M1"])
    spec_path = ROOT / policy.get("spec", "docs/ci/CI_SPEC.md")
    if not spec_path.exists():
        result.fail(f"规范文件缺失：{policy.get('spec')}")
        return [result]
    rows = {}
    for line in read_text(spec_path).splitlines():
        match = re.match(r"^\|\s*([MDCTX]\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|", line)
        if match:
            rows[match.group(1)] = (match.group(2), match.group(4).strip().lower())
    missing = [rid for rid in RULE_IDS if rid not in rows]
    extra = [rid for rid in rows if rid not in RULE_IDS]
    if missing:
        result.fail(f"规范缺少规则：{', '.join(missing)}")
    if extra:
        result.fail(f"规范多出未实现规则：{', '.join(extra)}")
    for rid, (_, severity) in rows.items():
        if rid in RULES_BY_ID and severity != RULES_BY_ID[rid]["severity"]:
            result.fail(f"{rid} 严重度不一致：规范 {severity} / 实现 {RULES_BY_ID[rid]['severity']}")
    required = ["documents", "code", "tests", "diff", "sanitizers", "ratchet", "retry", "approval"]
    for key in required:
        if key not in policy:
            result.fail(f"policy 缺少段：[{key}]")
    result.measured = f"{len(rows)} 条规则，policy v{policy.get('version')}"
    result.limit = "规范表 = 实现注册表 = policy 段"
    return [result]


def check_ratchet(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    result = new_result(RULES_BY_ID["M3"])
    if mode == "init":
        result.measured = "初始化：写入 policy_floor"
        return [result]
    if not baseline:
        result.fail("缺少 ci/baseline.json；先运行 ci/run.py --init")
        return [result]
    if int(baseline.get("version", 0)) != int(policy.get("version", 0)):
        result.fail(f"基线版本 {baseline.get('version')} ≠ policy 版本 {policy.get('version')}")
    floor = baseline.get("policy_floor", {})
    loose = []
    for key in policy.get("ratchet", {}).get("max_keys", []):
        if key not in floor:
            loose.append(f"{key} 无基线值")
            continue
        current = metric(policy, key)
        if current is None:
            loose.append(f"{key} 取值失败")
        elif current > floor[key]:
            loose.append(f"{key}: {current} > 基线 {floor[key]}（放宽）")
    for key in policy.get("ratchet", {}).get("min_keys", []):
        if key not in floor:
            loose.append(f"{key} 无基线值")
            continue
        current = metric(policy, key)
        if current is None:
            loose.append(f"{key} 取值失败")
        elif current < floor[key]:
            loose.append(f"{key}: {current} < 基线 {floor[key]}（放宽）")
    if loose:
        if "M3" in ctx.get("approved_rules", set()):
            result.details.append("已获人工审批：" + "；".join(loose))
        else:
            result.fail("阈值被放宽，规则只严不松")
            result.details.extend(loose)
    result.measured = f"基线 {len(floor)} 项，放宽 {0 if not loose else len(loose)}"
    result.limit = "policy 数值不得比基线宽松"
    return [result]


def check_selftest(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("selfcheck", {})
    result = new_result(RULES_BY_ID["M4"])
    cmd = [sys.executable, "-m", "unittest", "discover",
           "-s", conf.get("dir", "ci/selftest"),
           "-p", conf.get("pattern", "test_*.py")]
    code, out = run_cmd(cmd, int(conf.get("timeout_s", 180)), ctx["log_dir"] / "selftest.log")
    if code != 0:
        result.fail("CI 自测失败")
        result.details.append("\n".join(out.strip().splitlines()[-30:]))
    result.measured = "exit %d" % code
    result.limit = "检查器逻辑单测全绿"
    return [result]


def check_sanitizers(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("sanitizers", {})
    result = new_result(RULES_BY_ID["M5"])
    required = set(conf.get("required", []))
    scheduled = set(conf.get("scheduled", []))
    if not required:
        result.fail("policy 未声明必需的 sanitizer 任务")
    if not conf.get("asan_cmd"):
        result.fail("policy 缺少 asan_cmd")
    runner = read_text(ROOT / "ci" / "run.py").lower() if (ROOT / "ci" / "run.py").exists() else ""
    for item in sorted(required | scheduled):
        if item.lower() not in runner:
            result.fail(f"ci/run.py 缺少 {item} 阶段")

    workflows = list((ROOT / ".github" / "workflows").glob("*.yml")) + \
        list((ROOT / ".github" / "workflows").glob("*.yaml"))
    texts = {path.name: read_text(path).lower() for path in workflows}
    joined = "\n".join(texts.values())
    for item in sorted(required):
        if item not in joined:
            result.fail(f"workflow 未建立 {item} 任务")
    for item in sorted(scheduled):
        ok = any(item in text and ("schedule" in text or "workflow_dispatch" in text)
                 for text in texts.values())
        if not ok:
            result.fail(f"workflow 未建立 {item} 定时/手动深检任务")
    result.measured = f"必需 {sorted(required)}，定时 {sorted(scheduled)}，workflow {len(workflows)} 个"
    result.limit = "ASan/UBSan 必跑；TSan 定时深检"
    return [result]


def retry_state_path(policy: dict) -> Path:
    return ROOT / policy.get("retry", {}).get("state_dir", ".ci/state") / "retry.json"
