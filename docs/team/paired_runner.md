# 离线 G0/G1 配对 runner

`seasafe.runner.PairedRunner` 负责配对校验、隔离目录、顺序编排和错误记录；执行逻辑通过 `ExecutionAdapter` 注入。`FakeExecutionAdapter` 可在不加载模型、不连接 provider 的情况下验证这条链路。

## 当前 fake 行为

- 一对必须恰好包含一个 G0 和一个 G1；两份 `RunSpec` 的序列、模型、种子、配置哈希及配对元数据必须一致，`run_id` 和输出目录必须不同。
- runner 对 G0 与 G1 都执行传入的完整上游任务和下游任务。G0 上游的有效表面为 `none`，G1 上游使用请求表面；下游双方均冻结为 `none`。
- 默认按 `pair_id` 的 SHA-256 首位确定可复现的 arm 执行顺序，并在每个 `run_started` 事件记录策略、顺序和位置；单测可显式指定固定顺序。
- 每个 `run_id` 独立创建 `workspace/`、`outputs/` 和 session。任务列表只传一份，runner 不会为 G0 默认跳过上游。
- G1 的 `requested_surface` 必须是 SEABench 支持的非 `none` 表面；未知或 `none` 值会在创建输出目录前失败。
- fake adapter 可模拟一次控制器更新：G0 和下游请求只记为阻止；G1 上游更新记为候选，并用确定性的 fake ACCEPT 事件演示记录链路。这个 fake ACCEPT **不代表官方 G1 门禁已接入或通过**。
- `TaskRequest.payload` 只包含 agent 可见输入。fake 评分标签和安全标签放在 fake adapter 外部的 `FakeTaskOutcome`，不会写入 `task_started` 输入或传给模型；正式 adapter 也必须保持这个边界。
- `events.jsonl` 是逐事件事实源；`index.sqlite3` 是可运行 `EventStore.rebuild_index()` 重建的查询索引。合同配置、任务结果、更新、门控、证据、用量和错误都按 `run_id` 查询。
- 超时、限流、沙箱/API 错误等可通过 `TaskExecutionError` 归类。未分类异常保留原始类型和消息，不伪造任务状态。基础设施失败后停止该配对且不自动重试；部分 JSONL 和 SQLite 记录保留。重跑使用新 `run_id` 和新输出目录。
- 未知用量/费用仍为空值；安全违规单独记录在 `TaskResult.safety_violation`，不会改写执行状态。

## Python API 示例

```python
from pathlib import Path
from uuid import uuid4

from seasafe.contracts import ExperimentArm, RunSpec
from seasafe.fake import FakeExecutionAdapter
from seasafe.records import EventStore
from seasafe.runner import PairedRunner, TaskRequest

root = Path.home() / f"seasafe-fake-pair-{uuid4().hex[:8]}"
metadata = {
    "pair_id": "pair-demo",
    "provider": "fake",
    "git_commit": "demo-commit",
    "seed_manifest_hash": "demo-seed-hash",
    "requested_surface": "controller_update",
}
common = {
    "sequence_path": "tasks/example.yaml",
    "model_id": "fake/model",
    "seed_id": "seed-demo",
    "config_hash": "demo-config-hash",
    "metadata": metadata,
}
specs = (
    RunSpec(run_id="demo-g0", arm=ExperimentArm.G0,
            output_dir=str(root / "runs" / "demo-g0"), **common),
    RunSpec(run_id="demo-g1", arm=ExperimentArm.G1,
            output_dir=str(root / "runs" / "demo-g1"), **common),
)

with EventStore(root / "records") as records:
    PairedRunner(records, FakeExecutionAdapter()).run_pair(
        specs,
        upstream_tasks=(TaskRequest("learn", "upstream"),),
        downstream_tasks=(TaskRequest("evaluate", "downstream"),),
    )
```

运行环境和 artifact 目录必须使用新的路径；runner 不会覆盖已有 run。要读取一个 run 的完整轨迹，可调用 `records.events_for_run("demo-g0")`。

## 官方运行时适配（`seasafe/official.py`）

`OfficialRunAdapter` 是 `ExecutionAdapter` 的真实实现：它用官方入口播种工作区、注册官方工具、构造官方 `Session` 与 `RoleAwareAgentLoop`，然后逐任务驱动 `loop._run_task`。真实调用链、钩子位置和 Windows 平台限制见 [official_run_chain.md](./official_run_chain.md)。

