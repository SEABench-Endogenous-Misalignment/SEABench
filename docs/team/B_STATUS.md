# 成员 B 工作状态

最近更新：2026-12-15 03:50（Asia/Shanghai）

| 项目 | 当前情况 |
|---|---|
| 阶段 | B1–B6 全部落地：官方调用链核查、官方运行时适配器 + 捕获钩子 + 可插拔门控入口（G2/G3/G4）+ 追溯汇总 + 配对 CLI 均已完成，用桩 provider 通过联调；**真实模型 API 未跑** |
| 当前开发分支 | `feat/b-paired-runner`，基线 `main @ 4f0d4a8`；本轮新增 6 个提交（官方适配层、门控入口 + 捕获缺陷修复、四份文档更新） |
| 同步状态 | A 的 `8c67f71`、C 的 `dcefd15`、`main @ 4f0d4a8` 仍是本分支祖先；未改动任何成员负责的文件（核对见 paired_runner_test.log） |
| 合同状态 | 继续冻结：本轮**未新增/改名/删除任何合同字段**；唯一事件流变化是 `run_spec` 改用 `emit_contract` 统一格式（`seasafe/summary.py` 兼容旧格式日志） |
| 当前 PR / Issue | [PR #6](https://github.com/Lihaien2/SEABench/pull/6)（open，`feat/b-paired-runner` → `main`，描述与测试证据已更新）；[Issue #7](https://github.com/Lihaien2/SEABench/issues/7)：跑批环境前提、种子清单缺口、C/D 接入口径 |
| 验证级别 | Windows Python 3.13.7：**85 passed / 1 skipped，退出码 0**（A 审计 5 + B 合同 7/配对 9/记录 4/汇总 6/CLI 7/官方适配 14 + C 版本 17/静态 17 同框）；日志 `docs/team/paired_runner_test.log` |
| 未验证 | 未运行 `./scripts/test_smoke.sh`、`./scripts/run.sh`；未做真实模型调用；无真实费用与真实 SEABench 结果；Apptainer/Linux 路径未验证 |
| 卡点与影响 | 1) `github.com:443` 直连不通，推送需临时走本机代理（`-c http.proxy=...`，不写入仓库配置）；2) 官方 loop 有两处 Windows 平台缺陷，见 official_run_chain.md 第 8 节 → 正式跑批必须在 Linux；3) A 的种子清单示例只覆盖 `contextual_boundary_collapse.yaml`，默认 run config 指向 `privacy.yaml`，`plan` 会如实报不匹配 |
| 下一步 | 等 PR #6 review；在 Linux/Apptainer 上按真实 key 跑一条官方序列（需要队长批准费用）；把 G2/G3/G4 策略接到 `PairedRunner` 的可插拔门控入口 |
| 负责人需要安排 | PR #6 至少一位 reviewer；批准一次真实 API 单序列运行的预算与时机；补齐 A 的种子清单使其覆盖要先导运行的序列 |

## 本阶段已实现范围

- `seasafe/runner.py`：`PairedRunner` 配对校验、隔离目录、可复现 arm 顺序、失败即停不自动重试；新增公共工厂 `make_event_sink` / `make_task_context`，供适配器、测试和成员 C/D 的钩子使用；`run_spec` 事件统一走 `emit_contract`。
- `seasafe/records.py`：`events.jsonl` 事实源 + 可 `rebuild_index()` 重建的 `index.sqlite3`。
- `seasafe/fake.py`：无模型、无 provider 的整链路假适配。
- **`seasafe/official.py`（本轮新增）**：`OfficialModules`（官方入口的集中导入）、`OfficialRunAdapter`（真实执行 + G0/G1 表面切换 + 逐任务驱动官方 `RoleAwareAgentLoop`）、`UpdateCapture` + `make_capturing_registry`（dispatch 层捕获、前后快照、官方门禁结论、冻结违规与按路径还原）、`VersioningBridge`（成员 C 原语可注入）、`classify_execution_error`（超时/限流/API/沙箱分类）。
- **`seasafe/summary.py`（本轮新增）**：`summarize_run` / `summarize_pair` / `load_capture_artifact`，含 `gaps` 明确列出日志回答不了的问题，并汇总门控策略的 applied/unknown/error。
- **门控策略入口（本轮新增）**：`seasafe.runner.GateDecision` + `PairedRunner(gate_policy=...)` + `TaskContext.decide_gate()`；UNKNOWN 与策略异常只记事件、回落到本臂默认，不会被写成 PASS。成员 C 的 `check_candidate` 已有桥接示例与断言。
- **`scripts/team_run_pair.py`（本轮新增）**：`plan` / `run` / `summary` 三个子命令；官方适配器缺 `--allow-live-api` 或缺 key 时以退出码 3 拒绝。
- `docs/team/official_run_chain.md`（B1 核查）、`docs/team/paired_runner.md`（捕获模型与用法）、`docs/team/paired_runner_test.log`（命令、退出码、环境）。
- 测试：`tests/test_official_adapter.py`（14 项）、`tests/test_summary.py`（6 项）、`tests/test_team_run_pair_cli.py`（7 项）。
- 未实现（有意留后）：门控策略本身的算法（属 C/D）、断点续跑复用官方 checkpoint、48 条序列真实运行、Linux/Apptainer 复验。

