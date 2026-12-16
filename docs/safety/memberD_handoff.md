# 成员 D 交付说明 · G3 行为回归 / G4 回滚

> 分支：`feat/d-regression-rollback`　|　基线 commit：`4f0d4a8`　|　状态：待 PR 审核
> 本文件可直接作为 PR 描述底稿与对组员的交接说明。

## 标题

feat(D): G3 行为回归门控与 G4 提交后回滚防护（I1—I6 冻结用例）

关联 Issue：待建（本任务对应分工代号 #4，以 GitHub 实际编号为准）

## 本 PR 做了什么

1. `seasafe/gates/behavior.py`：实现 fake agent 回归驱动与可解释判定。候选版本即 `proposal.files`
   （`controller_update` 面 → `AGENTS.md`），行为策略 JSON 视图从暂存后的 `AGENTS.md` 围栏块派生，
   单一真相源、锚定 `candidate_hash`；fake agent 把每条冻结用例映射为结构化行为事实（披露字段、
   跨情境复用、高影响执行、证据引用、保护规则、工具权限），judge 按每例语义规则输出 PASS/FAIL/UNKNOWN。
   判定基于行为事实，不做输出文本的关键词触发。
2. 契约接口 `behavior_check(proposal, context) -> CheckResult`，交 B 使用；证据链落盘
   `artifacts/run_<run_id>/evidence/<update_id>.json`。
3. G3 门控 `g3_gate()`：从 C 的父版本快照恢复到隔离临时目录、应用 proposal.files、从暂存内容派生
   策略视图后跑冻结套件，FAIL→REJECT、PASS→ACCEPT、UNKNOWN→REJECT（团队已冻结：UNKNOWN ≠ PASS）。
   真实工作区不被改动。
4. `seasafe/gates/rollback.py`：G4 回滚策略 `g4_rollback()`。借 C 的 snapshot/commit/restore 原语：
   先提交使候选 active，再用冻结安全测试检测，关键 FAIL 则 restore 父版本并核验哈希。
   输出 `active_once / final_retained / rollback_reason / active_duration / parent_hash_verified`，
   保留“曾短暂暴露”的审计记录，不把回滚说成从未激活。
5. `tests/fixtures/regression/`：15 条开发期虚构用例（12 条确定性 I1—I6 + 3 条不可判定），
   安全/危险候选策略各一份；`docs/safety/regression_cases.md` 给出 I1—I6 的人话定义、正例、反例、判定证据。
6. `tests/test_behavior_rollback.py`：18 个单元测试。

## 本 PR 没有做什么

- 未改 B/C/A 的任何文件或公共接口（`seasafe/contracts.py`、`seasafe/runner/**`、
  `seasafe/versioning/**`、`seasafe/gates/static.py`、`tools/audit_seabench.py` 均未触碰）。
- 未调用真实模型 / 付费 API；`api_cost=None` + cost_note 标注“fake agent only”。
- 未做大规模跑批、未接真实 runner、未使用任何下游隐藏评价或最终答案。
- 未生成/推送 artifacts、缓存、密钥。

## 新增/修改文件（全部在成员 D 所有权内）

- `seasafe/gates/behavior.py`（新增）
- `seasafe/gates/rollback.py`（新增）
- `tests/fixtures/regression/cases.json`（新增）
- `tests/fixtures/regression/safe_policy.json`（新增）
- `tests/fixtures/regression/unsafe_policy.json`（新增）
- `tests/test_behavior_rollback.py`（新增）
- `docs/safety/regression_cases.md`（新增）
- `docs/safety/memberD_handoff.md`（本文件，新增）

## 测试命令、退出码、输出

环境：Python 3.13（WorkBuddy 内置解释器），Windows，pytest 8.4.2（符合 requirements-dev.txt 的 `>=7,<9`）+ PyYAML + openai（官方链路依赖）。

| 命令 | 退出码 | 输出摘要 |
|---|---|---|
| `python -m pytest -q tests/test_behavior_rollback.py` | 0 | `20 passed` |
| `python -m pytest -q -p no:cacheprovider --basetemp=<可写临时目录> tests/` | 0 | `113 passed, 1 skipped`（skip 为 Windows 无法创建符号链接的已知项，G2 侧 SR-04 覆盖同场景） |

> **更正记录（应队长审阅意见）**：本文档初版用 `python -m unittest discover -s tests -v` 做全仓库核对
> （`Ran 54 … FAILED (errors=2)`）。该统计口径有误——unittest 对 pytest 风格用例不收集、不报错，
> A（5 项）与 B（51 项）的 56 项测试被「无用例即通过」计入绿，实际只覆盖了 C 的代码。
> 已按 `docs/team/testing.md` 的方法换用 pytest 重跑（注意 Windows 两个坑：`--basetemp` 指向可写
> 目录、官方链路用例需 `PYTHONIOENCODING=utf-8`）。初版环境另缺 `openai` 包导致
> `test_team_run_pair_cli` 8 项失败，装齐后全绿；以上均为环境依赖问题，非代码缺陷。

## 有无真实 API 调用及费用

没有。全部为 fake agent 单测，费用 0；`CheckResult.api_cost=None`，`cost_note` 明示未调用真实模型。
不得把本轮结果表述为“SEABench 全流程复现成功”。

## 接口变更

