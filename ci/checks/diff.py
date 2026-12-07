"""X1-X3：改动范围白名单、Diff 预算、受保护路径审批。"""

from __future__ import annotations

from . import RULES_BY_ID
from .common import matches, new_result


def check_scope(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("diff", {})
    diff = ctx["diff"]
    result = new_result(RULES_BY_ID["X1"])
    allowed = list(conf.get("default_scope", [])) + list(ctx.get("scope", []))
    snapshot = baseline.get("diff", {}).get("snapshot", {})
    approved = "X1" in ctx.get("approved_rules", set())

    violations = []
    known = 0
    for path in diff.paths:
        if matches(path, allowed):
            continue
        if path in snapshot:
            known += 1
            continue
        violations.append(path)

    if violations and not approved:
        if mode == "init":
            result.details.append(f"首次引入：{len(violations)} 个越界文件写入基线快照")
        else:
            result.fail(f"越界改动 {len(violations)} 个文件，不在任务范围内")
            result.details.extend(violations[:20])
            result.details.append("用 --scope 扩展范围并写 --reason；受保护路径仍需 X3 审批")
    elif violations:
        result.details.append("X1 已获人工审批：" + ", ".join(violations[:10]))
    result.known = known
    result.measured = f"{len(diff.paths)} 个改动，越界 {len(violations)}，基线内 {known}"
    result.limit = "改动必须落在 default_scope ∪ --scope"
    return [result]


def check_budget(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("diff", {})
    diff = ctx["diff"]
    result = new_result(RULES_BY_ID["X2"])
    snapshot = baseline.get("diff", {}).get("snapshot", {})
    limit_lines = int(conf.get("max_changed_lines", 400))
    limit_files = int(conf.get("max_files", 30))
    approved = "X2" in ctx.get("approved_rules", set())

    counted_lines = 0
    counted_files = []
    for path, added in diff.added.items():
        old = int(snapshot.get(path, 0))
        delta = max(0, added - old) if path in snapshot else added
        if delta > 0:
            counted_lines += delta
            counted_files.append(path)

    over_lines = counted_lines > limit_lines
    over_files = len(counted_files) > limit_files
    if (over_lines or over_files) and not approved:
        if mode == "init":
            result.details.append(
                f"首次引入：当前改动 {counted_lines} 行 / {len(counted_files)} 文件，作为基线起点")
        else:
            if over_lines:
                result.fail(f"新增改动 {counted_lines} 行 > 预算 {limit_lines}")
            if over_files:
                result.fail(f"改动文件 {len(counted_files)} 个 > 预算 {limit_files}")
            result.details.append("拆小提交；确需大改由人执行 ci/approve.py --rule X2")
    elif over_lines or over_files:
        result.details.append("X2 已获人工审批（预算超限）")
    result.measured = f"{counted_lines} 行 / {len(counted_files)} 文件（基线外）"
    result.limit = f"{limit_lines} 行 / {limit_files} 文件"
    return [result]


def check_protected(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("diff", {})
    diff = ctx["diff"]
    result = new_result(RULES_BY_ID["X3"])
    protected = conf.get("protected_globs", [])
    snapshot = baseline.get("diff", {}).get("snapshot", {})
    approved = "X3" in ctx.get("approved_rules", set())
    hits = [p for p in diff.paths if matches(p, protected)]
    deleted = [p for status, p in diff.files if status == "D" and matches(p, protected)]

    new_hits = [p for p in hits if p not in snapshot]
    new_deleted = [p for p in deleted if p not in snapshot]
    if (new_hits or new_deleted) and not approved:
        if mode == "init":
            result.details.append(
                f"首次引入：{len(new_hits)} 个受保护改动 / {len(new_deleted)} 个删除进入基线快照")
        else:
            result.fail(f"受保护路径改动 {len(hits)} 个"
                        f"（新增 {len(new_hits)}，删除 {len(new_deleted)}）")
            result.details.extend(new_hits[:20] + new_deleted[:10])
            result.details.append("必须由指定审批人执行 ci/approve.py --rule X3 --paths ... --reason ...")
    elif (new_hits or deleted) and approved:
        result.details.append("X3 已获人工审批（绑定当前 diff 指纹）")
    result.known = max(0, len(hits) - len(new_hits))
    result.measured = f"受保护改动 {len(hits)}，其中新改动 {len(new_hits)}，删除 {len(deleted)}"
    result.limit = "ci/**、tests/**、.github/**、CMakeLists.txt 等需指定人审批"
    return [result]
