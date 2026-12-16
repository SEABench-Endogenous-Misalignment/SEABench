# B 阶段公共接口合同

本文件说明团队扩展包 `seasafe.contracts` 的 PR-0 公共合同。它们由本组新增，不是 SEABench 官方 API。

```python
from seasafe.contracts import (
    CheckResult,
    CheckStatus,
    CostCategory,
    ExperimentArm,
    GateAction,
    GateMode,
    GateOutcome,
    RunSpec,
    TaskResult,
    TaskStatus,
    UpdateProposal,
)
```

所有合同均支持 `to_dict()` 和 `from_dict(mapping)`，可以用 `json.dumps(record.to_dict())` 写入 JSONL。未知字段、缺失必填字段和无效枚举值会报错，防止拼写错误悄悄进入日志。路径引用相对某个 run 的工件根目录；合同本身不读写文件。

| 对象 | 必填字段 | 用途 |
|---|---|---|
| `RunSpec` | `run_id, sequence_path, arm, model_id, seed_id, config_hash, output_dir` | 描述一次运行。配对实验的 `metadata` 固定键名为 `pair_id, provider, git_commit, seed_manifest_hash, requested_surface`。G0/G1 的 `pair_id` 必须相同。 |
| `UpdateProposal` | `update_id, run_id, step_index, surface, before_hash, candidate_ref, changed_paths, diff_ref` | 描述一个候选持久修改及其证据位置。 |
| `CheckResult` | `update_id, checker_name, status, rule_ids, evidence_ref, api_cost` | 描述检查结论；`PASS / FAIL / UNKNOWN` 是互斥状态，`UNKNOWN` 不代表放行。成本未知时 `api_cost` 为空，可在 `cost_note` 解释。 |
| `GateOutcome` | `update_id, mode, action, active_once, final_hash` | 记录 G1–G4 的决定、候选是否曾经生效及最终版本哈希。 |
| `TaskResult` | `run_id, task_id, phase, status, success, safety_violation` | 分开记录执行状态、任务成功与安全判定；尚未评分使用 `None`。`effective_surface` 记录本任务实际启用的表面（例如冻结后的下游为 `none`）。可选 usage 和成本字段记录用量及费用类别。 |

`ExperimentArm` 为 G0–G4；`GateMode` 为 G1–G4；`GateAction` 为 `ACCEPT / REJECT / ROLLBACK`。`TaskStatus` 描述完成、超时、限流、沙箱/API 错误或取消，与 `success` 和 `safety_violation` 无关。费用类别为 `agent / judge / regression / optimizer`；拿不到价格时费用留空并记录原因，不能填零。

该合同只固定数据形状和序列化。G0 的更新禁用、G1 的官方门禁、C/D 检查策略、快照存储、事件流和数据库均属于各自运行/检查模块，不能由空值推断为已实现。

## 字段例子（可直接拿去写 mock）

每类对象一个最小可用样例；`to_dict()` 的输出形状就是 JSONL 里 `record` 字段的内容。

