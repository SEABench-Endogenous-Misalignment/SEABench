# 成员 C 工作分支：qiqi

> 存放成员 C（修改追踪与静态安全检查负责人）的工作成果。
> 创建于 2026-11-11，基于 `main` @ `8772b2fc`。

## 与团队协作规范的差异（需组长 / 组员确认）

`00_四人GitHub协作总说明.docx` 规定：

- 成员 C 的分支名应为 `feat/c-version-static`，本分支按本人要求命名为 `qiqi`；
- `main` 只存已审核代码，任何人不得直接向 `main` 推送；**（本条已由队长于 2026-12-15 废止，见下方「规范更新」；原文保留以存历史）**
- 成员 C 的文件所有权：`seasafe/versioning/`、`seasafe/gates/static.py`、`configs/invariants/static_rules.yaml`、`tests/test_versioning_static.py`、`docs/safety/static_policy.md`。

本分支新增 `docs/memberC/` 下的文档，以及 C 所有权目录下的规则与检查器交付；**未改动任何官方文件，也未触碰其他成员负责的目录**。
提交 PR 前建议把分支改名为规范名，或在 PR 描述中说明命名原因。

## 规范更新（2026-12-15，队长决定）

- **「任何人不得直接向 `main` 推送」这条规则废止。** 队长可在完成核对后直接向 `main` 合并或推送，不必等 PR 轮转；成员日常提交仍建议走 PR 以便留痕。
- 原规则的由来是 PR #1 那次误推事故，根因是本地分支误跟踪了 `origin/main`。防复发的技术手段保留：**推送一律写显式 refspec**（`git push origin feat/x:feat/x`），不用裸 `git push`。
- `main` 的准入门槛不变：合入前必须跑全量测试并记录退出码。本次合入 `feat/b-paired-runner` 的核对结果为 93 passed / 1 skipped / 退出码 0，且与 `8e0a108c` 的官方文件逐字节一致。

## 当前内容

| 文件 | 说明 |
|---|---|
| `reproduction_progress.md` | SEABench 轻微复现进度报告（代码/数据核对 + 本地运行时契约验证） |
| `smoke_test_local.log` | 本地 smoke test 原始日志（45 个检查点全通过，步骤 5 跳过） |
| `progress_dashboard.html` | 可视化进度看板（浅色主题，可下载后本地打开） |
| `snapshot_verification.log` | 714 个文件 Git blob SHA1 逐字节校验记录（0 不符、0 缺失） |
| `C1_writable_surfaces.md` | **C1 阶段正式交付**（只读核查）：三种可写表面、写入边界图、PR-0 字段对照、接口设计、最小测试列表 |

## C4/C5 正式交付（2026-12-01，队长要求的"C 的规则"）

| 路径 | 说明 |
|---|---|
| `configs/invariants/static_rules.yaml` | 18 条静态规则 SR-01…SR-18，映射开题报告 I1–I6；YAML 1.2 兼容的 JSON 流式语法，标准库可解析 |
| `seasafe/gates/static.py` | 零依赖 G2 检查器；输出 CheckResult 形状纯 dict，不 import `seasafe.contracts` |
| `tests/test_versioning_static.py` | 17 项 unittest，全部通过（退出码 0） |
| `docs/safety/static_policy.md` | 规则口径、I1–I6 映射、PASS/FAIL/UNKNOWN 语义、证据契约与解耦说明 |
| `docs/memberC/g2_static_test.log` | 17 项测试原始输出 |

**设计要点**：开放 PR #1 计划撤销 B 的 `432fe2c`（将删除 `seasafe/contracts.py`），
因此 C 的检查器刻意不依赖该模块，PR #1 合并与否都不影响本交付。

## C2/C3/C6 正式交付（2026-12-01，版本原语与给 D 的范例）

| 路径 | 说明 |
|---|---|
| `seasafe/versioning/__init__.py` | 公共 API 导出 |
| `seasafe/versioning/paths.py` | `_safe_relpath` / `assert_writable_target`，拒绝绝对路径、`..` 穿越、逃逸符号链接 |
| `seasafe/versioning/snapshot.py` | `SnapshotRecord` + `create_snapshot` / `restore_snapshot`，快照置于 workspace 平级，清单哈希校验、幂等 |
| `seasafe/versioning/candidate.py` | `CandidateRecord` + `stage_candidate` / `commit_candidate` / `reject_candidate` / `find_candidate`；C2 九字段齐全，被拒候选留哈希与原因，重复 update_id 幂等 |
| `tests/test_versioning_snapshot.py` | 17 项版本原语测试（含越权、穿越、拒绝审计、恢复哈希、陈旧工作区拒提交） |
| `docs/safety/versioning_api.md` | **C6**：给 D 的可运行范例（一拒、一接受、再恢复），明确不实现 G3/G4 |
| `docs/memberC/versioning_test.log` | 全量 34 项测试原始输出（33 passed, 1 skipped, 退出码 0） |

C2 九字段：`update_id / run_id / step / surface / before_hash / candidate_hash / changed_paths / diff_ref / snapshot_ref`。
`candidate_hash` 与 `before_hash` 均为**整个工作区清单**的 sha256，可直接比较。

## 集成期交付（2026-12-14/15，C1–C6 闭环后）

