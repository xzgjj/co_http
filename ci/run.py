#!/usr/bin/env python3
"""co_http CI 总入口：文档/代码/测试/改动治理/棘轮/审批。

用法（在仓库根执行）：
    python3 ci/run.py --list                 # 规则清单
    python3 ci/run.py --init                 # 首次：实测生成 ci/baseline.json
    python3 ci/run.py                        # 每次修改后：WORKTREE vs HEAD（quick）
    python3 ci/run.py --profile full         # 构建 + 单测 + 集成 + ASan/UBSan + 压测
    python3 ci/run.py --profile deep         # full + TSan 深检
    python3 ci/run.py --update-baseline      # 修完存量问题后收紧基线
    python3 ci/run.py --reset-retry          # 人工解除重试预算
    python3 ci/run.py --scope 'docs/**' --reason '补 CI 说明'

Windows 侧：pwsh -File ci/run.ps1 <同样参数>（内部转交 WSL2 Ubuntu）。
退出码：0 通过；1 阻断；2 用法/配置错误；3 重试预算耗尽；4 内部错误。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ci.checks import RULES, RULES_BY_ID  # noqa: E402
from ci.checks import code as code_checks  # noqa: E402
from ci.checks import diff as diff_checks  # noqa: E402
from ci.checks import docs as doc_checks  # noqa: E402
from ci.checks import meta  # noqa: E402
from ci.checks import tests as test_checks  # noqa: E402
from ci.checks.common import (  # noqa: E402
    BASELINE_PATH,
    ROOT as REPO,
    collect_diff,
    files_under,
    git_head,
    load_baseline,
    load_policy,
    matches,
    sha1,
    write_json,
)
from ci.checks.code import run_cmd  # noqa: E402

STATIC_RULES = ["M1", "M3", "M4", "M5", "D1", "D2", "D3", "D4",
                "C2", "C3", "C4", "C5", "C6", "C7", "X1", "X2", "X3", "T3", "T4"]
RUNTIME_RULES = ["T1", "T2"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="co_http CI 总入口")
    parser.add_argument("--list", action="store_true", help="列出规则后退出")
    parser.add_argument("--init", action="store_true", help="实测生成基线")
    parser.add_argument("--update-baseline", action="store_true", help="修完存量问题后收紧基线")
    parser.add_argument("--reset-retry", action="store_true", help="清除重试预算状态")
    parser.add_argument("--profile", choices=["quick", "full", "deep"], default="quick")
    parser.add_argument("--base", help="diff 基准（默认 policy.git.base 或 CI_BASE）")
    parser.add_argument("--scope", action="append", default=[], help="扩展本次任务范围（可多次）")
    parser.add_argument("--reason", default="", help="扩展范围/审批的理由")
    parser.add_argument("--actor", default="", help="执行者名（默认 CI_ACTOR 或 agent）")
    parser.add_argument("--only", action="append", default=[], help="只跑指定规则（调试用）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 报告")
    args = parser.parse_args(argv)
    modes = [args.init, args.update_baseline, args.reset_retry]
    if sum(bool(x) for x in modes) > 1:
        parser.error("--init / --update-baseline / --reset-retry 互斥")
    if args.scope and not args.reason:
        parser.error("使用 --scope 时必须写 --reason")
    unknown = [rid for rid in args.only if rid not in RULES_BY_ID]
    if unknown:
        parser.error("未知规则：%s" % ", ".join(unknown))
    return args


def print_rules() -> None:
    print("%-4s %-22s %-12s %s" % ("ID", "名称", "阶段", "严重度"))
    for rule in RULES:
        print("%-4s %-22s %-12s %s" % (rule["id"], rule["name"], rule["stage"], rule["severity"]))


def load_approvals(policy: dict, diff, actor: str, protected: list[str]) -> tuple[set[str], dict]:
    conf = policy.get("approval", {})
    folder = REPO / conf.get("dir", ".ci/approvals")
    approvers = set(conf.get("approvers", []))
    max_age = float(conf.get("max_age_hours", 24)) * 3600
    now = time.time()
    approved: set[str] = set()
    notes: dict[str, list] = {}
    if not folder.exists():
        return approved, notes

    protected_hits = [p for p in diff.paths if matches(p, protected)]
    protected_deleted = [p for status, p in diff.files if status == "D" and matches(p, protected)]
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rule = data.get("rule", "")
        if rule not in RULES_BY_ID:
            continue
        if data.get("approver") not in approvers:
            continue
        if data.get("approver") == actor:
            continue
        if now - float(data.get("created_at", 0)) > max_age:
            continue
        if data.get("diff_fingerprint") not in {diff.fingerprint, "*"}:
            continue
        if not str(data.get("reason", "")).strip():
            continue
        if rule in {"X3", "T3"}:
            patterns = data.get("paths") or []
            if "*" not in patterns:
                targets = protected_hits + protected_deleted
                if rule == "T3":
                    targets = [p for p in diff.paths if p.startswith("tests/")]
                if any(not matches(target, patterns) for target in targets):
                    continue
        approved.add(rule)
        notes.setdefault(rule, []).append(data)
    return approved, notes


def _run_rule(rule_id: str, policy: dict, baseline: dict, mode: str, ctx: dict):
    dispatch = {
        "M1": meta.check_spec,
        "M3": meta.check_ratchet,
        "M4": meta.check_selftest,
        "M5": meta.check_sanitizers,
        "D1": doc_checks.check_budget,
        "D2": doc_checks.check_duplicates,
        "D3": doc_checks.check_links,
        "D4": doc_checks.check_consistency,
        "C1": code_checks.check_build,
        "C2": code_checks.check_format,
        "C3": code_checks.check_complexity,
        "C4": code_checks.check_duplicates_code,
        "C5": code_checks.check_unused,
        "C6": code_checks.check_layering,
        "C7": code_checks.check_headers,
        "T1": test_checks.check_unit,
        "T2": test_checks.check_integration,
        "T3": test_checks.check_inventory,
        "T4": test_checks.check_matrix,
        "X1": diff_checks.check_scope,
        "X2": diff_checks.check_budget,
        "X3": diff_checks.check_protected,
    }
    return dispatch[rule_id](policy, baseline, mode, ctx)


def check_sanitizer_run(policy: dict, mode: str, ctx: dict):
    from ci.checks.common import new_result
    result = new_result(RULES_BY_ID["C8"])
    conf = policy.get("sanitizers", {})
    cmd = conf.get("asan_cmd", ["python3", "tests/scripts/ci.py", "asan"])
    code, out = run_cmd(cmd, int(conf.get("asan_timeout_s", 1800)),
                        ctx["log_dir"] / "asan.log")
    if code != 0:
        result.fail("ASan/UBSan 任务失败")
        result.details.append("\n".join(out.strip().splitlines()[-40:]))
    result.measured = "exit %d" % code
    result.limit = "ASan+UBSan 构建与集成测试通过"
    return [result]


def run_tsan(policy: dict, ctx: dict) -> dict:
    conf = policy.get("sanitizers", {})
    build = REPO / conf.get("tsan_build_dir", "build/tsan")
    timeout = int(conf.get("tsan_timeout_s", 1800))
    env = dict(os.environ)
    logs = ctx["log_dir"]
    steps = [
        (["cmake", "-S", ".", "-B", str(build), "-DCMAKE_BUILD_TYPE=Debug",
          "-DCMAKE_CXX_FLAGS=-fsanitize=thread -fno-omit-frame-pointer -g",
          "-DCMAKE_EXE_LINKER_FLAGS=-fsanitize=thread"], "tsan-configure.log"),
        (["cmake", "--build", str(build), "-j", str(os.cpu_count() or 2)], "tsan-build.log"),
        (["ctest", "--test-dir", str(build), "--output-on-failure"], "tsan-ctest.log"),
    ]
    for cmd, log in steps:
        code, out = run_cmd(cmd, timeout, logs / log)
        if code != 0:
            return {"status": "FAIL", "step": " ".join(cmd), "tail": out[-800:]}
    env["CHAT_SERVER_BIN"] = str(build / "chat_server_co")
    env["TSAN_OPTIONS"] = "halt_on_error=1"
    code, out = run_cmd([sys.executable, "-m", "tests.integration.http.test_http_protocol", "-v"],
                        timeout, logs / "tsan-protocol.log")
    return {"status": "PASS" if code == 0 else "FAIL", "step": "tsan protocol", "tail": out[-800:]}


def run_stress(ctx: dict) -> dict:
    code, out = run_cmd(["python3", "tests/scripts/ci.py", "stress"], 600,
                        ctx["log_dir"] / "stress.log")
    return {"status": "PASS" if code == 0 else "WARN", "exit": code, "tail": out[-400:]}


def assemble_baseline(policy: dict, results, diff, old: dict | None = None) -> dict:
    old = old or {}
    baseline = {
        "version": policy.get("version", 1),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "git_head": git_head(),
        "policy_floor": old.get("policy_floor") or meta.policy_floor(policy),
        "docs": {"budget": {}, "duplicates": [], "links": [], "consistency": []},
        "code": {"warnings": [], "format": [], "complexity": [], "duplicates": [],
                 "unused": [], "layering": [], "headers": [], "analyzed": {},
                 "headers_analyzed": {}},
        "tests": {},
        "diff": {"snapshot": old.get("diff", {}).get("snapshot", {})},
    }
    for result in results:
        data = result.data or {}
        if result.rule == "D1":
            baseline["docs"]["budget"] = data.get("budget", {})
        elif result.rule == "D2":
            baseline["docs"]["duplicates"] = data.get("duplicates", [])
        elif result.rule == "D3":
            baseline["docs"]["links"] = data.get("links", [])
        elif result.rule == "D4":
            baseline["docs"]["consistency"] = data.get("consistency", [])
        elif result.rule == "C1":
            baseline["code"]["warnings"] = data.get("warnings", [])
        elif result.rule == "C2":
            baseline["code"]["format"] = data.get("format", [])
        elif result.rule == "C3":
            baseline["code"]["complexity"] = data.get("complexity", [])
        elif result.rule == "C4":
            baseline["code"]["duplicates"] = data.get("duplicates", [])
        elif result.rule == "C5":
            baseline["code"]["unused"] = data.get("unused", [])
        elif result.rule == "C6":
            baseline["code"]["layering"] = data.get("layering", [])
        elif result.rule == "C7":
            baseline["code"]["headers"] = data.get("headers", [])
    if not baseline["diff"]["snapshot"]:
        baseline["diff"]["snapshot"] = {path: diff.added.get(path, 0) for path in diff.paths}

    cpp = files_under(["src/**/*.cpp", "src/**/*.hpp", "tests/unit/**/*.cpp", "legacy/**/*.hpp"])
    headers = files_under(["include/co_http/**/*.hpp"])
    baseline["code"]["analyzed"] = {p: sha1((REPO / p).read_bytes()) for p in cpp}
    baseline["code"]["headers_analyzed"] = {p: sha1((REPO / p).read_bytes()) for p in headers}
    return baseline


def tighten_floor(policy: dict, old: dict) -> dict:
    floor = dict(old.get("policy_floor", {}))
    for key in policy.get("ratchet", {}).get("max_keys", []):
        value = meta.metric(policy, key)
        if value is None:
            continue
        floor[key] = min(floor.get(key, value), value)
    for key in policy.get("ratchet", {}).get("min_keys", []):
        value = meta.metric(policy, key)
        if value is None:
            continue
        floor[key] = max(floor.get(key, value), value)
    return floor


def report(results, ctx: dict, profile: str, mode: str, extra: dict, out_json: bool) -> None:
    passed = [r for r in results if r.status == "PASS"]
    skipped = [r for r in results if r.status == "SKIP"]
    failed = [r for r in results if r.status == "FAIL"]
    warned = [r for r in results if r.status == "WARN"]
    known_total = sum(r.known for r in results)
    diff = ctx["diff"]

    payload = {
        "mode": mode,
        "profile": profile,
        "base": ctx["base"],
        "git_head": git_head(),
        "diff": {"files": len(diff.paths), "added": diff.total_added,
                 "fingerprint": diff.fingerprint},
        "summary": {"pass": len(passed), "warn": len(warned), "skip": len(skipped),
                    "fail": len(failed), "known_baseline": known_total},
        "results": [r.as_dict() for r in results],
        "extra": extra,
    }
    write_json(Path(ctx["json_out"]), payload)

    if out_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print("\nco_http CI | mode=%s profile=%s base=%s HEAD=%s" % (mode, profile, ctx["base"],
                                                                 git_head()))
    print("diff: %d 文件 / +%d 行（基线外计入 X2）" % (len(diff.paths), diff.total_added))
    for result in results:
        mark = {"PASS": "PASS", "WARN": "WARN", "SKIP": "SKIP", "FAIL": "FAIL"}[result.status]
        print("[%s] %-3s %-22s %s" % (mark, result.rule, result.name, result.measured))
        if result.status in {"FAIL", "WARN"} or (mode in {"run"} and result.known):
            for detail in result.details[:12]:
                for line in str(detail).splitlines():
                    print("      " + line)
        if result.status == "FAIL" and result.fix:
            print("      fix: " + result.fix)
    print("\n合计：PASS %d，FAIL %d，WARN %d，SKIP %d；基线内已知问题 %d 项"
          % (len(passed), len(failed), len(warned), len(skipped), known_total))
    for key, value in extra.items():
        print("额外步骤 %-10s %s" % (key, value.get("status", value)))


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list:
        print_rules()
        return 0

    policy = load_policy()
    base = args.base or os.environ.get("CI_BASE") or policy.get("git", {}).get("base", "HEAD")
    mode = "init" if args.init else "update" if args.update_baseline else "run"
    if args.reset_retry:
        path = meta.retry_state_path(policy)
        if path.exists():
            path.unlink()
        print("已清除重试状态：%s" % path)
        return 0

    if not shutil.which("git"):
        print("缺少 git", file=sys.stderr)
        return 2
    diff = collect_diff(base)
    log_dir = REPO / policy.get("report", {}).get("log_dir", ".ci/state/logs")
    log_dir.mkdir(parents=True, exist_ok=True)

    baseline = {} if mode == "init" else load_baseline()
    if mode == "run" and not baseline:
        print("缺少 ci/baseline.json；先运行 python3 ci/run.py --init", file=sys.stderr)
        return 2

    actor = args.actor or os.environ.get(policy.get("approval", {}).get("actor_env", "CI_ACTOR")) \
        or policy.get("approval", {}).get("default_actor", "agent")
    approved, approval_notes = load_approvals(
        policy, diff, actor, policy.get("diff", {}).get("protected_globs", []))

    ctx = {
        "diff": diff,
        "base": base,
        "profile": args.profile,
        "scope": args.scope,
        "reason": args.reason,
        "actor": actor,
        "approved_rules": approved,
        "approval_notes": approval_notes,
        "log_dir": log_dir,
        "json_out": REPO / policy.get("report", {}).get("json_out", ".ci/state/latest.json"),
        "summary_out": REPO / policy.get("report", {}).get("summary_out", ".ci/state/latest.txt"),
    }

    results = []
    order = args.only or (["C1"] + STATIC_RULES + RUNTIME_RULES)
    if args.profile == "quick":
        order = args.only or (["C1"] + STATIC_RULES + ["T1"])
    elif args.profile in {"full", "deep"}:
        order = args.only or (["C1"] + STATIC_RULES + ["T1", "T2", "C8"])
    if args.only:
        order = args.only

    build_ok = True
    for rule_id in order:
        if rule_id == "C1":
            results.extend(_run_rule("C1", policy, baseline, mode, ctx))
            build_ok = results[-1].status != "FAIL"
            continue
        if rule_id in {"T1", "T2"} and not build_ok:
            result = RULES_BY_ID[rule_id]
            from ci.checks.common import new_result
            skipped = new_result(result)
            skipped.skip("构建失败，测试阶段跳过")
            results.append(skipped)
            continue
        if rule_id == "C8":
            if args.profile in {"full", "deep"}:
                results.extend(check_sanitizer_run(policy, mode, ctx))
            else:
                from ci.checks.common import new_result
                skipped = new_result(RULES_BY_ID["C8"])
                skipped.skip("quick 不跑 sanitizer；用 --profile full")
                results.append(skipped)
            continue
        results.extend(_run_rule(rule_id, policy, baseline, mode, ctx))

    extra: dict = {}
    if args.profile in {"full", "deep"} and not args.only:
        extra["stress"] = run_stress(ctx)
    if args.profile == "deep" and not args.only:
        extra["tsan"] = run_tsan(policy, ctx)

    # 重试预算（M2）
    failed_ids = sorted(r.rule for r in results if r.status == "FAIL")
    attempts = 0
    if mode == "run" and failed_ids:
        fingerprint = sha1(",".join(failed_ids) + "|" + diff.fingerprint + "|" +
                           sha1("|".join(r.details[0] if r.details else "" for r in results
                                         if r.status == "FAIL")))
        state_path = meta.retry_state_path(policy)
        state = {}
        if state_path.exists():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                state = {}
        record = state.get(fingerprint, {"attempts": 0, "first": time.time()})
        record["attempts"] = int(record.get("attempts", 0)) + 1
        state = {fingerprint: record}
        write_json(state_path, state)
        attempts = record["attempts"]
    elif mode == "run" and not failed_ids:
        state_path = meta.retry_state_path(policy)
        if state_path.exists():
            state_path.unlink()

    m2 = RULES_BY_ID["M2"]
    from ci.checks.common import new_result
    retry_result = new_result(m2)
    limit = int(policy.get("retry", {}).get("max_attempts", 3))
    if mode == "run":
        retry_result.measured = "失败指纹第 %d/%d 次" % (attempts, limit) if failed_ids else "无失败"
        retry_result.limit = "同一失败指纹最多 %d 次" % limit
        if failed_ids and attempts > limit:
            retry_result.fail("重试预算耗尽，停止自动循环，交人工")
    else:
        retry_result.skip("基线模式不累计重试")
    results.insert(1, retry_result)

    if mode == "init":
        new_baseline = assemble_baseline(policy, results, diff)
        write_json(BASELINE_PATH, new_baseline)
        extra["baseline"] = {"status": "written", "path": "ci/baseline.json"}
    elif mode == "update":
        loose = [r for r in results if r.rule == "M3" and r.status == "FAIL"]
        blocked = [r for r in results if r.rule in {"X1", "X2", "X3"} and r.status == "FAIL"]
        if loose or blocked:
            report(results, ctx, args.profile, mode, extra, args.json)
            print("\n拒绝更新基线：先修掉放宽的阈值/越界改动，或走人工审批。", file=sys.stderr)
            return 1
        new_baseline = assemble_baseline(policy, results, diff, old=baseline)
        new_baseline["policy_floor"] = tighten_floor(policy, baseline)
        new_baseline["diff"]["snapshot"] = baseline.get("diff", {}).get("snapshot", {})
        write_json(BASELINE_PATH, new_baseline)
        extra["baseline"] = {"status": "tightened", "path": "ci/baseline.json"}

    report(results, ctx, args.profile, mode, extra, args.json)

    # 文本摘要落盘（便于交接/复盘）
    if not args.json:
        summary = ctx["summary_out"]
        summary.parent.mkdir(parents=True, exist_ok=True)
        lines = ["mode=%s profile=%s base=%s HEAD=%s" % (mode, args.profile, base, git_head())]
        for result in results:
            lines.append("%-4s %-5s %s | %s" % (result.rule, result.status,
                                                result.name, result.measured))
        summary.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    if mode in {"init", "update"}:
        fatal = [r for r in results if r.rule in {"M1", "M4"} and r.status == "FAIL"]
        return 4 if fatal else 0
    if any(r.status == "FAIL" for r in results):
        return 3 if attempts > limit else 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(4)
