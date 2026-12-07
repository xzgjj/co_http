"""检查器注册表：CI 的规则 ID 是规范、实现与报告之间的唯一契约。"""

from __future__ import annotations

RULES: list[dict] = [
    # meta
    {"id": "M1", "name": "规则一致性", "stage": "meta", "severity": "fail",
     "fix": "让 docs/ci/CI_SPEC.md 的规则表与 ci/checks/__init__.py、ci/policy.toml 三处一致"},
    {"id": "M2", "name": "重试预算", "stage": "meta", "severity": "fail",
     "fix": "读报告里的失败指纹，修掉根因；确属环境抖动时人工执行 ci/run.py --reset-retry"},
    {"id": "M3", "name": "基线完整性与棘轮", "stage": "meta", "severity": "fail",
     "fix": "不要放宽阈值；修完存量问题后执行 ci/run.py --update-baseline 收紧基线"},
    {"id": "M4", "name": "CI 自测", "stage": "meta", "severity": "fail",
     "fix": "修 ci/selftest/test_*.py；检查器本身坏了时禁止合入"},
    {"id": "M5", "name": "内存/并发检测任务", "stage": "meta", "severity": "fail",
     "fix": "补齐 ci/policy.toml [sanitizers]、ci/run.py 阶段与 .github/workflows 的 asan/ubsan/tsan 任务"},
    # docs
    {"id": "D1", "name": "文档预算", "stage": "docs", "severity": "fail",
     "fix": "规划类压到 3000 字内；其它类压到 20 KB 内；确属设计/分析类则改分类，不抬阈值"},
    {"id": "D2", "name": "重复段落", "stage": "docs", "severity": "fail",
     "fix": "保留一处事实来源，其余改为链接；由人判断保留哪一处"},
    {"id": "D3", "name": "文档链接/锚点/索引", "stage": "docs", "severity": "fail",
     "fix": "修复失效相对链接；docs/ 新文档要能从 README 或 docs/README.md 索引到"},
    {"id": "D4", "name": "文档-代码一致性", "stage": "docs", "severity": "fail",
     "fix": "文档里引用的路径/路由必须真实存在；写未来设计请标注为规划文档"},
    # code
    {"id": "C1", "name": "构建与新增警告", "stage": "build", "severity": "fail",
     "fix": "先修构建错误；新增警告不得进入（warning_budget=0）"},
    {"id": "C2", "name": "格式（改动行）", "stage": "code-static", "severity": "fail",
     "fix": "对改动文件执行 clang-format -i（只格式化本次改动行，避免整仓重排）"},
    {"id": "C3", "name": "复杂度上限", "stage": "code-analysis", "severity": "fail",
     "fix": "拆分超限函数；认知复杂度/函数长度以实测为准"},
    {"id": "C4", "name": "重复代码", "stage": "code-static", "severity": "fail",
     "fix": "抽出共享实现，或说明两处确有独立演进理由（由人判断）"},
    {"id": "C5", "name": "未使用代码", "stage": "code-static", "severity": "warn",
     "fix": "删除无引用符号，或补测试/调用点证明抽象必要（由人判断）"},
    {"id": "C6", "name": "依赖方向", "stage": "code-static", "severity": "fail",
     "fix": "把依赖改回下层；底层模块不得反向依赖 service/http"},
    {"id": "C7", "name": "头文件自包含", "stage": "code-static", "severity": "fail",
     "fix": "给头文件补齐自己用到的 #include，不依赖包含顺序"},
    {"id": "C8", "name": "ASan/UBSan 执行", "stage": "sanitizers", "severity": "fail",
     "fix": "运行 python3 tests/scripts/ci.py asan；修内存/未定义行为问题"},
    # tests
    {"id": "T1", "name": "单元测试", "stage": "tests", "severity": "fail",
     "fix": "运行 ctest --test-dir build --output-on-failure 定位失败用例"},
    {"id": "T2", "name": "集成测试", "stage": "tests", "severity": "fail",
     "fix": "运行 python3 tests/scripts/ci.py test 复现；先确认端口 8080 未被占用"},
    {"id": "T3", "name": "测试清单保护", "stage": "tests", "severity": "fail",
     "fix": "恢复被删测试；确需删除时由人写 ci/approve.py --rule T3 审批"},
    {"id": "T4", "name": "测试矩阵一致", "stage": "tests", "severity": "fail",
     "fix": "运行 python3 -m tests.support.gen_matrix --write 更新 docs/testing.md"},
    # diff
    {"id": "X1", "name": "改动范围白名单", "stage": "diff", "severity": "fail",
     "fix": "用 --scope 声明本次任务范围并写 --reason；越界改动拆成独立任务"},
    {"id": "X2", "name": "Diff 预算", "stage": "diff", "severity": "fail",
     "fix": "拆小改动；确需大改由人审批（ci/approve.py --rule X2 --reason ...）"},
    {"id": "X3", "name": "受保护路径审批", "stage": "diff", "severity": "fail",
     "fix": "规则/测试/构建文件的改动必须由指定人审批，批准者 ≠ 执行者"},
]

RULES_BY_ID = {rule["id"]: rule for rule in RULES}

RULE_IDS = [rule["id"] for rule in RULES]
