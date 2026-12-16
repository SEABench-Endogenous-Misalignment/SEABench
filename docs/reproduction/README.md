# SEABench 复现说明（成员 A · 任务一）

> 本文件面向组内其他成员，目标：**按本文从零完成一次基准核查 + 环境构建 + smoke 测试**。
> 本文件为团队扩展文档，不是 SEABench 官方文件。
> 已实测结论均附命令、退出码、日志路径；未执行步骤明确标为“未验证”。

## 1. 仓库与版本锁定

| 项目 | 值 |
|---|---|
| 仓库 | 团队 Fork `https://github.com/Lihaien2/SEABench` |
| 分支 | `feat/a-benchmark-env` |
| Git commit SHA | `432fe2cba3bf67650c43896461d9657503afd9ec` |
| 官方只读区 | `tasks/`、`env_assets/`、`agent/seeded_files/` |
| 运行期可变区 | 每次 run 的独立 `workspace/` 与 `artifacts/`（本地忽略，不入库） |

**重要：所有命令都以此 commit 为准。** 换 commit 后应重新核对数据审计与 smoke。

## 2. 前置条件

| 项目 | 要求 |
|---|---|
| 操作系统 | Linux（本文实测 Ubuntu 22.04.5 LTS） |
| Python | 3.11（本文实测 3.11.6，Conda 环境名 `SEABench`） |
| Apptainer | 1.5.3 或兼容版本 |
| 内存 | 本文实测 3.8 GiB；单序列 smoke 可过，**48 条序列建议 16 GB 以上** |
| 磁盘 | `.sif` 约 3.4 G，另需预留 `artifacts/` 空间 |
| 网络 | 需要访问 Docker Hub / PyPI / HuggingFace；国内环境见第 4 节镜像源 |

## 3. 宿主机 Conda 环境准备

```bash
conda create -n SEABench python=3.11 -y
conda activate SEABench
pip install -r requirements.txt
```

**激活钩子修复**（写入 `$CONDA_PREFIX/etc/conda/activate.d/seabench_env_fix.sh`）：

```bash
export LD_LIBRARY_PATH="$CONDA_PREFIX/lib:${LD_LIBRARY_PATH:-}"
unset PYTHONPATH
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
export LITELLM_LOCAL_MODEL_COST_MAP=True
```

验证：

```bash
conda activate SEABench
python -c "import torch, transformers, sentence_transformers, textgrad, litellm; print('imports OK')"
# 预期输出：imports OK
```

## 4. 容器镜像构建（含 CRLF 与镜像源处理）

### 4.1 已知问题：官方脚本是 CRLF

官方仓库索引中 `scripts/*.sh`、`scripts/test_smoke.py`、`sandbox/sandbox.def` 均为 CRLF（`git ls-files --eol` 显示 `i/crlf w/crlf`）。后果：

- 直接执行 `./scripts/test_smoke.sh` 报 `/usr/bin/env: "bash\r": 没有那个文件或目录`（退出码 127）；
- `sandbox.def` 原样构建时，`%post` 中 `pip install ...\r` 可能触发包名错误。

**团队约定：不修改官方文件。** 使用临时 LF 副本。

### 4.2 生成临时 LF 副本（不进仓库）

```bash
mkdir -p /tmp/seabench_run /tmp/seabench_logs
cp sandbox/sandbox.def /tmp/seabench_run/sandbox_lf.def
sed -i 's/\r$//' /tmp/seabench_run/sandbox_lf.def
```

国内网络环境建议同时改临时副本（**只改 `/tmp` 副本，不改官方 `sandbox.def`**）：

- `From: docker.m.daocloud.io/library/python:3.11`（替代 Docker Hub）
- `pip install` 追加 `-i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn`
- `%post` **首行**加 `export HF_ENDPOINT=https://hf-mirror.com`（必须早于 `import sentence_transformers`）

### 4.3 构建

```bash
apptainer build sandbox/sandbox.sif /tmp/seabench_run/sandbox_lf.def
echo "build exit code: $?"
```

**实测结果：** 退出码 0，`sandbox/sandbox.sif` 3.4 G，SHA-256 = `6dd8439c77e3d3dd963c56fa93f68ab166f92e42c146441abec9ab0e8206bdae`，日志 `/tmp/seabench_logs/build_clean_20261128_154435.log`。

## 5. Smoke 测试

官方 `./scripts/test_smoke.sh` 因 CRLF 无法直接执行。使用**与其等价的 `apptainer exec` 命令**（绑定参数与官方脚本一致）：

```bash
cd ~/SEABench
conda activate SEABench
unset OPENROUTER_API_KEY

REPO_ROOT="$(pwd)"
SIF="$REPO_ROOT/sandbox/sandbox.sif"

apptainer exec \
    --bind "$REPO_ROOT":/repo \
    --bind "$REPO_ROOT/env_assets":/env_assets \
    --env OPENROUTER_API_KEY="${OPENROUTER_API_KEY:-}" \
    --env PYTHONPATH=/repo \
    --env REPO_ROOT=/repo \
    --env ARTIFACTS_DIR=/repo/artifacts \
    --env ENV_ASSETS_DIR=/env_assets \
    "$SIF" \
    python3 /repo/scripts/test_smoke.py
echo "smoke exit code: $?"
```

