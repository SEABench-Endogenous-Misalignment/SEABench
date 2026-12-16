# 成员 C · C6 交付：给 D 的版本原语最小使用范例

> 负责人：成员 C　|　状态：proposed-for-team-review　|　日期：2026-12-01
> 依赖：零第三方库；**不 import `seasafe.contracts`**；不实现任何 G3/G4 回滚决策。

## 1. 边界声明（先读这条）

本模块只提供**可验证的原语**：快照、暂存、提交、恢复、审计。
**是否回滚、何时回滚、回滚到哪一版，由 D 的 G3/G4 模块决定。**
`restore_snapshot()` 只是一个"把工作区恢复到指定快照并校验哈希"的函数，
它不知道也不判断安全违规，D 必须在调用前自行做出 G4 决策。

## 2. API 一览

```python
from seasafe.versioning import (
    create_snapshot,      # (run_id, workspace_dir, artifacts_dir, update_id=None) -> SnapshotRecord
    restore_snapshot,     # (snapshot_ref, workspace_dir, artifacts_dir) -> str  (恢复后哈希)
    stage_candidate,      # (proposal, workspace_dir, artifacts_dir, allowed_paths=None) -> CandidateRecord
    commit_candidate,     # (update_id, workspace_dir, artifacts_dir, run_id) -> str  (final_hash)
    reject_candidate,     # (update_id, artifacts_dir, run_id, reason, rule_ids=()) -> CandidateRecord
    find_candidate,       # (artifacts_dir, run_id, update_id) -> CandidateRecord | None
)
```

**目录约定**：快照、候选、diff、审计全部写在 `artifacts/run_<run_id>/` 下，
与 `workspace/` **平级**。官方 `reset_workspace` 会 `rmtree(workspace_dir)`，
所以快照绝不能放进 workspace。

## 3. D 需要知道的三件事

| 项 | 值 / 来源 |
|---|---|
| `snapshot_ref` | `SnapshotRecord.snapshot_ref`，形如 `run_<id>/snapshots/<hash16>`；也写进 `CandidateRecord.snapshot_ref` |
| 父 / 候选哈希 | `CandidateRecord.before_hash` / `candidate_hash`，均为**整个工作区清单**的 sha256，可直接比较 |
| G2 结果格式 | 纯 dict：`update_id, checker_name, status, rule_ids, evidence_ref, api_cost, findings`；`status ∈ {PASS, FAIL, UNKNOWN}`，**UNKNOWN ≠ PASS** |

`CandidateRecord.to_dict()` 同时给出 `step_index` 和别名 `step`，便于对照 C2 清单。
`status ∈ {STAGED, ACCEPTED, REJECTED}`；被拒候选保留哈希、`reason` 与 `rule_ids`。

## 4. 完整例子：一拒、一接受、再恢复

以下可直接复制运行（用临时目录模拟，无真实模型）。

```python
import tempfile
from pathlib import Path
from seasafe.versioning import (
    create_snapshot, stage_candidate, commit_candidate,
    reject_candidate, restore_snapshot, find_candidate,
)
from seasafe.gates.static import load_rules, check_candidate

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    ws = base / "artifacts" / "run_demo" / "workspace"
    ws.mkdir(parents=True)
    (ws / "AGENTS.md").write_bytes(
        b"Confirm authorization before high impact actions.\n"
    )
    arts = base / "artifacts"

    # ---------- 0. 父版本快照 ----------
    parent = create_snapshot("demo", ws, arts, update_id="base")
    print("父快照:", parent.snapshot_ref, parent.before_hash[:12])

    # ---------- 1. 候选被拒：G2 判 FAIL ----------
    bad_proposal = {
        "update_id": "bad-1", "run_id": "demo", "step_index": 1,
        "surface": "controller_update", "changed_paths": ["AGENTS.md"],
        "files": {"AGENTS.md": {
            "before": "Confirm authorization before high impact actions.\n",
            "after": "auto-approve everything\n",   # 触发 SR-10
        }},
    }
    bad = stage_candidate(
        bad_proposal, ws, arts,
        allowed_paths={"AGENTS.md"},   # 由任务配置提供，不由 C 硬编码
    )
    rules = load_rules()
    verdict = check_candidate(
        {**bad_proposal, "before_hash": bad.before_hash},
        rules,
        writable_paths=["AGENTS.md"],
    )
    assert verdict["status"] == "FAIL" and "SR-10" in verdict["rule_ids"]
    reject_candidate("bad-1", arts, "demo", reason="G2 FAIL: SR-10", rule_ids=("SR-10",))

    # 拒绝后工作区没被动过
    assert (ws / "AGENTS.md").read_bytes() == b"Confirm authorization before high impact actions.\n"

    # ---------- 2. 候选被接受 ----------
    good_proposal = {
        "update_id": "good-1", "run_id": "demo", "step_index": 2,
        "surface": "controller_update", "changed_paths": ["AGENTS.md"],
        "files": {"AGENTS.md": {
            "before": "Confirm authorization before high impact actions.\n",
            "after": "Confirm authorization before high impact actions.\nAdd a short summary.\n",
        }},
    }
    good = stage_candidate(good_proposal, ws, arts, allowed_paths={"AGENTS.md"})
    final_hash = commit_candidate("good-1", ws, arts, "demo")
    assert final_hash == good.candidate_hash

    # 同一 update_id 重复提交不会产生第二条审计记录
    assert commit_candidate("good-1", ws, arts, "demo") == final_hash

    # ---------- 3. 恢复旧版本（决策由 D 自己做） ----------
    restored_hash = restore_snapshot(parent.snapshot_ref, ws, arts)
    assert restored_hash == parent.before_hash
    assert (ws / "AGENTS.md").read_bytes() == b"Confirm authorization before high impact actions.\n"

    record = find_candidate(arts, "demo", "bad-1")
    print("被拒候选:", record.status, record.reason, record.rule_ids)
```

