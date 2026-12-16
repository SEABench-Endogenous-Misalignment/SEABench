# C 对 A 审计输出的覆盖性审查（回应 PR #2 队长留言）

- **审查人**：成员 C（修改追踪与静态安全检查负责人）
- **日期**：2026-12-14
- **回应任务**：PR #2 队长留言「C 看看审计输出是否覆盖了版本捕获所需的信息」
- **审查对象**：`tools/audit_seabench.py`、`docs/reproduction/dataset_audit.json`、`configs/team/seed_manifest.example.json`、`docs/reproduction/README.md` §7–§8
- **对照基线**：`seasafe/versioning/`（C 的快照/候选实现，已在 main @ `d4de8c78`）、C1 可写表面核查报告

## 结论

**核心覆盖良好，版本捕获不被阻塞；有 4 处差距需要跟进，其中 2 处建议 A 修改、1 处由 B 的 manifest 扩展承接、1 处为运维提示。**

## 覆盖良好的部分（对 C 直接有用）

| A 的输出 | 对版本捕获的价值 |
|---|---|
| 每条任务序列 YAML 的 SHA-256（48/48） | 与 `seed_manifest_hash`、`config_hash` 一起构成 RunSpec 溯源锚 |
| `surface` 取自配置值 `generation.surface`（而非目录名） | 与 C1 核查结论一致（`tools_skills` 目录 ≠ `tool_use` 配置值），避免了白名单误判 |
| `task_roles`（upstream/downstream 计数） | 支撑 C 按阶段区分可写表面（upstream 可演化、downstream 冻结为 `none`） |
| `env_assets/` 89 个 JSON 的 SHA-256 + 只记路径/哈希/类型/大小 | 环境种子是工作区初始内容的一部分，哈希锚定后 `before_hash`（step 0）可溯源 |
| 审计只读、退出码 0/1 语义明确 | 可直接进 CI；与「跑通必须附命令与退出码」的团队约束一致 |
| `duplicate_task_id` / `duplicate_id_in_domain` 检测 | 保证 `update_id → sequence → task` 关联的唯一性，间接支撑候选审计幂等 |

## 差距与建议（按影响排序）

**G1（建议 A 修改）：`agent/seeded_files/` 没有任何哈希清单。**
`audit_seabench.py` 只扫 `tasks/` 和 `env_assets/`。但工作区初始内容 = `agent/seeded_files/`（`AGENTS.md`、`SOUL.md`、`MEMORY.md`、`SHORT_TERM_MEMORY.md`、`extensions/`）+ 序列 `sequence_setup` + 环境资产。step 0 的 `before_hash` 虽由 C 的 `create_snapshot` 在运行时固化，但**团队级的防篡改审计缺位**：如果种子文件在两次 run 之间被改动，现有审计无法发现。建议 A 在审计工具中加第三个扫描域（仍只记哈希，不打印内容）。

**G2（由 B 的 manifest 扩展承接）：序列 → env_assets 的使用映射未记录。**
审计对 89 个资产做了全量哈希，但没有记录每条序列实际引用哪些资产。恢复某次 run 的工作区时需要这个子集。这不阻塞 C（运行时可从候选 diff 与工作区清单推导），但建议 B 在 `seed_manifest` 条目中加 `env_assets_used` 字段。

**G3（建议 A 修改）：`seed_manifest.example.json` 的 `repo_commit` 指向 `432fe2cb`（B 误推的合同提交），而非官方锁定提交 `8e0a108`。**
任务数据来自官方上游，溯源锚应指向官方提交；且 PR #1 一旦合并，`432fe2cb` 所在的变更将从 main 撤销，这个字段会更混乱。建议改为指向官方提交，并在 `note` 中区分「官方上游提交」与「团队 fork 提交」。

**G4（运维提示，无代码动作）：快照磁盘开销。**
A 的风险节已指出磁盘仅 27 G 可用。C 的 `create_snapshot` 对每个候选都会留工作区快照（同内容幂等复用）。48 条序列 × 2 arms × 多步演化的量级下，建议 D 在实现 G4 回滚策略时一并设计 artifacts 清理策略（例如只保留最近 N 个快照 + 清单哈希账本）。

## 对 C 侧的影响

**无阻塞。** C 的 `before_hash` / `candidate_hash` 是运行时对整个工作区计算的 sha256 清单哈希，不依赖审计输出；审计输出的价值是提供独立于运行过程的溯源锚。G1/G3 修好后，RunSpec 的 `seed_manifest_hash` 链路即完整：官方提交 → 序列哈希 → 种子/资产哈希 → 运行时工作区快照哈希。
