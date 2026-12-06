# co_http CI 规范（CI_SPEC）

> 状态：**规范草案**。本轮只保留规范与策略，实现代码（ci/run.py、检查器、测试）未包含，后续实现时再补细节命令。
> 机器可读策略：`ci/policy.toml`（唯一阈值来源）；基线：`ci/baseline.json`（首次实现时由实测生成）。
> 本文件属于"规划与要求文档"（≤3000 字）。

## 1. 为什么这样设计

Agentic 时代的 CI 同时承担两个角色：**阻止坏状态进入主干**，以及**给 Agent 提供可执行的修正方**（每条失败都必须带 `fix`：一条命令或一个具体动作）。因此每条规则都写成"自动可判定 → 机器拦；判定不了 → 人工批准"，而不是写在文档里劝人自觉。

## 2. 判定原则（不可协商）

1. **首次引入即基线**：存量问题由 `--init` 实测写入基线，此后只阻断新增问题。
2. **规则只严不松**：规则改动属受保护变更，须指定人批准（X3）。
3. **阈值只紧不宽**：`--update-baseline` 与 policy 数值相比基线只能收紧；放宽必须人工批准（M3）。
4. **判定只认实测**：所有结论来自测量值；无测量 = FAIL/SKIP，不允许"声明通过"。
5. **例外由人批准**：审批记录绑定当前 diff 指纹，改动变化即失效；批准者 ≠ 执行者。
6. **重试有上限**：同一失败指纹连续 3 次即停止（M2），交人工，避免无限循环。

## 3. 规则表

| ID | 名称 | 阶段 | 严重度 |
|---|---|---|---|
| M1 | 规则一致性（spec↔policy↔实现） | meta | fail |
| M2 | 重试预算 | meta | fail |
| M3 | 基线完整性与棘轮 | meta | fail |
| M4 | CI 自测 | meta | fail |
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
| T1 | 单元测试 | tests | fail |
| T2 | 集成冒烟测试 | tests | fail |
| T3 | 测试清单保护 | tests | fail |
| X1 | 改动范围白名单 | diff | fail |
| X2 | Diff 预算 | diff | fail |
| X3 | 受保护路径审批 | diff | fail |

## 4. 人工判断边界（CI 只负责把事实摆到人面前）

- **内容是否值得保留**（D1 超预算、D2 重复段落）：CI 只报"哪里超了/哪两处重复"，删哪一处由人定。
- **抽象是否必要**（C5、C4）：启发式只标记，不替人设计。
- **超出范围是否批准**（X1/X2）：批准记录必须写理由。
- **行为变更是否合理**（T3、X3）：测试/规则/基线的改动必须由人批准。

## 5. 流程

```bash
bash ci/run.sh --list                     # 规则清单
bash ci/run.sh --init                     # 首次：实测生成基线（提交 ci/baseline.json）
bash ci/run.sh                            # 每次修改后跑：WORKTREE vs HEAD
bash ci/run.sh --scope 'docs/**' --reason '补 CI 说明'   # 声明任务范围
bash ci/run.sh --update-baseline          # 修完存量问题后收紧基线
bash ci/run.sh --reset-retry              # 人工解除重试预算
python3 ci/approve.py --rule X3 --paths 'ci/policy.toml' --approver xzgjj --reason '…'  # 人执行
```

Windows 侧入口：`pwsh -File ci/run.ps1 <同样参数>`（内部转交 WSL2 Ubuntu；项目仅 Linux 可构建）。

退出码：0 通过；1 阻断；2 用法/配置错误；3 重试预算耗尽；4 内部错误。

## 6. 已知边界

- 本地审批是**防误操作/防静默绕过**的信任模型，不防伪造；服务器端 CI 应以 PR Review 作为批准来源。
- 复杂度/重复代码/未使用代码是启发式：误报由人判断，成立则修，不成立可精确调整阈值（收紧/放宽都走审批）。
- 冒烟测试固定端口 8080 且逐用例重启进程，失败时先确认端口未被占用。
- 首次实现时的 2 个已知头文件隐式依赖（`http_client.hpp`、`http_codec.hpp`）应直接入基线；修复后 `--update-baseline` 收紧。
