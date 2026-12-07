# co_http CI 规范（CI_SPEC）

> 状态：**已实现**。入口 `ci/run.py`（Linux/WSL）与 `ci/run.ps1`（Windows→WSL2）；
> 机器可读策略 `ci/policy.toml`（唯一阈值来源）；基线 `ci/baseline.json`（实测生成）；测试清单 `ci/tests/inventory.json`。
> 本文件属"规划与要求文档"（≤3000 字）。

## 1. 设计目标

Agentic 时代的 CI 同时做两件事：**阻止坏状态进入主干**，以及**给 Agent 一条可执行的修正命令**（每条失败都带 `fix`）。每条规则都写成"机器可判定 → 拦；判定不了 → 人工批准"，不靠文档劝人自觉。

## 2. 判定原则（不可协商）

1. **首次引入即基线**：存量问题由 `--init` 实测写入基线，之后只阻断新增问题。
2. **规则只严不松**：规则/基线/测试/构建文件的改动属受保护变更，须指定人批准（X3）。
3. **阈值只紧不宽**：`--update-baseline` 只能收紧；放宽直接拒绝（M3）。
4. **判定只认实测**：所有结论来自测量值；无测量 = FAIL/SKIP，不允许"声明通过"。
5. **例外由人批准**：审批绑定当前 diff 指纹，改动即失效；批准者 ≠ 执行者。
6. **重试有上限**：同一失败指纹连续 3 次即停止（M2），交人工，避免无限循环。

## 3. 规则表

| ID | 名称 | 阶段 | 严重度 |
|---|---|---|---|
| M1 | 规则一致性（规范↔策略↔实现） | meta | fail |
| M2 | 重试预算 | meta | fail |
| M3 | 基线完整性与棘轮 | meta | fail |
| M4 | CI 自测 | meta | fail |
| M5 | 内存/并发检测任务存在 | meta | fail |
| D1 | 文档预算 | docs | fail |
| D2 | 重复段落 | docs | fail |
| D3 | 文档链接/锚点/索引 | docs | fail |
| D4 | 文档-代码一致性 | docs | fail |
| C1 | 构建与新增警告 | build | fail |
| C2 | 格式（改动行） | code-static | fail |
| C3 | 复杂度上限 | code-analysis | fail |
| C4 | 重复代码 | code-static | fail |
| C5 | 未使用代码 | code-static | warn |
| C6 | 依赖方向 | code-static | fail |
| C7 | 头文件自包含 | code-static | fail |
| C8 | ASan/UBSan 执行 | sanitizers | fail |
| T1 | 单元测试 | tests | fail |
| T2 | 集成测试 | tests | fail |
| T3 | 测试清单保护 | tests | fail |
| T4 | 测试矩阵一致 | tests | fail |
| X1 | 改动范围白名单 | diff | fail |
| X2 | Diff 预算 | diff | fail |
| X3 | 受保护路径审批 | diff | fail |

## 4. 阈值与文档分类

- 规划/要求类（`CLAUDE.md`、`AGENTS.md`、`SPEC.md`、`cli.md`、`implementation_plan*`、`docs/ci/**`）：≤3000 非空白字符。
- 入口类（`README.md`）：≤20 KB；其余默认 ≤20 KB。
- 设计类（`docs/design*`、`docs/SPEC-*.md`）与分析类（`docs/testing.md`、`notes/**`）：不设上限，但仍查重复段落与链接。
- 存量例外写 `[[documents.whitelist]]`（glob + 规则 + 理由）；新文件不得加白名单，规则只严不松。
- 代码阈值：认知复杂度 ≤25、函数 ≤120 行、重复代码 ≥80 tokens、编译警告预算 0、单次改动 ≤400 行/30 文件。

## 5. 流程与退出码

```bash
python3 ci/run.py --list                 # 规则清单
python3 ci/run.py --init                 # 首次：实测写基线
python3 ci/run.py                        # 每次修改后（quick：静态+构建+单测）
python3 ci/run.py --profile full         # quick + 集成 + ASan/UBSan + 压测
python3 ci/run.py --profile deep         # full + TSan 深检
python3 ci/run.py --scope 'docs/**' --reason '补 CI 说明'
python3 ci/run.py --update-baseline      # 修完存量问题后收紧
python3 ci/run.py --reset-retry          # 人工解除重试预算
python3 ci/approve.py --rule X3 --paths 'ci/policy.toml' --approver xzgjj --reason '…'
```

Windows：`pwsh -File ci/run.ps1 <同样参数>`。退出码：0 通过；1 阻断；2 用法/配置错误；3 重试耗尽；4 内部错误。

## 6. 人工判断边界

- 超预算/重复段落：CI 只报"哪里超了/哪两处重复"，删哪一处由人定。
- 抽象是否必要（C4/C5）：启发式只标记，不替人设计。
- 超出范围是否批准（X1/X2）：批准必须写理由。
- 行为变更是否合理（T3/X3）：测试、规则、基线的改动必须由人批准。

## 7. 已知边界

- 本地审批是"防误操作/防静默绕过"的信任模型，不防伪造；服务器侧以 PR Review 为批准来源。
- 格式/复杂度只查本次改动行/改动文件，避免整仓重排的大 diff。
- 冒烟测试固定端口 8080 且逐用例重启，失败先确认端口未占用。
- TSan 只在 `ci-deep.yml` 定时/手动跑；ASan/UBSan 每次 full 必跑。