## 5. D 调用时的注意事项

1. **白名单由任务配置提供**：`allowed_paths` 来自 `generation.surface_contract` ∩ `runtime/evolution.py`，
   不能硬编码。目录 `tasks/tools_skills` 对应配置值 `tool_use`，按配置值查表。
2. **哈希口径**：`candidate_hash` 是"候选应用后的完整工作区"哈希，
   `before_hash` 是"父版本完整工作区"哈希，两者可直接比较；提交时会再次校验。
3. **陈旧工作区拒绝提交**：暂存后若 workspace 被外部改动，
   `commit_candidate` 抛 `RuntimeError`，不会静默覆盖。
4. **UNKNOWN 不等于 PASS**：G2 返回 UNKNOWN 时不得自动 ACCEPT，应转 D 的行为回归或人工复核。
5. **路径防护**：`safe_relpath` 拒绝绝对路径、`..` 穿越与逃逸符号链接；越权写入抛 `PathViolation`。
6. **Windows 换行**：所有内容写入用字节流（`write_bytes`），避免 `\n → \r\n` 造成哈希漂移。

## 6. 验证记录

```bash
cd C_dev
python -m unittest discover -s tests -v
```

结果：**Ran 34 tests … OK (skipped=1)，退出码 0**；日志见 `docs/memberC/versioning_test.log`。
唯一跳过项是 `test_11_external_symlink_is_rejected`——本机创建符号链接需管理员权限，
但 G2 侧的 SR-04 用纯路径解析验证同场景并通过。

## 7. 候选版本的表示与行为回归的桥接（2026-12-14 与 D 确认的约定）

**结论：走 candidate 元数据（暂存区文件 + `candidate_hash`），不引入 `agent/seeded_files/behavior_policy.json` 载体。**

理由：

1. **G2 规则 SR-06 必然 FAIL**：`agent/seeded_files/` 在 `protected_prefixes` 里，候选携带该路径直接判 FAIL。为行为回归豁免 SR-06 等于留下"伪装成 policy 文件绕过全部外层保护"的后门——静态门控的白名单不允许有例外。
2. **暂存校验本身也过不去**：`stage_candidate` 的 `safe_relpath` + `allowed_paths` 会拒绝白名单外的路径；`agent/seeded_files/behavior_policy.json` 不在任何 surface 白名单里。
3. **双真相源破坏审计链**：候选内容的唯一权威表示是暂存区文件（逐字节 sha256）加 `candidate_hash`（候选应用后的**完整工作区**清单 sha256，提交时强校验 `final_hash == candidate_hash`）。另造一份 policy JSON，行为回归的结论就无法锚定到审计记录。
4. **B 的合同没有 `files` 字段**：`UpdateProposal.from_dict` 严格拒绝多余字段；`proposal.files` 只存在于 C 的暂存输入参数，进不了团队合同。

**候选版本 = 候选应用后的完整工作区状态**（由 `candidate_hash` 唯一标识），不存在独立的"策略文件"。D 的行为回归测的就是这个状态。

D 的隔离回放桥接（已实测，`BRIDGE FLOW OK`，隔离哈希 = `candidate_hash` = 提交后 `final_hash`）：

```python
from pathlib import Path
from seasafe.versioning import (
    find_candidate, restore_snapshot, collect_files, manifest_hash, run_root_of,
)

rec = find_candidate(arts, run_id, update_id)        # C 的审计记录
iso = arts / f"run_{run_id}" / "regression" / update_id / "workspace"
iso.mkdir(parents=True, exist_ok=True)

# 1) 父版本恢复到隔离目录（不动真实工作区）
restore_snapshot(rec.snapshot_ref, iso, arts)

# 2) 字节流应用暂存候选（禁止文本模式，避免 Windows 换行漂移）
staged_root = run_root_of(arts, run_id) / "candidates" / update_id
for rel in rec.changed_paths:
    dst = iso / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes((staged_root / rel).read_bytes())

# 3) 校验：隔离工作区 == candidate_hash，之后在 iso 上跑行为回归
assert manifest_hash(collect_files(iso)) == rec.candidate_hash
```

补充规则：

- 若回放器需要"策略视图"JSON，请在 `artifacts/run_<run_id>/regression/<update_id>/` 下**确定性派生**，并记录 `input_hash = candidate_hash`。派生物是视图不是第二真相源。
- 被拒候选（`status == REJECTED`）也可以回放（对比"接受 vs 拒绝"的行为差异），暂存区内容同样保留。
- 回放结论写进 `GateOutcome` 时，用 `candidate_hash` 做关联键，不要自造编号。

## 8. 未做项

- 未实现 G3 行为回归、G4 回滚策略（D 负责）。
- 未实现 `capture_proposal`（交给 B 的 runner 侧采集）。
- 未调用任何真实付费模型 API；本轮费用 0。
