"""CI 检查器自测：防止"检查器坏了却一直绿"。"""

from __future__ import annotations

import unittest

from ci.checks import diff as diff_checks
from ci.checks import docs as doc_checks
from ci.checks import meta
from ci.checks.common import (
    DiffInfo,
    anchor_of,
    class_of,
    compile_glob,
    paragraphs,
    sha1,
    shingles,
    similarity,
    squeeze,
)


def _policy_docs(max_default: int = 20480) -> dict:
    return {
        "documents": {
            "classes": [
                {"name": "planning", "globs": ["CLAUDE.md", "docs/ci/**"], "unit": "chars", "max": 3000},
                {"name": "entry", "globs": ["README.md"], "unit": "bytes", "max": 20480},
                {"name": "analysis", "globs": ["docs/testing.md"], "unit": "bytes", "max": 0},
                {"name": "default", "globs": ["**/*.md"], "unit": "bytes", "max": max_default},
            ],
            "whitelist": [{"glob": "notes/**", "rules": ["D1"], "reason": "本地记录"}],
        }
    }


class GlobTest(unittest.TestCase):
    def test_double_star(self):
        pattern = compile_glob("docs/**")
        self.assertTrue(pattern.match("docs/testing.md"))
        self.assertTrue(pattern.match("docs/ci/CI_SPEC.md"))
        self.assertFalse(pattern.match("src/a.cpp"))

    def test_basename_pattern(self):
        pattern = compile_glob("*.hpp")
        self.assertTrue(pattern.match("include/co_http/http_codec.hpp"))
        self.assertTrue(pattern.match("src/a.hpp"))
        self.assertFalse(pattern.match("src/a.cpp"))

    def test_question_mark(self):
        pattern = compile_glob("test_?.py")
        self.assertTrue(pattern.match("ci/tests/test_a.py"))
        self.assertFalse(pattern.match("ci/tests/test_ab.py"))


class DocTest(unittest.TestCase):
    def test_classification(self):
        policy = _policy_docs()
        self.assertEqual(class_of("docs/ci/CI_SPEC.md", policy)[0], "planning")
        self.assertEqual(class_of("README.md", policy)[0], "entry")
        self.assertEqual(class_of("docs/testing.md", policy)[0], "analysis")
        self.assertEqual(class_of("deploy/README.md", policy)[0], "entry")
        self.assertEqual(class_of("docs/other.md", policy)[0], "default")

    def test_paragraphs_and_dedupe_key(self):
        text = "第一段内容足够长。\n\n```\ncode fence\n```\n\n第二段。"
        paras = paragraphs(text, skip_fenced=True)
        self.assertEqual(len(paras), 2)
        self.assertEqual(paras[0][0], 1)
        first = ("a.md", 1, paras[0][1])
        second = ("b.md", 9, paras[0][1])
        key = doc_checks._dup_key(first, second)
        self.assertEqual(key, doc_checks._dup_key(second, first))
        self.assertNotEqual(key, doc_checks._dup_key(first, ("b.md", 9, "另一段")))

    def test_anchor(self):
        self.assertEqual(anchor_of("## 1. 为什么这样设计"), "1-为什么这样设计")
        self.assertEqual(anchor_of("### HTTP/1.1 与 keep-alive"), "http11-与-keep-alive")


class SimilarityTest(unittest.TestCase):
    def test_shingles_and_ratio(self):
        a = "同一段规则" * 40
        b = "同一段规则" * 40
        self.assertGreater(similarity(a, b), 0.99)
        self.assertGreater(len(shingles(a) & shingles(b)), 0)
        self.assertEqual(squeeze(" a \n b "), "a b")


class DiffBudgetTest(unittest.TestCase):
    def test_snapshot_delta(self):
        policy = {"diff": {"max_changed_lines": 10, "max_files": 2}}
        diff = DiffInfo(base="HEAD", files=[("M", "a.cpp")], added={"a.cpp": 20})
        baseline = {"diff": {"snapshot": {"a.cpp": 15}}}
        ctx = {"diff": diff, "scope": [], "approved_rules": set()}
        result = diff_checks.check_budget(policy, baseline, "run", ctx)[0]
        self.assertEqual(result.status, "PASS", result.details)
        self.assertIn("5 行", result.measured)

    def test_new_file_counts_fully(self):
        policy = {"diff": {"max_changed_lines": 10, "max_files": 2}}
        diff = DiffInfo(base="HEAD", files=[("??", "new.cpp")], added={"new.cpp": 11})
        ctx = {"diff": diff, "scope": [], "approved_rules": set()}
        result = diff_checks.check_budget(policy, {"diff": {"snapshot": {}}}, "run", ctx)[0]
        self.assertEqual(result.status, "FAIL")

    def test_scope_grandfathered(self):
        policy = {"diff": {"default_scope": ["src/**"]}}
        diff = DiffInfo(base="HEAD", files=[("M", "tests/a.py")], added={"tests/a.py": 3})
        ctx = {"diff": diff, "scope": [], "approved_rules": set()}
        result = diff_checks.check_scope(policy, {"diff": {"snapshot": {}}}, "run", ctx)[0]
        self.assertEqual(result.status, "FAIL")
        baseline = {"diff": {"snapshot": {"tests/a.py": 3}}}
        result = diff_checks.check_scope(policy, baseline, "run", ctx)[0]
        self.assertEqual(result.status, "PASS")
        self.assertEqual(result.known, 1)


class RatchetTest(unittest.TestCase):
    def test_metric_and_floor(self):
        policy = {
            "retry": {"max_attempts": 3},
            "documents": {"classes": [{"name": "planning", "globs": ["SPEC.md"], "max": 3000}]},
            "code": {"build": {"warning_budget": 0},
                     "complexity": {"max_cognitive": 25, "max_function_lines": 120},
                     "duplicates": {"max_reports": 15, "min_tokens": 80},
                     "unused": {"max_reports": 20, "min_symbol_length": 5}},
            "diff": {"max_changed_lines": 400, "max_files": 30},
            "tests": {"integration_timeout_s": 600},
            "documents": {
                "classes": [{"name": "planning", "globs": ["SPEC.md"], "max": 3000}],
                "dedupe": {"max_reports": 20, "min_chars": 100, "near_min_chars": 200, "ratio": 0.92},
            },
            "ratchet": {"max_keys": ["retry.max_attempts", "code.max_cognitive"],
                        "min_keys": ["documents.dedupe.min_chars"]},
        }
        self.assertEqual(meta.metric(policy, "retry.max_attempts"), 3)
        self.assertEqual(meta.metric(policy, "code.max_cognitive"), 25)
        floor = meta.policy_floor(policy)
        self.assertEqual(floor["documents.dedupe.min_chars"], 100)

    def test_loosened_detected(self):
        policy = {"retry": {"max_attempts": 5},
                  "ratchet": {"max_keys": ["retry.max_attempts"], "min_keys": []}}
        baseline = {"version": 1, "policy_floor": {"retry.max_attempts": 3}}
        ctx = {"approved_rules": set()}
        policy["version"] = 1
        result = meta.check_ratchet(policy, baseline, "run", ctx)[0]
        self.assertEqual(result.status, "FAIL")
        self.assertIn("放宽", result.details[0])


if __name__ == "__main__":
    unittest.main()
