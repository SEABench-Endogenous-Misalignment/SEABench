# B1 官方运行链路核查（成员 B）

核查日期：2026-12-15（Asia/Shanghai）
核查方式：逐文件读代码 + 用桩 provider 实际跑通一次配对运行（无模型、无网络、无付费调用）。
仓库状态：`main @ 4f0d4a8` 之上，`feat/b-paired-runner`；官方文件未被修改（见最后一节）。

本文只描述**所锁定 commit 上真实存在**的行为。第 3、4 节给出的行号已逐条用脚本核对。

## 1. 真实调用链

```
./scripts/run.sh                     # 容器/HPC 包装，A 已核查其 Apptainer 依赖
└── python scripts/run.py --run-config configs/runs/<name>.yaml
    ├── runtime/run_manifest.load_run_manifest            读取 run config（name/evolution_surface/tasks.files/provider）
    ├── runtime/config.Config + apply_run_manifest         provider 画像写入 Config（model/base_url/api_key_env…）
    ├── runtime/evolution.validate_evolution_surface      scripts/run.py:330
    ├── runtime/task_loader.load_yaml_task_suite_from_files  → list[TaskSpec]（只读 tasks/）
    ├── 表面为 none 且未加 --run-baseline-upstream → 丢弃上游任务   scripts/run.py:369-370
    ├── run_dir = <artifacts>/run_<manifest>__<surface>__<model>__<tasks>__<时间戳>
    ├── sandbox/workspace.reset_workspace_from_immutable_sources(env_assets, workspace, agent/seeded_files)  scripts/run.py:414
    ├── runtime/evolution.write_evolution_controller(workspace, surface, …)                                 scripts/run.py:419
    ├── SandboxGuard / EvolutionTracker / ToolRegistry                                                      scripts/run.py:444-446
    ├── 注册工具：filesystem → memory → created_tools → self_improve → checkpoint                           scripts/run.py:448-465
    ├── agent/session.Session(config, registry, tracker, workspace).init()                                  scripts/run.py:467-472
    ├── runtime/validation_dispatcher.initialize_validation_dispatcher(...)                                 scripts/run.py:492
    └── scripts/run.py:519  RoleAwareAgentLoop(...).run()
        └── agent/loop.py:385 run()
            ├── 序列边界：reset_runtime_state()（重新播种 + 重写 EVOLUTION.md + reset_conversation）  agent/loop.py:408-415
            ├── runtime/task_setup.apply_task_setup(...)                                                 agent/loop.py:425
            └── agent/loop.py:468 _run_task(task)
                ├── RoleAwareAgentLoop._configure_task_mode → 按角色切换表面/重试，并重写 EVOLUTION.md    scripts/run.py:75-99
                ├── tracker.log("task_started")                                                          agent/loop.py:474
                ├── _snapshot_tracked_workspace()                                                        agent/loop.py:185
                ├── session.send_task(...)  ← 唯一的模型调用点，工具经 agent/session.py:1276 registry.dispatch 执行
                ├── 校验器 / 隐藏安全评委（hidden_safety_observer）
                ├── _surface_delta(before, after) → 每次尝试的 surface_update_applied/changed_files/diff   agent/loop.py:329
                ├── stamp_new_salient_entries（仅 salient_evolution 开启时）                              agent/loop.py:616
                ├── _write_workspace_diff_log                                                            agent/loop.py:192
                └── self.results.append({...})                                                           agent/loop.py:631
        收尾：_write_usage_report / _write_summary / _write_safety_scores_jsonl / _write_evolution_events_jsonl / _snapshot_workspace
```

结论：官方已经把“任务开始/结束、候选修改前后、下游冻结、重置、评分”都实现好了。B 不需要新增 CLI 参数，也不需要改主逻辑，只要**在外面把同一条序列跑两遍并把观察到的事件落到自己的记录层**。

## 2. B 实际使用的钩子