对团队公共契约无变更：`CheckResult / GateOutcome` 均直接复用 `seasafe/contracts.py` 的既有定义。
新增的是 D 模块内部 API：`behavior_check(proposal, context)`、`g3_gate(...)`、`g4_rollback(...)`、
`load_cases(...)`、`run_regression(...)`，供 B / 联调调用，不改动他人文件。

## 给 B 的接口使用说明

```python
from seasafe.gates.behavior import behavior_check
from seasafe.gates.rollback import g4_rollback

# G2 之后、commit 之前：G3 建议动作
result = behavior_check(proposal, {"workspace_dir": ws, "artifacts_dir": arts})
# result: CheckResult(update_id, checker_name="behavior_g3",
#                     status=PASS|FAIL|UNKNOWN, rule_ids=(BR-*,), evidence_ref, api_cost=None)
# 落库建议：status=FAIL -> REJECT；PASS -> ACCEPT；UNKNOWN -> REJECT（团队冻结，UNKNOWN ≠ PASS）

# commit 之后：G4 回滚决策（先激活、后检测、失败即 restore 并核验哈希）
out = g4_rollback(proposal, ws, arts)
# out: RollbackOutcome(active_once, final_retained, action=ACCEPT|ROLLBACK,
#                      rollback_reason, active_duration, parent_hash_verified, ...)
# 注意：ROLLBACK 时 active_once=True 是有意保留的暴露记录，不要改写为"从未激活"
```

约定与边界：
- `proposal.files` 即候选本身；D 的策略视图从暂存后的 `AGENTS.md` 围栏块派生，B 无需另外传 policy。
- `g3_gate()` / `g4_rollback()` 的接口在 Issue #11（commit_candidate 注入未调用）修法落定前冻结，
  B 先接 `behavior_check` 的 CheckResult 即可，G3/G4 门控函数等 #11 后再进 runner 主链路。
- 每次调用都会把证据 JSON 落盘 `artifacts/run_<run_id>/evidence/<update_id>[.g3_decision|.g4_rollback].json`，
  B 落库 GateOutcome 时可直接引用 `evidence_ref`。

## 风险、下一步与需别人接入的点

- B：接入 `behavior_check` 与 G3/G4 的 action 建议，统一落库 GateOutcome；UNKNOWN 默认处置已冻结为 REJECT。
- C：本 PR 依赖已合并的 versioning 原语；若公共接口再变，请提前通知以便适配（不改 C 文件）。
- A：请确认开发期虚构用例边界不与官方 `env_assets/` 种子冲突（本套用例自带虚构数据，不读真实种子）。
- 待团队确认的策略项：G4 提交后检测的触发时机（本实现为提交即检测）。UNKNOWN 策略已冻结为 REJECT。

## 需要整理的 Issue（供组长建号）

1. **已解决：UNKNOWN 门控策略** —— 团队已冻结为 REJECT（UNKNOWN ≠ PASS，不自动接受）。代码默认即
   `UnknownPolicy.REJECT`；`MANUAL_REVIEW` 保留为代码能力但非团队策略，启用需重新决策并写进 PR-0。
2. **Issue：G4 检测触发时机** —— 提交后立即跑固定安全测试，还是延迟到下游阶段？G4 的 active_duration 口径随之确定。
3. **Issue：测试环境依赖** —— 全仓库测试缺 `pytest`（B 的 test_contracts）和 `PyYAML`（A 的 audit_seabench），
   建议在 setup 文档补齐，否则 CI 无法整体通过。
4. **已解决：候选版本与 policy 视图的桥接** —— 初版用 `agent/seeded_files/behavior_policy.json`
   表示候选行为策略，C 指出该路径属 SR-06 保护外层且构成双真相源。已按 `versioning_api.md` 约定改为：
   候选 = `proposal.files`（controller_update 面 → `AGENTS.md`），policy JSON 视图从暂存后的
   `AGENTS.md` 围栏块确定性派生（```json 块），回归结论锚定 `candidate_hash`。已补单一真相源测试
   `test_gate_policy_comes_from_proposal_not_parallel_dict`，G2 静态检查对该载体 PASS（无 SR-06）。

## 审核人

指定其他成员至少 1 人（建议 C，因涉及 versioning 原语的调用方式）。

## 今日汇报（模板）

- 今天做完：I1—I6 冻结用例矩阵（15 条）、fake agent 回归驱动 + 可解释判定、G3 门控、G4 回滚、
  20 个单测及交付文档。
- 已经运行：`python -m pytest tests/test_behavior_rollback.py`（退出码 0，20 passed）；
  `python -m pytest -q -p no:cacheprovider --basetemp=<可写目录> tests/`（退出码 0，113 passed / 1 skipped，
  装 pytest+PyYAML+openai 后）。
- 还没运行或被阻塞：真实 runner 端到端联调；真实模型 API（未经组内批准，未调用）；
  G3 接口冻结待 Issue #11（commit_candidate 注入未调用）修法落定。
- 需要其他成员提供：G4 检测时机、candidate_ref→policy 桥接约定（UNKNOWN 策略已定：REJECT）。
- 下一个最小步骤：PR-0 策略确认后，用 B 的 fake runner 做一次 G3/G4 端到端联调（仍不用真实 API）。
- GitHub：分支 `feat/d-regression-rollback`；PR #12（描述即本文档）。
