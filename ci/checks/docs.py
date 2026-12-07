"""D1-D4：文档预算、重复段落、链接/锚点/索引、文档-代码一致性。"""

from __future__ import annotations

import re
from pathlib import Path

from . import RULES_BY_ID
from .common import (
    ROOT,
    files_under,
    class_of,
    markdown_links,
    matches,
    new_result,
    paragraphs,
    posix,
    read_text,
    shingles,
    shrink,
    similarity,
    squeeze,
    sha1,
    whitelisted,
)

DOC_GLOBS = ["**/*.md", "**/*.txt", "**/*.rst"]


def _docs(policy: dict) -> list[str]:
    conf = policy.get("documents", {})
    ignore = conf.get("ignore_globs", [])
    tracked_only = conf.get("tracked_only", True)
    if tracked_only:
        return files_under(DOC_GLOBS, ignore)
    out = []
    for path in ROOT.rglob("*"):
        rel = posix(path.relative_to(ROOT))
        if path.is_file() and matches(rel, DOC_GLOBS) and not matches(rel, ignore):
            out.append(rel)
    return sorted(out)


def _measure(path: str, unit: str) -> int:
    target = ROOT / path
    if unit == "bytes":
        return target.stat().st_size
    text = read_text(target)
    return len(re.sub(r"\s", "", text))


def check_budget(policy: dict, baseline: dict, mode: str, ctx: dict | None = None) -> list:
    conf = policy.get("documents", {})
    docs = _docs(policy)
    base = baseline.get("docs", {}).get("budget", {})
    result = new_result(RULES_BY_ID["D1"])
    violations = 0
    known = 0
    measured_map: dict[str, int] = {}
    for path in docs:
        klass, limit, unit = class_of(path, policy)
        if limit <= 0:
            continue
        if whitelisted(path, "D1", policy):
            continue
        measured = _measure(path, unit)
        if measured <= limit:
            continue
        violations += 1
        measured_map[path] = measured
        label = f"{path} [{klass}] {measured}/{limit} {unit}"
        old = base.get(path)
        if mode in {"init", "update"}:
            result.details.append(f"{label}（写入基线）")
        elif old is not None and measured <= int(old):
            known += 1
        elif old is not None:
            result.fail(f"{label}：较基线 {old} 增长，只紧不宽")
        else:
            result.fail(f"{label}：新增超预算")
    result.known = known
    result.data["budget"] = measured_map
    result.measured = f"{len(docs)} 篇，违规 {violations}，已知 {known}"
    result.limit = "planning 3000 字；entry/default 20 KB；design/analysis 不限"
    if mode == "init" and violations:
        result.details.insert(0, "首次引入：以上问题已作为基线，不建议新增")
    return [result]


def _dup_key(a: tuple[str, int, str], b: tuple[str, int, str]) -> str:
    pair = sorted([f"{a[0]}:{sha1(squeeze(a[2]))}", f"{b[0]}:{sha1(squeeze(b[2]))}"])
    return sha1("|".join(pair))


