#!/usr/bin/env python3
"""人工审批：把"批准者 + 理由 + 当前 diff 指纹"写进 .ci/approvals/。

批准者必须是 ci/policy.toml [approval].approvers 里的人，且不能等于执行者。
审批绑定当前 diff 指纹：代码一改，旧批准自动失效。

用法：
    python3 ci/approve.py --rule X3 --paths 'ci/policy.toml' --approver xzgjj --reason '收紧文档预算'
    python3 ci/approve.py --rule X2 --paths '*' --approver xzgjj --reason '一次性迁移测试目录'
    python3 ci/approve.py --list
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ci.checks import RULES_BY_ID  # noqa: E402
from ci.checks.common import collect_diff, load_policy, write_json  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CI 人工审批")
    parser.add_argument("--rule", help="规则 ID，例如 X3")
    parser.add_argument("--paths", default="*", help="审批覆盖的路径 glob，逗号分隔；*=全部")
    parser.add_argument("--approver", help="审批人（须在 policy.approvers 内）")
    parser.add_argument("--reason", help="批准理由（必填，会写入报告）")
    parser.add_argument("--base", default="", help="diff 基准，默认 policy.git.base")
    parser.add_argument("--list", action="store_true", help="列出已有审批")
    args = parser.parse_args(argv)

    policy = load_policy()
    conf = policy.get("approval", {})
    folder = ROOT / conf.get("dir", ".ci/approvals")

    if args.list:
        if not folder.exists():
            print("暂无审批")
            return 0
        for path in sorted(folder.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            print("%(rule)s  %(approver)s  %(reason)s  %(created_at)s" % data)
        return 0

    missing = [name for name in ("rule", "approver", "reason") if not getattr(args, name)]
    if missing:
        parser.error("缺少参数：%s" % ", ".join("--" + m for m in missing))
    if args.rule not in RULES_BY_ID:
        parser.error("未知规则：%s" % args.rule)
    if args.approver not in conf.get("approvers", []):
        parser.error("审批人 %s 不在 policy.approvers 中" % args.approver)

    base = args.base or policy.get("git", {}).get("base", "HEAD")
    diff = collect_diff(base)
    paths = [item.strip() for item in args.paths.split(",") if item.strip()] or ["*"]
    payload = {
        "rule": args.rule,
        "approver": args.approver,
        "reason": args.reason,
        "paths": paths,
        "diff_fingerprint": diff.fingerprint,
        "created_at": time.time(),
        "base": base,
        "files": diff.paths,
    }
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder / ("%s-%s.json" % (args.rule, stamp))
    write_json(target, payload)
    print("已写入审批：%s（绑定 diff %s）" % (target.relative_to(ROOT), diff.fingerprint[:12]))
    print("提示：任何代码改动都会让该审批失效，需要重新批准。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