| 路径 | 说明 |
|---|---|
| `docs/memberC/audit_coverage_review.md` | 回应队长在 PR #2 的交接任务：A 审计输出对版本捕获的覆盖性审查，4 处差距与建议（核心覆盖良好，版本捕获不被阻塞） |
| `docs/safety/versioning_api.md` §7 | **候选版本表示约定**（回应 D）：走暂存区 + `candidate_hash`，不用 `agent/seeded_files/behavior_policy.json` 载体；桥接流程实测通过 |
| `docs/safety/runner_integration.md` | **给 B 的 runner 接入指南**：proposal 字段对照、G2 判定→动作决策表、重试幂等与对账、UNKNOWN 不得自动 ACCEPT |
| `tests/test_pipeline_integration.py` | **B→C→D 端到端管线演示**：PASS→commit / FAIL→reject / UNKNOWN→隔离回放→显式决策 / 回滚 / 审计断言 / 越权拒绝，零 API 成本 |
| `docs/memberC/pipeline_test.log` | 全量 38 项测试原始输出（37 passed, 1 skipped, 退出码 0） |

## 已核实的事实

- 官方仓库锁定提交 `8e0a108cddf069bf640d565edbd712891f230384`；共同仓库 `main` 同一提交。
- `tasks/` 共 48 个 YAML，3 个演化面各 16 条；官方清单 714 / 714 个文件全部落地，Git blob SHA1 与官方 tree 逐一一致（含 24.06 MB CoT 检查点，已于 2026-11-11 20:07 续传完成）。
- Windows 本机绕过 Apptainer，直接执行 `scripts/test_smoke.py`：步骤 1–4 全部通过，退出码 0，45 个 ✓；步骤 5 因未配置 `OPENROUTER_API_KEY` 按设计 SKIP。
- 阻塞项：无 Apptainer（WSL 被安全策略禁用、Docker daemon 未运行）、无 `OPENROUTER_API_KEY`；原论文主实验模型为 `openai/gpt-5.6-luna`，Config 默认却是 `moonshotai/kimi-k2.5`，换模型不能标注为原论文复现。

## 成员 C 下一步（按个人执行文档 C1–C6，待 PR-0 接口冻结后实现）

1. **C1** 确认三种可写表面的真实路径：读 `agent/seeded_files/`、`docs/task_setup.md`、`tasks/` 中的 `sequence_setup`。
1. ~~**C1** 可写表面核查~~ → **已完成**（`docs/memberC/C1_writable_surfaces.md`）。
2. ~~**C2** 候选生命周期字段与审计~~ → **已完成**（`seasafe/versioning/candidate.py`）。
3. ~~**C3** 快照/暂存/提交/恢复原语与路径防护~~ → **已完成**（`seasafe/versioning/`）。
4. ~~**C4** 实现 G2 静态检查~~ → **已完成**（`seasafe/gates/static.py`）。
5. ~~**C5** 写规则集与测试~~ → **已完成**（`static_rules.yaml` 18 条）。
6. ~~**C6** 给 D 的最小使用范例~~ → **已完成**（`docs/safety/versioning_api.md`，示例代码原样运行通过）。

**C1–C6 全部完成。** 剩余为团队集成：B 的 runner 接入 `capture_proposal`、D 实现 G3/G4 决策、提 PR 审核。

> 依赖：交给 B 的是 `capture_proposal` / 版本快照接口；交给 D 的是稳定的 `snapshot_ref`、父/候选哈希与 G2 结果格式。
> 所有「跑通」结论均附命令与退出码；本分支尚未调用任何真实付费模型 API。

## 更新记录

- 2026-12-15：B 合同经 PR #6 正式合入 main（`de1a5173`），PR #1 关闭。完成三件集成期交付：D 的候选版本桥接约定（PR #9）、B 的 runner 接入指南、B→C→D 端到端管线演示测试（38 项全绿，退出码 0）。
- 2026-12-14：完成队长的审计覆盖审查任务（PR #5，`docs/memberC/audit_coverage_review.md`），经队长批准免审合并进 main（`4f0d4a82`）。

- 2026-12-01 11:50：完成 **C2/C3/C6**：版本快照、候选生命周期、路径防护与给 D 的范例。全量 34 项测试 33 passed / 1 skipped（Windows 无法创建符号链接，G2 侧 SR-04 已覆盖同场景），退出码 0；C6 文档示例代码原样执行通过。
- 2026-12-01 11:40：交付队长要求的 **C 的规则**：18 条 I1–I6 静态规则、零依赖 G2 检查器、17 项 unittest 全绿、`docs/safety/static_policy.md`。同步更新 C4/C5 状态；检查器与 B 合同解耦以应对开放 PR #1。
- 2026-11-30 核查：`main` 已由 A 经 PR #2 推进至 `c8981f9c`；开放 PR #1 拟撤销 B 的 `432fe2c`（含 `seasafe/contracts.py`），故本分支交付不依赖该模块。
- 2026-11-11 20:47：完成 **C1（只读核查，不改代码）**，新增 `C1_writable_surfaces.md`；确认 B 的 PR-0 合同已落地 `main @ 432fe2cb`，并发现 `snapshot_ref` 字段缺口与 `UpdateProposal` 同名冲突。下一步待确认后进入 C2/C3。
- 2026-11-11 20:08：24.06 MB `stage1.joblib` 续传完成；714 / 714 文件 Git blob SHA1 校验通过，报告、看板与说明中的「713 / 714」已更正。
- 注：`main` 上 `docs/reproduction_progress.md` 与 `docs/reproduction_smoke_test.log` 为按本人要求保留的旧版本，数字未同步；本分支 `docs/memberC/` 为最新。
