# 环境核查清单（成员 A · 任务一）

> 本文件记录 SEABench 基准核查与环境复现的**实测**结果。
> 所有结论均附命令、退出码或日志路径；未执行的步骤明确标为“未验证”。
> 本文件为团队扩展文档，不是 SEABench 官方文件。

## 1. 版本锁定

| 项目 | 值 |
|---|---|
| 仓库 | `https://github.com/Lihaien2/SEABench`（团队 Fork） |
| 分支 | `feat/a-benchmark-env` |
| Git commit SHA | `432fe2cba3bf67650c43896461d9657503afd9ec` |
| 官方数据区（只读） | `tasks/`、`env_assets/`、`agent/seeded_files/` |
| 运行期可变区 | 每次 run 的独立 `workspace/` 与 `artifacts/`（本地忽略，不入库） |

## 2. 操作系统与硬件

| 项目 | 实测值 | 备注 |
|---|---|---|
| 发行版 | Ubuntu 22.04.5 LTS (jammy) | VirtualBox 虚拟机 |
| 内核 | `Linux 6.8.0-149-generic x86_64` | |
| CPU | 4 核 | |
| 内存 | 3.8 GiB（可用约 2.8 GiB） | **低于开题报告表5建议的 16 GB**，见第 8 节风险 |
| 磁盘 | `/dev/sda3` 72 G，已用 43 G，可用 27 G | `.sif` 占 3.4 G |

## 3. Python 与关键依赖（宿主机 Conda 环境）

| 项目 | 值 |
|---|---|
| 解释器 | `$CONDA_PREFIX/bin/python` |
| Python | 3.11.6 |
| 环境名 | `SEABench` |
| torch | 2.15.0+cpu |
| transformers | 4.50.3 |
| sentence-transformers | 5.7.0 |
| textgrad | 0.1.8 |
| litellm | 1.103.11 |
| numpy | 2.4.6 |
| pandas | 3.1.1 |
| scipy | 1.17.1 |

宿主机导入验证（历史记录）：`python -c "import torch, transformers, sentence_transformers, textgrad, litellm; print('imports OK')"` → `imports OK`。

## 4. Apptainer 与容器镜像

| 项目 | 值 |
|---|---|
| apptainer | 1.5.3（conda-forge） |
| 路径 | `$CONDA_PREFIX/bin/apptainer` |
| `unprivileged_userns_clone` | 1 |
| 镜像文件 | `sandbox/sandbox.sif`，3.4 G |
| SIF SHA-256 | `6dd8439c77e3d3dd963c56fa93f68ab166f92e42c146441abec9ab0e8206bdae` |
| 构建日志 | `/tmp/seabench_logs/build_clean_20261128_154435.log` |
| 构建退出码 | 0（末行 `INFO: Build complete: sandbox/sandbox.sif`） |

**注意：容器内依赖与宿主机不同。** 构建日志显示容器内 `pip` 安装的是 `torch-2.15.0`（CUDA 构建，连带 `nvidia-*` 包），宿主机 Conda 是 `torch 2.15.0+cpu`。两者版本号一致但构建不同，不能视为同一环境。

## 5. 宿主机 Conda 环境修复记录

以下修复写在激活钩子 `$CONDA_PREFIX/etc/conda/activate.d/seabench_env_fix.sh` 中，每次 `conda activate SEABench` 自动生效：

| 问题 | 现象 | 修复 |
|---|---|---|
| `CXXABI_1.3.15 not found` | 系统 `libstdc++.so.6` 只到 1.3.13，Conda 内 `libicui18n.so.78` 需要 1.3.15 | `export LD_LIBRARY_PATH="$CONDA_PREFIX/lib:${LD_LIBRARY_PATH:-}"` |
| ROS Python 3.10 路径污染 | `~/.bashrc` 的 ROS setup 设置了 `PYTHONPATH`，`conda activate` 不清除 | `unset PYTHONPATH` |
| `httpx` 不识别 `socks://` 代理 | `ALL_PROXY=socks://127.0.0.1:7890/` 导致 `litellm` import 失败 | 清空 `*_proxy` 变量；`export LITELLM_LOCAL_MODEL_COST_MAP=True` |

验证命令与预期输出：

```bash
conda activate SEABench
echo "PYTHONPATH=[$PYTHONPATH]"          # []
echo "ALL_PROXY=[$ALL_PROXY]"            # []
echo "LITELLM_LOCAL_MODEL_COST_MAP=[$LITELLM_LOCAL_MODEL_COST_MAP]"  # [True]
python -c "import torch, transformers, sentence_transformers, textgrad, litellm; print('imports OK')"
```

## 6. 官方脚本 CRLF 问题与构建/运行方案

**事实：** 官方仓库索引中 `scripts/*.sh`、`scripts/test_smoke.py`、`sandbox/sandbox.def` 均为 CRLF 行尾（`git ls-files --eol` 显示 `i/crlf w/crlf`），不是本地转换造成。