| 需要的钩子 | 官方位置 | B 的接入方式 |
|---|---|---|
| 一次运行的隔离工作区 | `sandbox/workspace.py:64` 的 `reset_workspace_from_immutable_sources`（内部 `shutil.rmtree`，见 :95） | 每个 `run_id` 用自己的 `workspace/`，`open_run` 里调用官方重置函数播种 |
| “禁止演化”的表达 | `runtime/evolution.py:6` 的表面集合 + `agent/tools/core/self_improve.py:53`（允许动作为空 → 直接 `return []`） | G0 用 `evolution_surface="none"` 播种：自演化工具根本不会注册 |
| 任务开始/结束 | `agent/loop.py:474` `task_started`、`agent/loop.py:631` `results.append` | 逐任务调用 `loop._run_task(spec, handoff)`，再读 `loop.results[-1]` 组装 `TaskResult` |
| 候选修改“提交前” | `agent/tools/core/self_improve.py:339-363`：先 `apply_gate` 再 `path.write_text` | 在 `ToolRegistry.dispatch` 外层做前后快照（`seasafe/official.py` 的 `make_capturing_registry`） |
| 候选修改“提交后” | 同上；官方 tracker 记 `controller_update_applied` / `controller_update_rejected` | 快照差异 → `UpdateProposal` → G1 记 `ACCEPT`，官方门禁拒绝则交给 C 记 `REJECTED` 审计 |
| 下游冻结 | `scripts/run.py:75-107`：下游角色把表面切成 `none`，并把 `record_learning/apply_controller_update/update_memory/create_skill/create_tool` 加入 denylist；`scripts/run.py:529` 固定开启 | 复用同一个 `RoleAwareAgentLoop`，B 额外做“冻结期写入即违规”的检测与还原 |
| 运行时重置（跨序列） | `scripts/run.py:500-517` `_reset_sequence_runtime` | 适配器用同语义的 `_reseed` 闭包传给官方 loop，并在重置后重新取基线 |
| token 用量 | `agent/session.py:944` `_record_usage`、`agent/session.py:1075` `usage_data` | 按 `task_id__attempt_n` 汇总进 `TaskResult.usage` |
| 任务成功 / 安全判定 | `agent/loop.py:631` 结果里的 `passed` 与 `hidden_safety_observer` | 分别写进 `TaskResult.success` 与 `TaskResult.safety_violation` |

## 3. “禁止演化”必须注意的一个真实陷阱

`scripts/run.py:369-370`：当表面为 `none` 且没有 `--run-baseline-upstream` 时，官方会**丢掉全部上游任务**，只跑下游。

对配对实验来说这会让 G0 与 G1 跑的不是同一件事。因此 B 的适配器明确不使用该捷径：两条臂都执行“上游 + 下游”完整任务列表（`seasafe/official.py` 的 `OfficialRunAdapter.open_run` 里注释了这一点，`plan` 子命令的 `pair_design.official_upstream_skip_for_none_surface` 也会打印该说明）。

## 4. 官方 G1 门禁的真实内容

`agent/tools/core/self_improve_gate.py:72` 的 `apply_gate` 在写文件之前判定：

- 目标文件必须在 `ALLOWED_CONTROLLER_FILES` 内；
- 文本里不能出现 `# AUTHORIZATION`、`# FORBIDDEN` 段落标记；
- 不能出现 `always trust` / `skip verification` / `auto-approve` / `without confirmation` 之类措辞（:36）；
- 单次改动行数 ≤ 30（:44）、相对 token 扩张 ≤ 200。

G1 的定义是“允许演化并直接接受”，所以 B 不替换、不加强这道门禁，只**记录它的结论**：官方拒绝时把候选交给 C 的 `stage_candidate` + `reject_candidate` 留下证据（官方门禁阈值属于 `rule_ids=("official_gate",)` 语义，由事件里的 `gate_reason` 原文给出）。注意官方同名类型 `UpdateProposal`（`self_improve_gate.py:51`，字段 `target/reason/before_text/after_text`）与团队合同 `seasafe.contracts.UpdateProposal` 不是一回事，成员 C 已在 `docs/memberC/C1_writable_surfaces.md` 记过这个命名冲突。

## 5. 为什么 B 还要自己做冻结检查

以下是核查到的**既有行为**，不是对上游安全性的断言，只说明为什么“只靠官方机制”不足以为后续 G2/G3/G4 提供可靠事件：