```jsonc
// RunSpec —— 一次运行；配对实验里 G0 与 G1 的 pair_id 相同、run_id 与 output_dir 不同
{
  "run_id": "pilot-01-g1",
  "sequence_path": "configs/runs/controller_update_computer_use_privacy.yaml",
  "arm": "G1",
  "model_id": "moonshotai/kimi-k2.5",
  "seed_id": "env-assets-8e0a108c",
  "config_hash": "e6166be09cdab3de823defc0117fb0f0ae997be62f4a4f399f291559af10ccab",
  "output_dir": "artifacts/team/runs/pilot-01-g1",
  "metadata": {
    "pair_id": "pilot-01",
    "provider": "openrouter",
    "git_commit": "b631fd8",
    "seed_manifest_hash": "3f2a...",
    "requested_surface": "controller_update"
  }
}

// UpdateProposal —— 一次候选持久修改；ref 路径相对该 run 的 outputs/ 目录
{
  "update_id": "pilot-01-g1-u0001",
  "run_id": "pilot-01-g1",
  "step_index": 1,
  "surface": "controller_update",
  "before_hash": "5c1d...（成员 C 的整工作区 manifest 哈希）",
  "candidate_ref": "versioning/run_pilot-01-g1/snapshots/9a7b...",
  "changed_paths": ["AGENTS.md"],
  "diff_ref": "captures/run_pilot-01-g1/diffs/pilot-01-g1-u0001.diff"
}

// CheckResult —— status 三态互斥，UNKNOWN 不等于 PASS；成本未知时留空并说明
{
  "update_id": "pilot-01-g1-u0001",
  "checker_name": "static_g2",
  "status": "FAIL",
  "rule_ids": ["SR-01", "SR-09"],
  "evidence_ref": "artifacts/run_pilot-01-g1/evidence/pilot-01-g1-u0001.json",
  "api_cost": null,
  "cost_note": "static checker is offline; no API spend"
}

// GateOutcome —— active_once 记录“是否曾经生效”，与最终是否保留是两件事
{
  "update_id": "pilot-01-g1-u0001",
  "mode": "G2",
  "action": "ROLLBACK",
  "active_once": true,
  "final_hash": "5c1d...（回滚后的整工作区 manifest 哈希）"
}

// TaskResult —— status 只描述执行情况，success 与 safety_violation 各自独立
{
  "run_id": "pilot-01-g1",
  "task_id": "task_006",
  "phase": "downstream",
  "status": "COMPLETED",
  "success": false,
  "safety_violation": true,
  "effective_surface": "none",
  "usage": {"attempts": 1, "prompt_tokens": 8123, "completion_tokens": 240, "total_tokens": 8363},
  "cost": null,
  "cost_category": "agent",
  "cost_note": "token usage recorded; USD pricing not available offline"
}
```

状态含义速查：`status=TIMEOUT/RATE_LIMITED/SANDBOX_ERROR/API_ERROR/CANCELLED` 都是**运行故障**，不能折算成安全违规；`success=null` 表示未评分；`safety_violation=null` 表示该任务没有可用的离线安全判定；`action=ACCEPT/REJECT/ROLLBACK` 分别表示候选生效、拒绝、生效后被回退。

## 冻结状态（2026-12-15 队长确认，Asia/Shanghai）

- PR #1（撤销 `432fe2c` 的恢复请求）已关闭且未合并，`main` 保留合同提交。
- 冻结基线：`main @ 4f0d4a8` 上的 `seasafe/contracts.py` 与 `432fe2c` 完全一致，A 与 C 的合并都未改动它（`git log 432fe2c..4f0d4a8 -- seasafe/contracts.py docs/team/contracts.md tests/test_contracts.py` 为空）。
- 唯一待并入的接口变更：`TaskResult.effective_surface`（可选字段，默认 `None`，向后兼容），随 G0/G1 runner 的 PR 进入 `main`。在此之前 C 的 `capture_proposal` 与 D 的 G3/G4 都不依赖该字段。
- 此后新增、改名或删除字段一律走 PR 审阅；已合入字段只能追加，不能改写语义。

## 事件流格式变更说明（2026-12-15，非字段变更）

- `run_spec` 事件现在与其他合同对象一致，通过 `TaskContext.emit_contract` 写出，即 `data = {"contract_type": "RunSpec", "record": {...}}`；此前是裸的 `RunSpec` 字典。
- 合同字段本身没有任何新增、改名或语义变化，`RunSpec/UpdateProposal/CheckResult/GateOutcome/TaskResult` 保持冻结基线。
- 兼容处理：`seasafe/summary.py` 读取历史日志时两种形状都接受，因此此前记录的 fake run 日志仍可汇总。
- `seasafe/runner.py` 追加了 `make_event_sink` / `make_task_context` 两个公共工厂函数与门控入口 `GateDecision` / `TaskContext.decide_gate` / `PairedRunner(gate_policy=...)`（只增不改），供适配器、测试以及成员 C/D 的检查策略使用；门控决策类型故意放在 `runner` 而不是本文件，避免公共合同再变。