def check_duplicates(policy: dict, baseline: dict, mode: str, ctx: dict | None = None) -> list:
    conf = policy.get("documents", {}).get("dedupe", {})
    if not conf:
        return []
    min_chars = int(conf.get("min_chars", 100))
    near_min = int(conf.get("near_min_chars", 200))
    ratio = float(conf.get("ratio", 0.92))
    skip_fenced = bool(conf.get("skip_fenced_code", True))
    max_reports = int(conf.get("max_reports", 20))

    docs = _docs(policy)
    paras: list[tuple[str, int, str, str]] = []  # file, line, text, squeezed
    for path in docs:
        if whitelisted(path, "D2", policy):
            continue
        for line, text in paragraphs(read_text(ROOT / path), skip_fenced=skip_fenced):
            flat = squeeze(text)
            if len(flat) >= min_chars:
                paras.append((path, line, text, flat))

    base_keys = set(baseline.get("docs", {}).get("duplicates", []))
    result = new_result(RULES_BY_ID["D2"])
    reported: set[str] = set()
    pairs: list[tuple[str, int, str, tuple]] = []

    by_hash: dict[str, list[tuple[str, int, str]]] = {}
    for path, line, text, flat in paras:
        by_hash.setdefault(sha1(flat), []).append((path, line, text))
    for group in by_hash.values():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                if a[0] == b[0] and abs(a[1] - b[1]) < 2:
                    continue
                key = _dup_key(a, b)
                pairs.append((key, a[1], a[0], (b, "完全相同")))

    near = [(p, l, t, f) for p, l, t, f in paras if len(f) >= near_min]
    grams = [shingles(text) for _, _, _, text in near]
    for i in range(len(near)):
        for j in range(i + 1, len(near)):
            if near[i][0] == near[j][0]:
                continue
            la, lb = len(near[i][3]), len(near[j][3])
            if min(la, lb) / max(la, lb) < 0.75:
                continue
            ga, gb = grams[i], grams[j]
            if not ga or not gb:
                continue
            jaccard = len(ga & gb) / len(ga | gb)
            if jaccard < 0.55:
                continue
            value = similarity(near[i][3], near[j][3])
            if value < ratio:
                continue
            a = (near[i][0], near[i][1], near[i][2])
            b = (near[j][0], near[j][1], near[j][2])
            key = _dup_key(a, b)
            if key in reported:
                continue
            reported.add(key)
            pairs.append((key, a[1], a[0], (b, f"相似度 {value:.2f}")))

    known = 0
    seen: set[str] = set()
    for key, line, path, (other, why) in pairs:
        if key in seen:
            continue
        seen.add(key)
        if mode in {"init", "update"}:
            if len(result.details) < max_reports:
                result.details.append(
                    f"{path}:{line} ↔ {other[0]}:{other[1]}（{why}，写入基线）")
            continue
        if key in base_keys:
            known += 1
            continue
        if len(result.details) < max_reports:
            result.details.append(f"{path}:{line} ↔ {other[0]}:{other[1]}（{why}）")
    if result.details and mode not in {"init", "update"}:
        result.fail("发现未登记重复段落，保留一处事实来源")
    result.known = known
    result.data["duplicates"] = sorted(seen)
    result.measured = f"{len(paras)} 段，重复对 {len(seen)}，已知 {known}"
    result.limit = f"min_chars={min_chars} near≥{near_min} ratio≥{ratio}"
    return [result]


def _anchors(path: Path) -> set[str]:
    headings = []
    for line in read_text(path).splitlines():
        match = re.match(r"^(#{1,6})\s+(.*)$", line)
        if match:
            headings.append(match.group(2))
    from .common import anchor_of
    return {anchor_of(h) for h in headings}


def check_links(policy: dict, baseline: dict, mode: str, ctx: dict | None = None) -> list:
    conf = policy.get("documents", {}).get("links", {})
    if not conf.get("enabled", True):
        return []
    docs = _docs(policy)
    max_reports = int(conf.get("max_reports", 30))
    base_keys = set(baseline.get("docs", {}).get("links", []))
    result = new_result(RULES_BY_ID["D3"])
    bad = 0
    failures: list[str] = []
    inbound: dict[str, int] = {}
    sources: dict[str, set[str]] = {}

    for path in docs:
        if whitelisted(path, "D3", policy):
            continue
        text = read_text(ROOT / path)
        for line, target in markdown_links(text):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("//"):
                continue
            if target.startswith("/"):
                continue
            file_part, _, frag = target.partition("#")
            file_part = file_part.split("?", 1)[0]
            if not file_part:
                if frag and conf.get("check_anchors", True):
                    if frag not in _anchors(ROOT / path):
                        _link_fail(result, mode, base_keys, bad, path, line, target,
                                   f"{path}:{line} 锚点不存在：#{frag}", max_reports, failures)
                        bad += 1
                continue
            dest = (ROOT / path).parent / file_part
            try:
                rel = dest.resolve().relative_to(ROOT.resolve())
            except (ValueError, OSError):
                continue  # 指向仓库外（例如本地图片），不判
            dest_rel = posix(rel)
            sources.setdefault(dest_rel, set()).add(path)
            if dest.exists():
                inbound[dest_rel] = inbound.get(dest_rel, 0) + 1
                if frag and conf.get("check_anchors", True) and dest.suffix == ".md":
                    if frag not in _anchors(dest):
                        _link_fail(result, mode, base_keys, bad, path, line, target,
                                   f"{path}:{line} 目标锚点不存在：{target}", max_reports, failures)
                        bad += 1
                continue
            _link_fail(result, mode, base_keys, bad, path, line, target,
                       f"{path}:{line} 链接目标不存在：{target}", max_reports, failures)
            bad += 1

    if failures:
        result.fail("存在失效链接/锚点")
        result.details.extend(failures[:max_reports])

    # 孤儿文档：docs/ 下文档应能从入口索引；只提示，不影响判定。
    if conf.get("orphan_is_warn", True):
        index_files = conf.get("index_files", ["README.md", "docs/README.md"])
        reachable = set()
        queue = [p for p in index_files if (ROOT / p).exists()]
        while queue:
            current = queue.pop()
            if current in reachable:
                continue
            reachable.add(current)
            queue.extend(sources.get(current, ()))
        for path in docs:
            if not path.startswith("docs/") or path in reachable:
                continue
            if whitelisted(path, "D3", policy):
                continue
            result.details.append(f"提示：{path} 未被入口文档索引（不阻断）")

    result.measured = f"{len(docs)} 篇，失效 {bad}"
    result.data["links"] = sorted(result.data.get("links", []))
    result.limit = "相对链接与锚点必须可解析"
    return [result]


