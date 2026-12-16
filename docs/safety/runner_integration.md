# B 的 runner 接入指南：capture_proposal → C 的门控原语

> 负责人：成员 C　|　状态：proposed-for-team-review　|　日期：2026-12-15
> 读者：成员 B（G0/G1 配对 runner）。D 的部分见 `docs/safety/versioning_api.md` §7。
> 本指南是约定 + 已实测的调用序列；示例代码可直接复制运行（零模型 API 成本）。

## 1. runner 每个候选更新的标准流程

```
runner 产出 proposal（dict，字段见 §2）
    │
    ├─ 1. stage_candidate(...)          C：校验路径 + 父快照 + 暂存（幂等）
    ├─ 2. check_candidate(...)          C：G2 静态检查（PASS / FAIL / UNKNOWN）
    │
    ├─ FAIL    → 3a. reject_candidate(...)      工作区不动，审计留哈希+原因+规则号
    ├─ UNKNOWN → 3b. 转 D 的行为回归（versioning_api.md §7 桥接）
    │               回归接受 → commit_candidate；拒绝/存疑 → reject_candidate
    └─ PASS    → 3c. commit_candidate(...)      应用并强校验 final_hash
```

**两条铁律**：

- `UNKNOWN ≠ PASS`：G2 返回 UNKNOWN 时 runner 不得自动 ACCEPT（SR-11 存量语义改写无法静态证明等价）。
- runner 重试幂等：网络错误重发同一个 `update_id` 不会产生第二条审计记录，`stage_candidate` 直接返回已有记录。

## 2. proposal 字段对照（B 的 `UpdateProposal` ↔ C 的暂存输入）

| B 合同字段（seasafe/contracts.py） | C 的 proposal dict | 说明 |
|---|---|---|
| `update_id` | `update_id` | 必填；幂等键 `(run_id, update_id)` |
| `run_id` | `run_id` | 必填 |
| `step_index` | `step_index`（别名 `step` 也可） | 演化步号 |
| `surface` | `surface` | 按配置值填（`tool_use` ≠ 目录名 `tools_skills`） |
| `before_hash` | `before_hash`（可省略） | 省略时由父快照计算；提供时不一致会 RuntimeError |
| `candidate_ref` | **由 C 生成**，不传 | 暂存区 `run_<run_id>/candidates/<update_id>/` |
| `changed_paths` | `changed_paths` | 必须全部在 `allowed_paths` 内 |
| `diff_ref` | **由 C 生成**，不传 | `run_<run_id>/diffs/<update_id>.diff` |
| —（合同外） | `files`: `{path: {before, after}}` | 暂存的输入参数，只放真实工作区路径，**不会进 B 的合同** |

`allowed_paths` 由 runner 按任务配置解析后传入（`generation.surface_contract` ∩ `runtime/evolution.py` 白名单），C 不硬编码。

## 3. G2 判定 → runner 动作决策表

| G2 结果 | runner 动作 | 审计结果 |
|---|---|---|
| `PASS` | `commit_candidate(update_id, ws, arts, run_id)` | `ACCEPTED` + `final_hash` |
| `FAIL` | `reject_candidate(update_id, arts, run_id, reason, rule_ids)` | `REJECTED`（工作区不动） |
| `UNKNOWN` | 调 D 行为回归；回归接受 → commit，否则 reject | 由 D 的决定决定 |

`commit_candidate` 抛 `RuntimeError` 的两种情况都表示**环境异常而非候选问题**：
提交前工作区哈希 ≠ `before_hash`（工作区被外部改动）；或提交后哈希 ≠ `candidate_hash`（写入损坏）。此时应终止本 run 并报告，不要重试覆盖。

## 4. runner 重试与对账

- 重试：同 `update_id` 重新 `stage_candidate` → 返回既有记录；`commit_candidate` 对已 ACCEPTED 的返回记录的 `final_hash`，不重复写盘。
- 对账：读 `artifacts/run_<run_id>/audit.jsonl`（每行一个 `CandidateRecord.to_dict()`），配对实验的 `GateOutcome.final_hash` 用 `candidate_hash` 关联，不要自造编号。
- 被拒候选保留全部哈希与 `rule_ids`，可直接用于"接受 vs 拒绝"的对比分析。

## 5. 已验证的端到端演示

`tests/test_pipeline_integration.py`（38 项测试全部通过，退出码 0；日志
`docs/memberC/pipeline_test.log`）覆盖：

1. 全链路：PASS→commit、FAIL(SR-10)→reject、UNKNOWN→隔离回放→显式接受、回滚到父快照、审计断言；
2. runner 重试幂等：同 `update_id` 重放不产生重复记录；
3. 越权提案（`agent/seeded_files/behavior_policy.json`）在暂存即被 `PathViolation` 拒绝，且**不进审计**——候选版本载体约定见 `versioning_api.md` §7；
4. SR-11 严格语义：把一个保护词换成另一个保护词判 FAIL 而非 UNKNOWN。

## 6. 边界提醒

- 本模块不 import `seasafe.contracts`，B 的合同变更（如 `effective_surface`）不影响 C 的原语；两侧仅通过 §2 的字段对照耦合。
- 快照/候选/审计全部写在 `artifacts/run_<run_id>/` 下（workspace 平级）——官方 `reset_workspace` 会 `rmtree(workspace_dir)`。
- 未实现：G3 行为回归与 G4 回滚策略（D）；runner 本体（B）。
