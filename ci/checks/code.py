"""C1-C7：构建、格式、复杂度、重复代码、未使用代码、依赖方向、头文件自包含。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from . import RULES_BY_ID
from .common import (
    ROOT,
    files_under,
    matches,
    new_result,
    posix,
    read_text,
    sha1,
    shrink,
)

WARN_RE = re.compile(r"^(?P<file>[^:\n]+):(?P<line>\d+):(?P<col>\d+):\s*warning:\s*(?P<msg>.+)$")


def run_cmd(cmd: list[str], timeout: int, log_path: Path | None = None) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = proc.stdout or ""
        code = proc.returncode
    except FileNotFoundError:
        return 127, "命令不存在：" + cmd[0]
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return 124, out + f"\n[timeout] {' '.join(cmd)} 超过 {timeout}s"
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(out, encoding="utf-8", newline="\n")
    return code, out


def _rel(path: str) -> str:
    return posix(Path(path).resolve().relative_to(ROOT)) if path.startswith(str(ROOT)) else posix(path)


def check_build(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("build", {})
    result = new_result(RULES_BY_ID["C1"])
    build_dir = conf.get("build_dir", "build")
    timeout = int(conf.get("timeout_s", 900))
    log_path = ctx["log_dir"] / "build.log"
    jobs = int(conf.get("jobs", 0)) or (os.cpu_count() or 2)

    if conf.get("clean") or mode == "init":
        # 首次引入必须重新全量编译：增量构建不会重放未改动文件的警告，
        # 否则基线会漏记，CI 全新 checkout 时反而误判为"新增"。
        run_cmd(["cmake", "--build", build_dir, "--target", "clean"], timeout, None)

    configure = ["cmake", "-S", ".", "-B", build_dir, *conf.get("cmake_args", [])]
    code, out = run_cmd(configure, timeout, None)
    if code != 0:
        result.fail("cmake 配置失败")
        result.details.append(shrink(out[-1500:], 1200))
        result.measured = "configure failed"
        return [result]

    build = ["cmake", "--build", build_dir, "-j", str(jobs)]
    code, out = run_cmd(build, timeout, log_path)
    console = (out or "").strip()

    warnings = []
    for line in console.splitlines():
        match = WARN_RE.match(line.strip())
        if not match:
            continue
        file = _rel(match.group("file"))
        msg = re.sub(r"\s*\[-W[^\]]+\]\s*$", "", match.group("msg")).strip()
        warnings.append(f"{file}|{msg}")
    warnings = sorted(set(warnings))

    base_warn = set(baseline.get("code", {}).get("warnings", []))
    new_warns = sorted({w for w in warnings if w not in base_warn})
    budget = int(conf.get("warning_budget", 0))
    result.data["warnings"] = warnings

    if code != 0:
        result.fail("构建失败")
        tail = "\n".join(console.splitlines()[-40:])
        result.details.append(shrink(tail, 2500))
        result.measured = "build failed"
    elif mode in {"init", "update"}:
        result.known = len(warnings)
        if warnings:
            result.details.insert(0, f"已有 {len(warnings)} 条警告写入基线")
        result.measured = f"成功；警告 {len(warnings)} 条（写入基线）"
    else:
        if len(new_warns) > budget:
            result.fail(f"新增编译警告 {len(new_warns)} > 预算 {budget}")
            result.details.extend(new_warns[:20])
        result.measured = f"成功；警告 {len(warnings)} 条，新增 {len(new_warns)}"
    result.limit = f"warning_budget={budget}"
    result.details.append("日志：.ci/state/logs/build.log")
    return [result]


def _changed_lines(path: str, base: str) -> list[tuple[int, int]]:
    proc = subprocess.run(
        ["git", "-c", "core.autocrlf=true", "-c", "core.filemode=false",
         "diff", "-U0", base, "--", path],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ranges = []
    for line in proc.stdout.splitlines():
        match = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if match:
            start = int(match.group(1))
            count = int(match.group(2) or 1)
            if count > 0:
                ranges.append((start, start + count - 1))
    return ranges


def check_format(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("format", {})
    result = new_result(RULES_BY_ID["C2"])
    if not conf.get("enabled", True):
        result.skip("policy 关闭了格式检查")
        return [result]
    tool = shutil.which("clang-format")
    if not tool:
        result.fail("clang-format 未安装（无测量不放行）")
        return [result]
    config = ROOT / conf.get("config", ".clang-format")
    if not config.exists():
        result.fail(f"缺少格式配置 {conf.get('config')}")
        return [result]

    diff = ctx["diff"]
    targets = [
        path for path in diff.paths
        if (ROOT / path).is_file()
        and matches(path, conf.get("include", []))
        and not matches(path, conf.get("exclude", []))
    ]
    base_keys = set(baseline.get("code", {}).get("format", []))
    violations = []
    status_of = {path: status for status, path in diff.files}
    timeout = int(conf.get("timeout_s", 120))
    for path in targets:
        if status_of.get(path) == "??":
            ranges = [(1, 10 ** 9)]
        else:
            ranges = _changed_lines(path, ctx["base"])
            if not ranges:
                continue
        proc = subprocess.run(
            [tool, "--style=file", f"--assume-filename={path}"],
            cwd=str(ROOT),
            input=read_text(ROOT / path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode != 0:
            result.fail(f"clang-format 执行失败：{path}")
            result.details.append(shrink(proc.stderr, 300))
            continue
        original = read_text(ROOT / path).splitlines()
        formatted = proc.stdout.splitlines()
        for start, end in ranges:
            for number in range(start, min(end, len(original)) + 1):
                left = original[number - 1].rstrip()
                right = formatted[number - 1].rstrip() if number - 1 < len(formatted) else ""
                if left != right:
                    key = f"{path}|{sha1(left)}"
                    violations.append((key, f"{path}:{number} 格式不符：{shrink(left, 60)}"))

    known = 0
    for key, message in violations:
        if key in base_keys:
            known += 1
            continue
        if mode in {"init", "update"}:
            if len(result.details) < 15:
                result.details.append(message + "（写入基线）")
            continue
        if len(result.details) < 15:
            result.fail(message)
    result.known = known
    result.data["format"] = [key for key, _ in violations]
    result.measured = f"改动文件 {len(targets)}，格式差异 {len(violations)}，已知 {known}"
    result.limit = "改动行必须符合 .clang-format"
    return [result]


def check_complexity(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("complexity", {})
    result = new_result(RULES_BY_ID["C3"])
    tool = shutil.which(conf.get("tool", "clang-tidy"))
    if not tool:
        result.fail("clang-tidy 未安装（无测量不放行）")
        return [result]
    build_dir = policy.get("code", {}).get("build", {}).get("build_dir", "build")
    compile_db = ROOT / build_dir / "compile_commands.json"
    if conf.get("require_compile_db", True) and not compile_db.exists():
        result.fail("缺少 compile_commands.json；先跑构建阶段")
        return [result]

    diff = ctx["diff"]
    targets = [p for p in diff.paths if p.endswith(".cpp") and (ROOT / p).is_file()]
    analyzed = baseline.get("code", {}).get("analyzed", {})
    if mode == "run" and analyzed:
        targets = [p for p in targets
                   if analyzed.get(p) != sha1((ROOT / p).read_bytes())]
    base_keys = set(baseline.get("code", {}).get("complexity", []))
    timeout = int(conf.get("timeout_s", 600))
    found = []
    for path in targets:
        cmd = [
            tool,
            "-p", build_dir,
            f"--checks={conf.get('checks', '-*')}",
            "--quiet",
            path,
        ]
        code, out = run_cmd(cmd, timeout)
        if code == 124:
            result.fail(f"clang-tidy 超时：{path}")
            continue
        for line in out.splitlines():
            match = re.match(r"^(.+?):(\d+):(\d+):\s*warning:\s*(.+?)(?:\s*\[([\w.,-]+)\])?$", line)
            if not match:
                continue
            check = match.group(5) or "unknown"
            if "function-size" not in check and "cognitive-complexity" not in check:
                continue
            message = match.group(4)
            func_match = re.search(r"function '([^']+)'", message)
            function = func_match.group(1) if func_match else "?"
            file = posix(Path(match.group(1)).resolve().relative_to(ROOT)) \
                if match.group(1).startswith(str(ROOT)) else posix(match.group(1))
            found.append((f"{file}|{check}|{function}", f"{file}:{function} {message}"))

    known = 0
    for key, message in found:
        if key in base_keys:
            known += 1
            continue
        if mode in {"init", "update"}:
            if len(result.details) < 15:
                result.details.append(message + "（写入基线）")
            continue
        if len(result.details) < 15:
            result.fail(message)
    result.known = known
    result.data["complexity"] = [key for key, _ in found]
    result.measured = f"分析 {len(targets)} 个改动 .cpp，超限 {len(found)}，已知 {known}"
    result.limit = f"cognitive≤{conf.get('max_cognitive')} 行数≤{conf.get('max_function_lines')}"
    return [result]


IDENT_RE = re.compile(r"[A-Za-z_]\w*|\d+|[^\sA-Za-z0-9_]")


def _tokens(text: str) -> list[str]:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    text = re.sub(r'"(?:\\.|[^"\\])*"', '""', text)
    text = re.sub(r"'(?:\\.|[^'\\])*'", "''", text)
    return IDENT_RE.findall(text)


def check_duplicates_code(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("duplicates", {})
    result = new_result(RULES_BY_ID["C4"])
    size = max(20, int(conf.get("min_tokens", 80)))
    max_reports = int(conf.get("max_reports", 15))
    files = files_under(conf.get("include", []), conf.get("exclude", []))

    groups: dict[str, list[tuple[str, int]]] = {}
    for path in files:
        tokens = _tokens(read_text(ROOT / path))
        for offset in range(0, max(0, len(tokens) - size + 1)):
            key = sha1(" ".join(tokens[offset:offset + size]))
            groups.setdefault(key, []).append((path, offset))

    duplicates = {}
    for key, places in groups.items():
        if len(places) < 2:
            continue
        files_hit = {p for p, _ in places}
        if len(files_hit) == 1 and places[-1][1] - places[0][1] < size:
            continue
        duplicates[key] = places

    base_keys = set(baseline.get("code", {}).get("duplicates", []))
    measured = 0
    for key, places in duplicates.items():
        measured += 1
        sample = ", ".join(f"{p}:{o}" for p, o in places[:4])
        if key in base_keys:
            result.known += 1
            continue
        if mode in {"init", "update"}:
            if len(result.details) < max_reports:
                result.details.append(f"{size} tokens @ {sample}（写入基线）")
            continue
        if len(result.details) < max_reports:
            result.fail(f"重复 {size} tokens：{sample}")
    result.data["duplicates"] = sorted(duplicates)
    result.measured = f"扫描 {len(files)} 文件，重复组 {measured}，已知 {result.known}"
    result.limit = f"min_tokens={size}"
    return [result]


DEF_RE = re.compile(
    r"(?m)^[ \t]*(?:static[ \t]+|inline[ \t]+|virtual[ \t]+|constexpr[ \t]+|explicit[ \t]+)*"
    r"[A-Za-z_][\w:<>,\*&\s]*?[ \t]+(\w+)[ \t]*\([^;{}]*\)[ \t]*(?:const[ \t]*)?\{"
)
KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "sizeof", "do", "else"}


def check_unused(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("unused", {})
    result = new_result(RULES_BY_ID["C5"])
    min_len = int(conf.get("min_symbol_length", 5))
    max_reports = int(conf.get("max_reports", 20))
    diff = ctx["diff"]
    targets = [
        p for p in diff.paths
        if (ROOT / p).is_file() and matches(p, conf.get("include", []))
    ]
    corpus = "\n".join(read_text(ROOT / p) for p in files_under(conf.get("include", [])))
    base_keys = set(baseline.get("code", {}).get("unused", []))
    names = []
    for path in targets:
        for match in DEF_RE.finditer(read_text(ROOT / path)):
            name = match.group(1)
            if name in KEYWORDS or name == "main" or name.startswith("test_") or len(name) < min_len:
                continue
            if name.startswith("operator"):
                continue
            names.append((f"{path}|{name}", name))

    unused_keys = []
    for key, name in names:
        count = len(re.findall(r"\b" + re.escape(name) + r"\b", corpus))
        if count > 1:
            continue
        unused_keys.append(key)
        if key in base_keys:
            result.known += 1
            continue
        if mode in {"init", "update"}:
            if len(result.details) < max_reports:
                result.details.append(f"{key.split('|')[0]} 定义 {name} 无引用（写入基线）")
            continue
        if len(result.details) < max_reports:
            result.fail(f"{key.split('|')[0]} 定义 {name} 无引用（启发式，warn）")
    result.data["unused"] = unused_keys
    result.measured = f"检查 {len(names)} 个定义，疑似未使用 {len(unused_keys)}"
    result.limit = "仅提示，交人工判断抽象是否必要"
    return [result]


INCLUDE_RE = re.compile(r'^\s*#include\s+["<]([^">]+)[">]')


def _layers(policy: dict) -> tuple[dict, dict]:
    owner = {}
    may = {}
    for layer in policy.get("code", {}).get("layering", {}).get("layers", []):
        name = layer.get("name")
        may[name] = set(layer.get("may_include", []))
        for file in layer.get("files", []):
            owner[file] = name
    return owner, may


def check_layering(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("layering", {})
    result = new_result(RULES_BY_ID["C6"])
    owner, may = _layers(policy)
    files = files_under(conf.get("project_globs", []))
    forbidden = conf.get("forbidden_includes_in_project", [])
    base_keys = set(baseline.get("code", {}).get("layering", []))
    found = []

    for path in files:
        layer = owner.get(Path(path).name)
        for line in read_text(ROOT / path).splitlines():
            match = INCLUDE_RE.match(line)
            if not match:
                continue
            include = match.group(1)
            if conf.get("forbid_include_cpp") and include.endswith(".cpp"):
                found.append((f"{path}|cpp|{include}", f"{path} 直接包含实现文件 {include}"))
            for bad in forbidden:
                if bad in include:
                    found.append((f"{path}|forbidden|{include}",
                                  f"{path} 引用第三方内部实现 {include}"))
            if not layer:
                continue
            target = owner.get(Path(include).name)
            if not target or target == layer:
                continue
            if target not in may.get(layer, set()):
                found.append((
                    f"{path}|{layer}->{target}|{include}",
                    f"{path}（{layer}）不得依赖 {target}：{include}",
                ))

    for key, message in found:
        if key in base_keys:
            result.known += 1
            continue
        if mode in {"init", "update"}:
            if len(result.details) < 20:
                result.details.append(message + "（写入基线）")
            continue
        if len(result.details) < 20:
            result.fail(message)
    result.data["layering"] = [key for key, _ in found]
    result.measured = f"扫描 {len(files)} 文件，违规 {len(found)}，已知 {result.known}"
    result.limit = "依赖只能指向本层允许的下层"
    return [result]


def check_headers(policy: dict, baseline: dict, mode: str, ctx: dict) -> list:
    conf = policy.get("code", {}).get("headers", {})
    result = new_result(RULES_BY_ID["C7"])
    if not conf.get("enabled", True):
        result.skip("policy 关闭了头文件自包含检查")
        return [result]
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        result.fail("找不到 g++/clang++（无测量不放行）")
        return [result]
    headers = files_under(conf.get("include", []), conf.get("exclude", []))
    analyzed_h = baseline.get("code", {}).get("headers_analyzed", {})
    if mode == "run" and analyzed_h:
        headers = [h for h in headers if analyzed_h.get(h) != sha1((ROOT / h).read_bytes())]
    timeout = int(conf.get("timeout_s", 300))
    std = conf.get("std", "c++20")
    flags = conf.get("cxxflags", ["-fsyntax-only"])
    base_keys = set(baseline.get("code", {}).get("headers", []))
    failures = []
    for header in headers:
        cmd = [compiler, f"-std={std}", *flags, "-x", "c++-header", header]
        code, out = run_cmd(cmd, timeout)
        if code != 0:
            failures.append((header, out))
    for header, out in failures:
        if header in base_keys:
            result.known += 1
            continue
        if mode in {"init", "update"}:
            if len(result.details) < 10:
                result.details.append(f"{header} 不能独立编译（写入基线）")
            continue
        if len(result.details) < 10:
            result.fail(f"{header} 不能独立编译")
            result.details.append(shrink(out, 400))
    result.data["headers"] = [header for header, _ in failures]
    result.measured = f"{len(headers)} 个头文件，失败 {len(failures)}，已知 {result.known}"
    result.limit = "每个头文件单独 #include 必须可编译"
    return [result]