def _link_fail(result, mode, base_keys, bad, path, line, target, message, max_reports, failures):
    key = f"{path}|{target}|{line}"
    result.data.setdefault("links", set()).add(key)
    if mode in {"init", "update"}:
        if len(result.details) < max_reports:
            result.details.append(message + "（写入基线）")
        return
    if key in base_keys:
        result.known += 1
        return
    if len(failures) < max_reports:
        failures.append(message)


TOKEN_RE = re.compile(r"`([^`\n]+)`")
ROUTE_RE = re.compile(r"^/[a-z][a-z0-9_-]*$")


def check_consistency(policy: dict, baseline: dict, mode: str, ctx: dict | None = None) -> list:
    conf = policy.get("documents", {}).get("consistency", {})
    if not conf:
        return []
    wanted = conf.get("classes", ["entry", "analysis"])
    exts = tuple(conf.get("path_extensions", [".hpp", ".cpp", ".md"]))
    max_reports = int(conf.get("max_reports", 30))
    base_keys = set(baseline.get("docs", {}).get("consistency", []))
    result = new_result(RULES_BY_ID["D4"])
    known = 0
    bad = 0
    route_sources = []
    for pattern in conf.get("route_source_globs", []):
        route_sources += [p for p in files_under([pattern])]

    code_text = ""
    if conf.get("check_routes", True):
        code_text = "\n".join(read_text(ROOT / p) for p in route_sources)

    for path in _docs(policy):
        if whitelisted(path, "D4", policy):
            continue
        klass, _, _ = class_of(path, policy)
        if klass not in wanted:
            continue
        text = read_text(ROOT / path)
        for match in TOKEN_RE.finditer(text):
            token = match.group(1).strip()
            if not token or " " in token or token.startswith(("http", "//", "<", "$")):
                continue
            token = token.split(":", 1)[0] if re.search(r"\.\w+:\d+$", token) else token
            if token.startswith("/") and conf.get("check_routes", True):
                if ROUTE_RE.match(token) and f'"{token}"' not in code_text:
                    key = f"{path}|route:{token}"
                    result.data.setdefault("consistency", set()).add(key)
                    if mode in {"init", "update"}:
                        result.details.append(f"{path}: 路由 {token} 未在代码中找到（写入基线）")
                    elif key in base_keys:
                        known += 1
                    elif len(result.details) < max_reports:
                        result.fail(f"{path}: 路由 {token} 未在代码中找到")
                        bad += 1
                continue
            if not token.endswith(exts) or any(c in token for c in "*<>|"):
                continue
            if conf.get("ignore_absolute_paths", True) and token.startswith("/"):
                continue
            here = ROOT / token
            near = (ROOT / path).parent / token
            if here.exists() or near.exists():
                continue
            key = f"{path}|path:{token}"
            result.data.setdefault("consistency", set()).add(key)
            if mode in {"init", "update"}:
                if len(result.details) < max_reports:
                    result.details.append(f"{path}: 引用路径不存在 {token}（写入基线）")
            elif key in base_keys:
                known += 1
            elif len(result.details) < max_reports:
                result.fail(f"{path}: 引用路径不存在 {token}")
                bad += 1
    result.known = known
    result.data["consistency"] = sorted(result.data.get("consistency", []))
    result.measured = f"违规 {bad}，已知 {known}"
    result.limit = "文档引用路径/路由必须存在"
    return [result]