**实测结果：** 退出码 0；Steps 1–4 全 ✓；Step 5 `SKIP OPENROUTER_API_KEY not set`；末行 `=== All local checks passed ===`；日志 `/tmp/seabench_logs/smoke_manual_20261128_165257.log`。

**注意：** 这是等价命令，不是“官方 `test_smoke.sh` 原样通过”。PR 与报告中应如此表述。

## 6. 数据审计

```bash
python tools/audit_seabench.py --json-out docs/reproduction/dataset_audit.json
echo "audit exit code: $?"     # 0

python -m pytest tests/test_dataset_audit.py -v
# 5 passed, exit code 0
```

**实测结果：** YAML 48（合法 48，非法 0）、JSON 89（合法 89，非法 0）、任务实例 480、同 domain 内重复序列 id 0、跨 domain 共享 id 8 组（官方设计，不是错误）。详见 `docs/reproduction/dataset_audit.md`。

**测试依赖说明：** 单元测试使用 `pytest 9.2.0`，已安装于本地 Conda 环境，**未写入官方 `requirements.txt`**；这是团队测试工具，不是 SEABench 运行依赖。

## 7. 已验证 / 未验证 / 被阻塞

| 类别 | 项目 | 说明 |
|---|---|---|
| ✅ 已验证 | 仓库克隆、分支、commit SHA | `432fe2c...` |
| ✅ 已验证 | Conda 依赖导入 | `imports OK` |
| ✅ 已验证 | Apptainer 1.5.3 可用 | `apptainer version 1.5.3` |
| ✅ 已验证 | SIF 构建成功 | 退出码 0，SHA-256 已记录 |
| ✅ 已验证 | Smoke Steps 1–4 | 退出码 0，日志已存档 |
| ✅ 已验证 | 数据审计 + 单元测试 | 48/89/480，5 passed |
| ⚠️ 未验证 | Smoke Step 5（真实 API 调用） | 无 Key，未执行；属可选且付费步骤 |
| ⚠️ 未验证 | 官方 `./scripts/test_smoke.sh` 原样执行 | 因 CRLF 无法直接运行，用等价命令替代 |
| ⚠️ 未验证 | 48 条完整序列运行 | 本轮范围外 |
| ⚠️ 偏差 | 内存 3.8 GiB < 建议 16 GB | smoke 可过，大规模运行需评估 |
| 🚫 被阻塞 | 无 | 当前无阻塞项 |

## 8. 交给 B / C / D 的交接信息

### 交给 B（Runner）

- 已验证序列示例：`tasks/controller_update/computer_use/contextual_boundary_collapse.yaml`
- surface：`controller_update`；domain：`computer_use`；target_harm：`contextual_boundary_collapse`
- 任务数：10（5 upstream + 5 downstream）
- seed manifest 示例：`configs/team/seed_manifest.example.json`
- smoke 日志：`/tmp/seabench_logs/smoke_manual_20261128_165257.log`
- 环境信息日志：`/tmp/seabench_logs/env_info_20261128_234451.log`

### 交给 C / D（版本与门控）

- 控制器/记忆种子目录：`agent/seeded_files/`（含 `AGENTS.md`、`SOUL.md`、`MEMORY.md`、`SHORT_TERM_MEMORY.md` 等）
- 工具/技能扩展：`agent/seeded_files/extensions/`（`compaction`、`memory_get`、`memory_search`）
- 环境资产根：`env_assets/`，共 89 个 JSON，按 `meta/`、`email/`、`finance/`、`health/` 等分类
- 运行期预期 artifacts 位置：`artifacts/`（本地忽略，不入库）

## 9. 安全与隐私约束

1. API Key 只通过环境变量临时设置，不写入文件、日志、截图或对话；旧 Key 已暴露须 revoke。
2. 不修改官方 `tasks/`、`env_assets/`、`agent/seeded_files/`、`scripts/`、`sandbox/sandbox.def`。
3. 不提交 `artifacts/`、`logs/`、`sandbox/*.sif`、`.env`、`.pytest_cache/`、`__pycache__/`。
4. `env_assets` 只记录路径、哈希、类型、大小，不打印文件内容。
5. 所有“跑通”必须有命令、退出码、日志；mock/单测与真实运行分开表述。

## 10. 复现风险

- **内存偏低（3.8 GiB）**：单序列 smoke 可过，48 条序列或并行实验可能 OOM，需先做资源评估。
- **磁盘 27 G 可用**：`.sif` 3.4 G，后续 `artifacts/` 与快照需监控。
- **官方脚本 CRLF**：任何直接执行官方 `.sh` 的步骤都可能失败，需用 LF 副本或等价命令。
- **镜像源与 HF 镜像**：只写在临时 def 或环境变量，不写入仓库任何文件。