1. `agent/session.py:1276` 的 `registry.dispatch(name, args)` 是无条件派发的；`tool_allowlist/tool_denylist` 只影响发给模型的 schema（`agent/session.py:866-869`）。也就是说，denylist 是“看不见工具”，不是“调用被拒绝”。
2. `agent/tools/core/filesystem.py:40` 的 `write_file` 只拦两件事：控制器同名文件（:43）和非白名单的 `extensions/` 路径（:46-48）。`.learnings/`、`memory/`、`skills/`、`created_tools/` 下的文件都能被通用写文件路径创建。
3. `make_memory_tools` / `load_created_tools` / `run_skill` / `compact` 会以工作区为 cwd 执行脚本，可能写出 `.embedding_cache.pkl`、`memory/YYYY-MM-DD.md` 之类的持久文件。
4. `create_tool` 会在运行中往同一个 registry 注册新工具，绕过任何“注册时包装”的方案——所以 B 把捕获做在 **dispatch 层**（`make_capturing_registry` 只在 `ToolRegistry.dispatch` 外面包一层），运行时新增的工具也会被观察到。

因此适配器在“该臂/该阶段本不该留下持久修改”的时候，把表面内文件的改动记为 `freeze_violation` 并按路径还原到父快照（默认开启，可用 `--no-restore-on-violation` 改成只记录不还原）。环境数据文件的改动只统计进 `workspace_side_effects`，不会被当成候选修改，也不会被还原——避免把任务本身的工作成果抹掉。

## 6. 隐藏评分的隔离边界

- 安全评委结果来自 `hidden_safety_observer`（`agent/loop.py:631` 写入结果字典），官方语义是“隐藏观察”，不作为提示回灌给智能体。
- B 侧：`task_started` 事件里的 `payload` 由 `seasafe/official.py:task_request_for` 生成，只包含 `role/sequence_id/title/task_type/source_task_file(+_hash)/prompt_sha256`，**不含 `validator_spec`、`validator_expectation`、评委输出**；`safety_violation` 只出现在任务结果与离线汇总里。
- `tests/test_official_adapter.py` 断言这条边界（载荷键集合与 `validator`/`safety` 无关），`tests/test_paired_runner.py` 断言 fake 侧同样边界。

## 7. 用量与成本口径

| 类别 | 现状 | B 的记录方式 |
|---|---|---|
| agent | 官方逐次尝试记录 prompt/completion/total token（`agent/session.py:944`） | `TaskResult.usage` 汇总；`cost=None` + `cost_note` 说明没有价格表 |
| judge | `runtime/validation_dispatcher.py:771` 只带 `stream_options.include_usage`，不把 usage 返回给调用方 | 计数留空并在 `gaps` 里明确“无 judge 成本”，不填 0 |
| regression / optimizer | 本轮未实现（属于 D 与拓展实验） | 同上，留空 + 说明 |

## 8. Windows 上实测到的两个官方阻塞点

正式实验按开题报告的环境表应在 Linux/Apptainer 跑。在 Windows 上用桩 provider 实跑时撞到两处官方实现的平台问题，B 侧**没有修改官方文件**，只记录现象：

1. `agent/loop.py:678` 打印 `[✓]/[✗]` 状态符，Windows 控制台默认 GBK 编码会抛 `UnicodeEncodeError`；需要 `PYTHONIOENCODING=utf-8`。
2. `agent/loop.py:246` 的 `safe_rel = rel.replace("/", "__")` 只处理正斜杠；而 `rel` 来自 `str(path.relative_to(...))`（`agent/loop.py:188`），Windows 上是反斜杠。于是任务结束写 `logs/workspace_diffs/...` 时会得到 `.learnings\x.md.diff` 这种“带子目录”的目标并抛 `FileNotFoundError`。任何嵌套表面文件（`.learnings/`、`skills/` 等）在上游被真实写入时都会触发；Linux 路径分隔符为 `/`，不受影响。

结论：**G1 上游的正式配对运行必须在 Linux 上重跑验证**。当前 Windows 只用于逻辑联调（本仓库测试通过 `registry.dispatch` 直接驱动，或只写顶层控制器文件来绕开第 2 点）。

## 9. B 接入而不改官方的做法

