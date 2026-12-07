"""CI 公共设施：策略加载、git 改动集、文件遍历、文本工具与结果模型。

本模块只依赖 Python 标准库，Linux/WSL 与 Windows 均可导入；
涉及编译/测试的命令由 ci/run.py 统一调度。
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "ci" / "policy.toml"
BASELINE_PATH = ROOT / "ci" / "baseline.json"


# ------------------------------------------------------------------ 策略

def load_policy(path: Path | None = None) -> dict:
    try:
        import tomllib  # Python 3.11+
    except ModuleNotFoundError as exc:  # pragma: no cover - 环境错误
        raise SystemExit("需要 Python 3.11+（tomllib）；当前 %s" % sys.version)
    target = path or POLICY_PATH
    with open(target, "rb") as fh:
        return tomllib.load(fh)


def load_baseline(path: Path | None = None) -> dict:
    target = path or BASELINE_PATH
    if not target.exists():
        return {}
    with open(target, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def sha1(text: str | bytes) -> str:
    if isinstance(text, str):
        text = text.encode("utf-8")
    return hashlib.sha1(text).hexdigest()


# ------------------------------------------------------------------ git

GIT_OPTS = ["-c", "core.autocrlf=true", "-c", "core.filemode=false"]
# CI 自己生成的数据文件：内容随实测变化，不参与 diff 预算/受保护审批，
# 否则 --init 写完基线立刻把自己的产物判成越界。
CI_GENERATED = {"ci/baseline.json", "ci/tests/inventory.json"}


def git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *GIT_OPTS, *args],
        cwd=str(cwd or ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def git_head() -> str:
    proc = git("rev-parse", "--short", "HEAD")
    return proc.stdout.strip() if proc.returncode == 0 else "no-commit"


def _split_z(text: str) -> list[str]:
    return [part for part in text.split("\0") if part]


@dataclass
class DiffInfo:
    base: str
    files: list[tuple[str, str]] = field(default_factory=list)  # (status, path)
    added: dict[str, int] = field(default_factory=dict)          # path -> added lines
    fingerprint: str = ""

    @property
    def paths(self) -> list[str]:
        return [p for _, p in self.files]

    @property
    def total_added(self) -> int:
        return sum(self.added.values())


def _is_binary(path: Path) -> bool:
    try:
        chunk = path.read_bytes()[:4096]
    except OSError:
        return True
    return b"\0" in chunk


def collect_diff(base: str = "HEAD", cwd: Path | None = None) -> DiffInfo:
    """工作区 vs base 的改动集（含未追踪但未被忽略的新文件）。

    删除文件保留在 files 里，但 added 记 0；二进制文件按 0 行计。
    """
    root = cwd or ROOT
    info = DiffInfo(base=base)

    proc = git("diff", "--name-status", "-z", base, "--", cwd=root)
    tokens = _split_z(proc.stdout) if proc.returncode == 0 else []
    i = 0
    while i < len(tokens):
        status = tokens[i]
        if status[:1] in {"R", "C"}:
            old, new = tokens[i + 1], tokens[i + 2]
            info.files.append((status, new))
            info.added.setdefault(new, 0)
            i += 3
            continue
        path = tokens[i + 1] if i + 1 < len(tokens) else ""
        if path:
            info.files.append((status[:1] or "M", path))
            info.added.setdefault(path, 0)
        i += 2

    untracked = git("ls-files", "--others", "--exclude-standard", "-z", cwd=root)
    if untracked.returncode == 0:
        for path in _split_z(untracked.stdout):
            if (root / path).is_file():
                info.files.append(("??", path))
                info.added.setdefault(path, 0)

    info.files = [(status, path) for status, path in info.files
                  if path not in CI_GENERATED]
    info.added = {path: lines for path, lines in info.added.items()
                  if path not in CI_GENERATED}

    for status, path in list(info.files):
        if status == "D" or not (root / path).is_file():
            continue
        if status == "??":
            if _is_binary(root / path):
                continue
            text = read_text(root / path)
            info.added[path] = len(text.splitlines())
            continue
        num = git("diff", "--numstat", base, "--", path, cwd=root)
        if num.returncode == 0 and num.stdout.strip():
            first = num.stdout.splitlines()[0].split("\t")[0]
            if first.isdigit():
                info.added[path] = int(first)

    parts = [base, git_head()]
    for status, path in sorted(info.files):
        target = root / path
        content = sha1(target.read_bytes()) if target.is_file() and not _is_binary(target) else "-"
        parts.append(f"{status}:{path}:{info.added.get(path, 0)}:{content}")
    info.fingerprint = sha1("\n".join(parts))
    return info


# ------------------------------------------------------------------ 路径与文件集合

def posix(path: Path | str) -> str:
    return str(path).replace("\\", "/")


def compile_glob(pattern: str) -> re.Pattern:
    """支持 ** 的 glob → 正则；不含 / 的模式匹配任意层级的 basename。"""
    pat = pattern.replace("\\", "/").strip()
    body = []
    i = 0
    while i < len(pat):
        char = pat[i]
        if char == "*":
            if pat[i:i + 3] == "**/":
                body.append("(?:.*/)?")
                i += 3
                continue
            if pat[i:i + 2] == "**":
                body.append(".*")
                i += 2
                continue
            body.append("[^/]*")
            i += 1
            continue
        if char == "?":
            body.append("[^/]")
            i += 1
            continue
        if char in ".+()[]{}|^$\\":
            body.append("\\" + char)
            i += 1
            continue
        body.append(char)
        i += 1
    prefix = "^(?:.*/)?" if "/" not in pat else "^"
    return re.compile(prefix + "".join(body) + "$")


def matches(path: str, patterns: Iterable[str]) -> bool:
    target = posix(path)
    return any(compile_glob(p).match(target) for p in patterns)


def repo_files() -> list[str]:
    """git 追踪 + 未忽略的新文件（posix 相对路径）。"""
    tracked = git("ls-files", "-z")
    names = _split_z(tracked.stdout) if tracked.returncode == 0 else []
    others = git("ls-files", "--others", "--exclude-standard", "-z")
    if others.returncode == 0:
        names += _split_z(others.stdout)
    return sorted({posix(name) for name in names if name})


def files_under(patterns: Iterable[str], excludes: Iterable[str] = ()) -> list[str]:
    patterns = list(patterns)
    excludes = list(excludes)
    out = []
    for name in repo_files():
        if patterns and not matches(name, patterns):
            continue
        if excludes and matches(name, excludes):
            continue
        if (ROOT / name).is_file():
            out.append(name)
    return out


# ------------------------------------------------------------------ 文本

FENCE_RE = re.compile(r"```.*?```", re.S)


def strip_fences(text: str) -> str:
    return FENCE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def squeeze(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def shrink(text: str, limit: int = 80) -> str:
    flat = squeeze(text)
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def paragraphs(text: str, skip_fenced: bool = True) -> list[tuple[int, str]]:
    """按空行切段，返回 (起始行号, 原文)。"""
    source = strip_fences(text) if skip_fenced else text
    result: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 1
    for lineno, line in enumerate(source.splitlines(), 1):
        if line.strip():
            if not buf:
                start = lineno
            buf.append(line)
        elif buf:
            result.append((start, "\n".join(buf)))
            buf = []
    if buf:
        result.append((start, "\n".join(buf)))
    return result


def shingles(text: str, size: int = 8) -> set[str]:
    flat = squeeze(text)
    if len(flat) <= size:
        return {flat}
    return {flat[i:i + size] for i in range(len(flat) - size + 1)}


def similarity(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return SequenceMatcher(None, squeeze(a), squeeze(b)).ratio()


def class_of(path: str, policy: dict) -> tuple[str, int, str]:
    """返回 (类别名, 上限, 单位)；上限 0 表示不限。"""
    for klass in policy.get("documents", {}).get("classes", []):
        if matches(path, klass.get("globs", [])):
            return klass.get("name", "?"), int(klass.get("max", 0)), klass.get("unit", "bytes")
    return "default", 0, "bytes"


def whitelisted(path: str, rule: str, policy: dict) -> str | None:
    for entry in policy.get("documents", {}).get("whitelist", []):
        if not matches(path, [entry.get("glob", "")]):
            continue
        rules = entry.get("rules") or []
        if not rules or rule in rules:
            return entry.get("reason", "白名单")
    return None


def markdown_links(text: str) -> list[tuple[int, str]]:
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in re.finditer(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", line):
            out.append((lineno, match.group(1)))
    return out


def anchor_of(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[`*_~]", "", text)
    text = re.sub(r"[^\w\u4e00-\u9fff\- ]", "", text)
    return re.sub(r"\s+", "-", text).strip("-")


# ------------------------------------------------------------------ 结果模型

@dataclass
class Result:
    rule: str
    name: str
    stage: str
    severity: str  # fail | warn
    status: str = "PASS"  # PASS | WARN | FAIL | SKIP
    measured: str = ""
    limit: str = ""
    details: list[str] = field(default_factory=list)
    fix: str = ""
    known: int = 0
    data: dict = field(default_factory=dict)

    def fail(self, detail: str) -> None:
        if self.severity == "warn":
            self.status = "WARN" if self.status != "FAIL" else self.status
        else:
            self.status = "FAIL"
        self.details.append(detail)

    def skip(self, why: str) -> None:
        if self.status != "FAIL":
            self.status = "SKIP"
        self.details.append(why)

    def as_dict(self) -> dict:
        return {
            "rule": self.rule,
            "name": self.name,
            "stage": self.stage,
            "severity": self.severity,
            "status": self.status,
            "measured": self.measured,
            "limit": self.limit,
            "known": self.known,
            "details": self.details,
            "fix": self.fix,
        }


def new_result(rule: dict, measured: str = "", limit: str = "") -> Result:
    return Result(
        rule=rule["id"],
        name=rule["name"],
        stage=rule["stage"],
        severity=rule["severity"],
        measured=measured,
        limit=limit,
        fix=rule.get("fix", ""),
    )


def command_detail(cmd: list[str], tail: str = "") -> str:
    line = "+ " + " ".join(cmd)
    return line if not tail else line + "\n" + tail