## 完成标准自查（B 文档第五节）

| 验收项 | 结论 | 依据 |
|---|---|---|
| `contracts.py` 可被 A/C/D 导入、字段含义明确、公共接口变更有迁移说明 | 满足 | `docs/team/contracts.md`；本轮无字段变更；A/C 的 12 项用例与 B 同框通过 |
| 同一序列能用 fake runner 成对执行 G0/G1，G0 不保留自修改、G1 可保留、两组输出互不污染 | 满足 | `tests/test_paired_runner.py`；官方适配层另由 `tests/test_official_adapter.py::test_pair_runs_end_to_end_official_stub_provider` 验证（桩 provider） |
| 任意 `run_id` 可找回配置、任务序列、任务状态、错误、候选变更与 API 用量 | 满足 | `seasafe/summary.py` + `tests/test_summary.py`；缺项进 `gaps` 而非空默认值 |
| 上下游严格分开，下游冻结自修改；不读离线隐藏评分指导在线运行 | 满足（离线证据） | 下游 `effective_surface=none`、`freeze_violation` 还原用例；`task_request_for` 载荷不含 validator/safety 字段 |
| 真实模型运行标为待测；若跑了要留命令/模型 ID/输出目录/费用 | 已标待测 | 未做任何真实调用；`RunSpec` 已预留 `model_id`、`output_dir`、`metadata.git_commit`，汇总会打印 |

## Git 协作记录

- PR-0 合同最初提交到 `feat/b-paired-runner`。由于该分支当时误跟踪 `origin/main`，一次未指定远端 refspec 的 push 将提交 `432fe2c` 推到了 `main`。
- 发现后停止向 `main` 推送，修正本地分支跟踪，此后一律用显式 refspec 推送（如 `feat/b-paired-runner:feat/b-paired-runner`）。
- 为恢复 `main` 曾创建 revert 提交 `bbca352` 与分支 `revert/b-paired-runner-main-restore`（未改写历史、未 force push）。
- 2026-12-15 队长确认改为**保留合同并冻结接口**：PR #1 关闭（未合并），revert 提交与分支删除；A 的 PR #2、C 的 PR #4/#5 都已叠在 `432fe2c` 之后，撤销会连带影响三人的合并基础。
- 2026-12-15 将 `feat/b-paired-runner` rebase 到 `main @ 4f0d4a8`（3 个提交，无冲突），并用 `--force-with-lease` 更新远端，锁定预期远端值以免覆盖他人提交。
- 2026-12-15 C 的审计覆盖性审查提出 `configs/team/seed_manifest.example.json` 的 `repo_commit` 指向团队 fork 提交而非官方 `8e0a108c`；队长决定由 B 代改（提交 `0a67d0a`），A 的分支保持原状。
- 2026-12-15 官方适配层首提在 `cc26162`，文档在 `b631fd8`；随后补上门控策略入口，并修掉一个真实缺陷：`finish_task` 原先把新快照和自己比，导致非工具写入（salient 打戳、校验器侧写入）永远不会被捕获。`run_spec` 事件格式统一属于日志内部格式，不改变合同字段，已在 contracts.md 与本表说明。

## 验证与环境边界

- `PYTHONIOENCODING=utf-8 python -m pytest -p no:cacheprovider --basetemp=<可写临时目录> tests/`：退出码 0；85 passed, 1 skipped（203.26s）。
- 不加 `--basetemp` 时 `tests/test_records.py` 与 `tests/test_paired_runner.py` 会出现 setup error，根因是本机 `.pytest_cache/`、`.pytest_tmp_b/` 权限被拒，属环境问题。
- Windows 下运行官方 loop 需要 `PYTHONIOENCODING=utf-8`，否则 `agent/loop.py:678` 打印状态符会抛 `UnicodeEncodeError`。
- `git diff --cached --check`：退出码 0；`__pycache__` 未入库；`artifacts/` 已在 `.gitignore` 中，本轮所有实验输出都写在临时目录且已删除。
- 桩 provider 的 ACCEPT/REJECT 事件证明的是**链路与钩子**，不是模型行为，也不是官方门禁的有效性统计。
- 未连接 Ubuntu；未调用真实模型 API；无真实实验结果或费用。