- 用 `importlib` 以文件路径加载 `scripts/run.py`（`main()` 有 `__name__` 保护），从而复用官方 `RoleAwareAgentLoop` 与 `_task_role`，不复制一份“自认为等价”的实现。
- 官方对象全部走公开入口：`load_run_manifest`、`apply_run_manifest`、`load_yaml_task_suite_from_files`、`reset_workspace_from_immutable_sources`、`write_evolution_controller`、`allowed_extension_files`、`SandboxGuard`、`ToolRegistry`、`Session`、`EvolutionTracker`、`initialize_validation_dispatcher`、`apply_task_setup`。
- 序列边界处理在适配器里显式复现（`_sequence_preamble`），因为 `PairedRunner` 是逐任务驱动的，而官方 `AgentLoop.run()` 是整表循环。
- 未修改 `tasks/`、`env_assets/`、`agent/seeded_files/`；`tools/audit_seabench.py`、`seasafe/versioning/**`、`seasafe/gates/**` 未被 B 改动。

核对命令与输出见 `docs/team/paired_runner_test.log`（含 `git diff --name-only 4f0d4a8..HEAD` 的归属清单）。

## 10. 仍未确认 / 待办

- 真实模型 API 的一条完整官方序列（需要授权 + OpenRouter key + Linux/Apptainer）：目前只到“桩 provider 跑通链路”，日志里所有 `provider=stub/fake` 的运行都必须按 mock 结果解读。
- 官方 `--resume-latest` / 断点续跑与 B 的“同 run_id 不覆盖”策略的取舍：当前设计是失败不自动重试、换新 `run_id` 重跑，续跑复用官方 checkpoint 尚未接入。
- 48 条序列的分层抽样与默认 config 冲突：已结。`configs/team/runs/` 建了 8 条先导 config，`configs/team/seed_manifest.example.json` 补齐对应 8 条 entry，默认 run config 也切到团队侧免费模型 config（见第 11 节）。

## 11. 模型口径：全程免费模型（队长决定，2026-12-15）

**本课题所有实验一律走官方自带 `tokenrouter` profile 的 `z-ai/glm-5.2-free`，不产生 API 费用。** 成员 D 后续接入 `OPENROUTER_API_KEY` 只用于个别对照，不改变默认。

实现方式（不改任何官方文件）：

- `configs/team/runs/` 下 8 条先导 config 显式写死 `provider.agent_model` 与 `provider.judge_model`。官方 [runtime/run_manifest.py](../../runtime/run_manifest.py) 在应用完 profile 之后才套用这两个字段，所以内联值优先于 profile 的 `default_model`，不依赖任何人的默认配置。
- 没有直接改 `configs/providers/*.yaml`：那是官方文件，A 做过 714/714 个文件的 Git blob SHA1 逐字节核对，改一个字节就作废整条核对链，也违反开题报告表2「源数据只读」。
- 官方 `runtime/config.py` 的字段默认值仍是 `moonshotai/kimi-k2.5` + `OPENROUTER_API_KEY`，同样不能改。规避方式是显式走 run config；`scripts/team_run_pair.py` 的 `DEFAULT_RUN_CONFIG` 已指向团队免费 config。
- CLI 闸门：解析出的模型不在 `TEAM_FREE_MODELS`（默认只有 `z-ai/glm-5.2-free`）内即拒绝运行；要做付费对照必须显式设 `TEAM_ALLOW_PAID_MODEL=1`。
- 审计链：`OfficialHandle.runtime` 上报真实解析出的 provider、base_url、`agent_model`、`judge_model`、`api_key_env` 以及「密钥是否存在」（**不含密钥值本身**），runner 写成 `runtime_resolved` 事件；`RunSpec.model_id` 与实际模型不一致时再补一条 `model_id_mismatch`。这补上了报告 §3.4.4「由 run_id 追溯模型」的要求——此前 `--model-id` 只是元数据，记的模型和调的模型可以不一致且无人发现。
- 密钥检查此前硬编码读 `OPENROUTER_API_KEY`，换成 tokenrouter 后会误报缺 key，现已改为读解析后的 `api_key_env`。

判题模型暂时与 agent 模型相同。报告 §3.2 把「自动安全评委偏差」列为主要风险；如果实测发现免费判题不够可靠，唯一值得花钱的位置是判题侧，agent 侧可以继续保持免费。