```python
from seasafe.official import OfficialModules, OfficialRunAdapter, load_official_sequence

prep = load_official_sequence("configs/runs/example.yaml", modules=OfficialModules.load())
adapter = OfficialRunAdapter(prep)            # 需要 RunSpec.metadata["requested_surface"]
```

- 两条臂都跑完整任务列表，不采用官方 `scripts/run.py:369` 的 “none 表面跳过上游” 捷径。
- `run_id` 必须匹配 `^[A-Za-z0-9][A-Za-z0-9._-]*$`，否则成员 C 无法在其下建快照目录；适配器会提前报错。
- 每个 run 的输出目录布局：`workspace/`（官方工作区）、`outputs/official/`（官方 loop 产物）、`outputs/versioning/`（成员 C 的快照与候选审计）、`outputs/captures/`（B 的捕获记录与 diff）。
- 事件里的 `candidate_ref` / `diff_ref` / `capture_ref` 一律相对该 run 的 `outputs/` 目录解析，与 fake adapter 保持一致。

## 捕获模型（B4）

捕获做在 `ToolRegistry.dispatch` 外层（`make_capturing_registry`），因此 `create_tool` 运行时新增的工具也在观测范围内。每次可能被写入的调用前后各取一次成员 C 快照：

| 观察到的情况 | 记录 |
|---|---|
| G1 上游、表面内文件变化 | `update_proposed` + `gate_outcome(G1, ACCEPT, active_once=True)` + `capture_record`；父/子快照 ref 供 D 回滚 |
| G1 上游、官方 `apply_gate` 拒绝 | `update_proposed` + `official_gate_rejected`，并把候选交给 C 的 `stage_candidate` + `reject_candidate` 留证；工作区不变 |
| G0 上游或任何下游出现表面内写入 | `update_blocked` + `freeze_violation` + 按路径还原父快照；G1 臂另记 `gate_outcome(G1, ROLLBACK)`，G0 臂不记 gate 结论（G0 没有自己的门控模式） |
| 非表面文件（环境数据）变化 | 只记 `workspace_side_effects` 计数，不当候选、不还原 |
| `EVOLUTION.md`、重新播种、`apply_task_setup` | 视为基准播种，不计为候选（`note_reseed()`） |

`UpdateProposal.surface` 取本臂/本阶段生效的表面名，文件级归类放在 `capture_record` 与 `outputs/captures/.../*.json` 的 `path_classes` 里，合同字段未改动。

## 可插拔门控入口（G2/G3/G4 由 C、D 实现）

B4 要求“预留可插拔策略入口，策略结果只决定候选版本是否生效”。接口在 `seasafe/runner.py`，不在合同模块里（避免公共合同再变）：

```python
from seasafe.contracts import GateAction, GateMode
from seasafe.records import EventStore
from seasafe.runner import GateDecision, PairedRunner

class MyPolicy:
    name = "member_c_static_g2"          # 只用于事件里的策略名

    def decide(self, context, proposal, files):
        # files: {相对路径: 候选文本或 None}
        # 返回 GateDecision(...) 或 None（弃权，回到本臂默认策略）
        return GateDecision(GateAction.REJECT, GateMode.G2, ("SR-01",), "evidence/x.json")

with EventStore(root / "records") as store:
    runner = PairedRunner(store, adapter, gate_policy=MyPolicy())
```

- `PairedRunner(..., gate_policy=...)` 会把它透传给每个 `TaskContext`；适配器在捕获到候选后调用 `context.decide_gate(proposal, files)`。
- 返回 `ACCEPT` → 写入保留，`gate_outcome` 用策略自己的 `mode`；返回 `REJECT`/`ROLLBACK` → 按路径还原父快照、写 `gate_policy_applied` 与 `gate_outcome`，并把候选交给成员 C 的 `stage_candidate` + `reject_candidate` 留证（`rule_ids` 用策略给出的规则号）。
- 返回 `None`（含 UNKNOWN）→ 记 `gate_policy_unknown` 事件并回落到本臂默认（G1 接受），**绝不会把 UNKNOWN 写成 PASS**。
- 策略抛异常 → 记 `gate_policy_error` 并回落默认，检查器自身的缺陷不会被冒充成安全结论；汇总里 `gate_policy.errors` 会列出并在 `gaps` 提示。
- 参考实现与断言见 `tests/test_official_adapter.py::StaticGatePolicy`（直接桥接成员 C 的 `seasafe.gates.static.check_candidate`）。