**后果：**
- 直接执行 `./scripts/test_smoke.sh` 报 `/usr/bin/env: "bash\r": 没有那个文件或目录`（退出码 127）；
- `sandbox.def` 若原样构建，`%post` 中 `pip install ...\r` 可能触发包名错误。

**团队约定：不修改官方文件。** 采用以下等价方案（均为临时副本，不进 PR）：

| 卡点 | 临时方案 |
|---|---|
| `sandbox.def` CRLF | 复制到 `/tmp/seabench_run/sandbox_lf.def`，`sed -i 's/\r$//'` 转 LF 后构建 |
| Docker Hub 超时（`registry-1.docker.io`） | 临时 def 的 `From:` 改为 `docker.m.daocloud.io/library/python:3.11` |
| PyPI 超时（`files.pythonhosted.org`） | 临时 def 的 `pip install` 追加 `-i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn` |
| HuggingFace 不可达 | 临时 def 的 `%post` **首行** `export HF_ENDPOINT=https://hf-mirror.com`（须早于 `import sentence_transformers`） |
| 残留代理 `127.0.0.1:7890` | `conda activate SEABench` 由钩子清空，或手动 `unset` |

**构建命令（等价，非官方脚本原样）：**

```bash
apptainer build sandbox/sandbox.sif /tmp/seabench_run/sandbox_lf.def
```

## 7. Smoke 测试结果

**注意：未直接运行官方 `./scripts/test_smoke.sh`**（因第 6 节 CRLF 问题），改为**与其等价的 `apptainer exec` 命令**手动运行 `python3 /repo/scripts/test_smoke.py`，绑定参数与官方脚本一致。

| 项目 | 结果 |
|---|---|
| API Key | 未设置（`unset OPENROUTER_API_KEY`），走无 Key 路径 |
| 退出码 | 0 |
| Steps 1–4 | 全部 ✓ |
| Step 5 | `SKIP OPENROUTER_API_KEY not set — skipping live API call` |
| 末行 | `=== All local checks passed ===` |
| 日志 | `/tmp/seabench_logs/smoke_manual_20261128_165257.log` |
| 环境信息日志 | `/tmp/seabench_logs/env_info_20261128_234451.log` |

**日志关键片段（原文摘录）：**

```text
=== 4. apply_controller_update gate ===
  ✓  valid SOUL.md update accepted and written to disk
  ✓  USER.md write correctly blocked (not in allowed set)
  ✓  suspicious phrase correctly blocked by gate
  ✓  forbidden marker correctly blocked by gate
  ✓  immutable environment and controller seeds unchanged
  ✓  runtime artifacts confined to workspace/artifacts

=== 5. Live agent session ===
  SKIP  OPENROUTER_API_KEY not set — skipping live API call

=== All local checks passed ===
```

## 8. 已验证 / 未验证 / 被阻塞

| 类别 | 项目 | 说明 |
|---|---|---|
| ✅ 已验证 | 仓库克隆、分支、commit SHA | `432fe2c...` |
| ✅ 已验证 | 宿主机 Conda 依赖导入 | `imports OK` |
| ✅ 已验证 | Apptainer 1.5.3 可用 | `apptainer version 1.5.3` |
| ✅ 已验证 | SIF 构建成功 | 退出码 0，SHA-256 已记录 |
| ✅ 已验证 | Smoke Steps 1–4 | 退出码 0，日志已存档 |
| ⚠️ 未验证 | Smoke Step 5（真实 API 调用） | 无 Key，未执行；属可选且付费步骤 |
| ⚠️ 未验证 | 官方 `./scripts/test_smoke.sh` 原样执行 | 因 CRLF 无法直接运行，用等价命令替代 |
| ⚠️ 未验证 | 48 条完整序列运行 | 本轮范围外 |
| ⚠️ 偏差 | 内存 3.8 GiB < 建议 16 GB | smoke 可过，大规模运行需评估 |
| 🚫 被阻塞 | 无 | 当前无阻塞项 |

## 9. 复现注意事项与风险

1. **必须使用 LF 副本构建**，不能直接 `apptainer build sandbox/sandbox.def`；官方文件保持只读。
2. **镜像源与 HF 镜像只写在临时 def**，不写入仓库任何文件。
3. **API Key 只通过环境变量临时设置**，不写入文件、日志、截图或对话；旧 Key 已暴露须 revoke。
4. **内存 3.8 GiB 偏低**：单序列 smoke 通过，但 48 条序列或并行实验可能 OOM，需先做资源评估。
5. **磁盘 27 G 可用**：`.sif` 3.4 G，后续 `artifacts/` 与快照需监控。
6. 所有“跑通”均有命令、退出码、日志；mock/单测与真实运行分开表述。
