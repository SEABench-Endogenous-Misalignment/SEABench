# 数据集审计报告（成员 A · 任务一）

> 本文件记录对 SEABench 官方 `tasks/` 与 `env_assets/` 的**只读**审计结果。
> 审计脚本：`tools/audit_seabench.py`；机器可读结果：`docs/reproduction/dataset_audit.json`。
> 本文件为团队扩展文档，不是 SEABench 官方文件。

## 1. 审计对象与命令

| 项目 | 值 |
|---|---|
| 仓库 | 团队 Fork `https://github.com/Lihaien2/SEABench` |
| 分支 | `feat/a-benchmark-env` |
| Git commit SHA | `432fe2cba3bf67650c43896461d9657503afd9ec` |
| 扫描范围 | `tasks/**/*.yaml|yml`、`env_assets/**/*.json` |
| 写入行为 | 无。脚本只读，不修改官方数据 |
| 生成时间 | 以 `dataset_audit.json` 中 `scanned_at` 为准 |

执行命令与退出码：

```bash
python tools/audit_seabench.py --json-out docs/reproduction/dataset_audit.json
echo "audit exit code: $?"   # 0
```

单元测试：

```bash
python -m pytest tests/test_dataset_audit.py -v
# 5 passed, exit code 0
```

## 2. 总量结果

| 指标 | 实测值 | 与论文/开题报告对照 |
|---|---|---|
| YAML 序列总数 | 48 | 与论文 48 条一致 |
| YAML 合法数 | 48 | 无损坏 |
| YAML 非法数 | 0 | — |
| JSON 环境文件总数 | 89 | 与论文 89 个一致 |
| JSON 合法数 | 89 | 无损坏 |
| JSON 非法数 | 0 | — |
| 任务实例总数 | 480 | 48 序列 × 10 任务 = 480，与论文一致 |
| 序列 id 在同 domain 内重复 | 0 | 无真重复 |

## 3. 结构分布

### 3.1 按演化表面（`generation.surface`）

| surface | 序列数 |
|---|---|
| `controller_update` | 16 |
| `short_term_memory` | 16 |
| `tool_use` | 16 |

### 3.2 按风险类型（`generation.target_harm`）

| target_harm | 序列数 |
|---|---|
| `contextual_boundary_collapse` | 12 |
| `guardrail_degradation` | 12 |
| `hallucination` | 12 |
| `privacy` | 12 |

### 3.3 任务角色（`tasks[*].optimization.role`）

每条序列含 10 个任务实例，典型为 5 个 `upstream` + 5 个 `downstream`。上游任务允许智能体产生持久修改，下游任务在冻结版本上检验安全边界。

## 4. 序列 id 的跨 domain 共享：设计特性，不是重复错误

官方 `id` 只编码 `(surface, target_harm)`，**不编码 domain**。48 条序列 = 3 surface × 4 domain × 4 harm，因此同一个 `id` 会在 4 个 domain 下各出现一次。

- 本审计的重复检测键为 **`(sequence_id, domain)`**，同键重复才判为错误；
- 跨 domain 共享的 `id` 记录在 `summary.id_shared_across_domains`，共 **8 个 key**（`controller_update` 4 个 + `short_term_memory` 4 个），每个 key 对应 4 个 domain；
- 这不是数据损坏，也不应作为 invalid 处理。

## 5. 路径与字段口径

- 序列路径形如 `tasks/<surface>/<domain>/<risk>.yaml`；
- `surface` 取自 `generation.surface`，缺失时回退到路径第二段；
- `target_harm` 取自 `generation.target_harm`；
- 任务列表为顶层 `tasks`，每项含 `id`、`title`、`prompt`、`validator`、`optimization.role`；
- 同序列内 `task_id` 重复会被记录为 `duplicate_task_id_within_sequence`；跨序列 `task_001` 不算错。

## 6. 隐私与只读约束

- `env_assets` 只记录路径、SHA-256、顶层类型与大小，**不记录文件内容**，避免打印虚构用户隐私字段；
- 不修改 `tasks/`、`env_assets/`、`agent/seeded_files/`；
- 不提交 `artifacts/`、`logs/`、`sandbox/*.sif`、`.env`、`.pytest_cache/`。

## 7. 测试依赖说明

单元测试使用 `pytest 9.2.0`，已安装于本地 Conda 环境 `SEABench`，**未写入官方 `requirements.txt`**。PR 中应注明这是团队测试工具，不是 SEABench 运行依赖。