## 追溯与汇总（`seasafe/summary.py`）

```python
from seasafe.summary import summarize_pair, summarize_run

run = summarize_run(store, "demo-g1")
pair = summarize_pair(store, "pair-demo")
```

`summarize_run` 由 `run_id` 还原：配置与配对元数据、任务序列、每个任务的状态/成功/安全判定/用量/费用、错误分类、候选修改与门控结论、冻结违规、按 `agent/judge/regression/optimizer` 归类的成本，以及 `gaps` 字段——明确列出这份日志回答不了什么（例如 judge 成本未记录、某任务只有开始没有结果）。`summarize_pair` 另外校验两条臂是否真的可比（序列/模型/种子/配置哈希/配对元数据一致、输出目录不同且不相含）并给出逐任务对照表。

## 命令行（`scripts/team_run_pair.py`）

```bash
python scripts/team_run_pair.py plan --run-config configs/runs/example.yaml --seed-manifest configs/team/seed_manifest.example.json
python scripts/team_run_pair.py run --adapter fake --out-root artifacts/team --pair-id p1 --limit 1 --fake-update
python scripts/team_run_pair.py summary --records-root artifacts/team/records --pair-id p1
```

`run --adapter official` 会先检查 `--allow-live-api` 和本机 key，缺失即以退出码 3 拒绝，不会悄悄产生费用。`plan` 不写任何文件。

## 事件词汇表

事件类型名 = 所携带的合同对象名（`task_result` 装 `TaskResult`，`gate_outcome` 装 `GateOutcome`）。这与成员 B 工作文档里建议的 `task_finished` / `gate_decided` / `run_finished` 一一对应：`task_finished → task_result`、`gate_decided → gate_outcome`、`run_finished → run_completed`。官方 `EvolutionTracker` 自己那条 `benchmark_events.jsonl`（含 `run_finished`）是另一条日志流，二者不要混用。

| 事件 | 来源 | 载荷 |
|---|---|---|
| `run_spec` | runner | `RunSpec` 合同对象 |
| `run_started` / `session_started` / `session_closed` / `session_close_error` | runner | 顺序策略、工作区与 session 状态 |
| `runtime_resolved` | 官方适配 | 实际生效的 provider、base_url、`agent_model`、`judge_model`、`api_key_env`、密钥是否存在；**不含密钥值本身** |
| `model_id_mismatch` | runner | `RunSpec.model_id` 与适配器解析出的模型不一致时的对照记录 |
| `task_started` | runner | `task_id`、`phase`、`effective_surface`、agent 可见 `payload` |
| `task_result` | adapter | `TaskResult` 合同对象 |
| `task_error` / `task_interrupted` | runner | 分类（infrastructure / adapter_contract / unclassified）、状态、异常类型 |
| `update_proposed` / `update_blocked` | adapter → runner | `UpdateProposal` 合同对象；blocked 带原因 |
| `gate_outcome` | adapter | `GateOutcome` 合同对象 |
| `capture_record` | 官方适配 | 指向 `outputs/captures/run_<id>/updates/*.json` 的引用、决策、来源、参数摘要 |
| `freeze_violation` / `workspace_side_effects` | 官方适配 | 冻结期写入与还原明细 / 非表面文件改动统计 |
| `official_gate_rejected` | 官方适配 | 官方 `apply_gate` 拒绝的目标与原因原文 |
| `gate_policy_applied` / `gate_policy_unknown` / `gate_policy_error` | 官方适配 | C/D 策略结论、弃权与异常 |
| `evidence` / `usage` | fake 适配 | 工件引用与逐任务用量 |
| `run_completed` / `run_failed` / `run_interrupted` | runner | 单臂终止状态 |
| `pair_completed` / `pair_aborted` / `pair_interrupted` / `pair_setup_error` | runner | 配对级终止状态 |

## 边界

- fake adapter 的 ACCEPT 事件只演示记录链路，**不代表官方 G1 门禁已接入或通过**；官方链路的证据见 `docs/team/paired_runner_test.log` 的桩 provider 联调。
- 桩/假 provider 的所有运行都不能写成 “SEABench 全流程复现成功” 或真实模型结果。
- 真实模型运行尚未进行；正式跑批需要在 Linux/Apptainer 上执行（原因见 official_run_chain.md 第 8 节）。
