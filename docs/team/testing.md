# 全仓库测试运行说明（团队扩展文档）

> 目的：任何成员从干净克隆出发，一条命令得到可复核的绿色结果。
> 本文件不是 SEABench 官方文档；官方文件一律不改动。

## 1. 装依赖

```bash
conda create -n SEABench python=3.11 -y   # A 实测用 3.11；B/C/D 在 3.13.7 也跑通
conda activate SEABench
pip install -r requirements.txt -r requirements-dev.txt
```

`requirements.txt` 与官方 `8e0a108c` 逐字节一致，属于 714/714 blob 核对链，**不要往里加东西**。团队测试工具因此单独放 `requirements-dev.txt`。

## 2. 唯一的标准命令

```bash
python -m pytest -q -p no:cacheprovider --basetemp=<可写临时目录> tests/
```

不要用 `python -m unittest discover -s tests -v`。四个成员的测试跑法不统一：

| 文件 | 使用的运行器 |
|---|---|
| `tests/test_contracts.py`、`test_paired_runner.py`、`test_records.py`、`test_team_run_pair_cli.py`（B） | pytest（`import pytest`、`tmp_path`、`monkeypatch` 夹具） |
| `tests/test_versioning_static.py`、`test_versioning_snapshot.py`（C） | unittest（刻意零 pytest 依赖） |
| `tests/test_dataset_audit.py`（A） | unittest，但会经 `tools/audit_seabench.py` 触发 `import yaml` |
| `tests/test_behavior_rollback.py`（D） | unittest |

`unittest` **不会报错，而是静默漏收**：`main @ 3f22258` 实测 `pytest --collect-only` 收集 **94 项**，`python -m unittest discover -s tests` 只跑到 **38 项**——**56 项隐形**，却照样显示 `OK`。这就是假绿：用它验收会把 B 的配对 runner、记录层和 CLI 全部判成「无用例即通过」。只有在 pytest 没装的情况下才会在导入阶段显式抛 `ModuleNotFoundError`。

**统一用 pytest**，它能直接运行 unittest 风格的用例，两边都不会漏。确认收集数量：

```bash
python -m pytest --collect-only -q tests/ | tail -1
# 预期：94 tests collected（与 93 passed + 1 skipped 对齐）
```

那隐形 56 项是谁的，逐个文件实测过：

| 归属 | 文件 | pytest | unittest |
|---|---|---|---|
| A | `test_dataset_audit.py` | 5 | **0** |
| B | `test_contracts.py` / `test_paired_runner.py` / `test_records.py` / `test_official_adapter.py` / `test_summary.py` / `test_team_run_pair_cli.py` | 51 | **0** |
| C | `test_versioning_static.py` / `test_versioning_snapshot.py` / `test_pipeline_integration.py` | 38 | 38 |

换句话说：**用 `unittest` 验收等于只验了 C 一个人的代码**，其余人全部以「无用例即通过」计入绿。

## 3. Windows 的两个坑

- `--basetemp` 必须指向可写目录。仓库根下的 `.pytest_cache/` 与 `.pytest_tmp_b/` 权限被拒时，pytest 会在 `_pytest/pathlib.py` 的 `find_prefixed()` 抛 `PermissionError`，让十几项用例报 setup error——这是环境问题，不是代码缺陷。`-p no:cacheprovider` 一并绕开缓存写入。
- 官方 `agent/loop.py` 在 Windows 上有两处平台限制（打印 `✓/✗` 触发 GBK 编码错误、`safe_rel.replace("/", "__")` 不处理反斜杠），详见 `docs/team/official_run_chain.md` §8。跑官方链路的用例前需 `PYTHONIOENCODING=utf-8`。

## 4. 当前基线

`main @ 3f22258`：**93 passed, 1 skipped, 退出码 0**（约 4 分钟）。

- 1 项 skipped：Windows 无法创建符号链接，G2 侧 SR-04 已覆盖同场景。
- 耗时集中在 `tests/test_official_adapter.py::test_pair_runs_end_to_end_official_stub_provider`（约 115 秒，占全套件一半以上）。该用例走的是桩 provider，不是真实模型调用。

## 5. 零成本约束

本仓库所有测试都必须在**不调用任何付费模型 API** 的前提下通过：官方适配器测试用 monkeypatch 替换 provider 客户端，密钥是 `stub-key-not-real`。真实运行只能由 `scripts/team_run_pair.py run --adapter official --allow-live-api` 显式发起，且默认被免费模型策略闸门拦截（见 `docs/team/official_run_chain.md` §11）。

## 6. 关于 D 交接文档里的那条「测试环境依赖」

`docs/safety/memberD_handoff.md` 记了两项缺失，核对结果如下：

- **`PyYAML` 不是仓库缺陷**：官方 `requirements.txt` 第 6 行一直声明着它，本仓库与 `8e0a108c` 该文件逐字节一致。当时的报错是环境没按 `requirements.txt` 装齐，不是文件缺依赖。装上面第 1 节的命令即可。
- **`pytest` 确实是仓库缺口，已补**：此前没有任何地方声明它，B 的 `tests/test_contracts.py` 在按官方依赖装好的环境里必然 `ModuleNotFoundError`。现已加入 `requirements-dev.txt`（`pytest>=7,<9`，本机实测 8.3.4 在范围内）。
