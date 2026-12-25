# 来源、原创性与授权说明（AC6）

订单 #16786 · AlpineForge · 交付 v1 · 2026-12-25

## 1. 总结声明

- **原创**：除 `LICENSE` 的标准 Apache 许可原文外，本交付的题面、环境、测试、参考解、判分器、检查点、脚本和文档均为本单新写的原创工作；未复制任何外部源码、数据集、字体、图片或模型。
- **许可**：整包以 **Apache-2.0** 授权（`LICENSE`，未修改的 Apache License 2.0 全文）。`NOTICE.md`、`THIRD_PARTY.md` 和 `docs/sbom.cdx.json` 一并提供。
- **AI training / AI 训练与评测授权**：版权方 AlpineForge 在 Apache-2.0 下授权使用、复制、修改、再分发和改写加工本交付，**明确不禁止将本交付用于 AI 模型的训练与评测（AI training and evaluation）**；再分发须保留 `LICENSE` 与版权/许可声明。
- **数据**：全部为 synthetic（合成）数据，由 `environment/velapay/seed.py` 以固定种子在本地确定性生成；无真实生产数据、无真实客户/人员信息、无有效凭证、无真实品牌。
- **第三方**：0 个 vendored 第三方源码/数据/模型；运行时只依赖 Python 标准库（含 SQLite）。详见 `THIRD_PARTY.md`。

## 2. 文件级来源

| 目录/范围 | 文件 | 来源与说明 |
|---|---|---|
| 顶层 | `.gitignore`、`Dockerfile`、`LICENSE`、`NOTICE.md`、`README.md`、`THIRD_PARTY.md`、`instruction.md`、`task.toml` | 原创。题面与任务定义、README/声明、Dockerfile（只复制 environment/）、`LICENSE` 为标准 Apache-2.0 原文（取自 Apache 基金会）。 |
| environment/ | `environment/velapay/__init__.py`、`environment/velapay/cli.py`、`environment/velapay/db.py`、`environment/velapay/legacy.py`、`environment/velapay/seed.py` | 原创初态 v2 CLI/DB/legacy 与确定性合成 seed；`requirements.txt` 仅有注释，无第三方包。 |
| tests/ | `tests/__init__.py`、`tests/common.py`、`tests/test.sh`、`tests/test_contract.py`、`tests/test_invariants.py`、`tests/test_regression.py` | 原创 28 个 unittest（contract 15 / invariants 8 / regression 5）、独立 oracle 与入口 `test.sh`。 |
| verifier/ | `verifier/check_env.py`、`verifier/check_env.sh`、`verifier/grade.py` | 原创判分器（stdlib unified-diff 应用、子进程隔离）、环境确定性检查。 |
| solution/ | `solution/README.md`、`solution/empty/README.md`、`solution/reference/solution.patch` | 原创参考解补丁（仅改 `velapay/cli.py`、新增 `velapay/v4.py`）、空提交说明与 solution 说明。 |
| scripts/ | `scripts/audit_anticheat.py`、`scripts/check_sources.py`、`scripts/make_manifest.py`、`scripts/mutate.py`、`scripts/mutation.sh`、`scripts/trial_audit.sh` | 原创 14 变异运行器、来源/哈希/卫生检查、反作弊审计、AC5 试做门禁、清单生成。 |
| checkpoints/ | `checkpoints/check.py`、`checkpoints/run_all.sh` | 原创 M0–M7 独立检查点与运行脚本。 |
| docs/ | `docs/dependency-graph.svg`、`docs/milestones.md`、`docs/sbom.cdx.json`、`docs/trial-audit.md` | 原创里程碑/依赖图/本说明/SBOM/AC5 审计/哈希清单（清单为生成物）。 |

`reports/` 下是所有验证活动的原始日志与 JSON 证据（生成物，重新运行命令可复现），有意不纳入 `docs/sha256-manifest.json`；其中可能包含本机临时路径、试用错误信息，但不含任何有效凭证。

## 3. 合成数据的边界

- `seed.py` 用 Python 标准库 `random.Random(seed)` 生成：3 个虚构 acquirer 及其 offset 变更/节假日、费率版本、220 个 `Synthetic Merchant NNNN`（id `M0001` 形式）、期初余额、4 币种的交易/退款/拒付、结算说明与保证金流水。
- 时间窗为 2025-10-01 至 2025-12-30（90 天，测试可缩窗）；所有名称、金额、汇率均由随机种子决定。无手机号/邮箱/证件/银行卡/真实账号/真实商户。
- 测试用独立隐藏 seed `20261111` 及缩小规模（90 天/48 商户/13,000 支付/600 调整）；公开默认 seed `20251001` 及规模（220/407,000/11,000）与隐藏 seed 不同。
- 参考解、oracle 与测试均为本单原创，无外部答案来源；`solution/reference/solution.patch` 由本单初态与参考实现直接 `git diff` 得到。

## 4. 工具与许可说明

- 运行与测试只用 CPython 标准库（`unittest`、`sqlite3`、`decimal`、`hashlib` 等）；没有 pytest、mutmut、requests 或任何第三方 pip 包。投标正文曾把 pytest/mutmut 列为可能工具，最终用标准库 unittest 与仓内变异运行器替代，产物与验收数字不受影响（披露于 THIRD_PARTY/README/REVIEW）。
- `LICENSE` 为 Apache License 2.0 标准文本，来源 Apache Software Foundation 的许可文本文件，未修改。
- 依赖版本（实测宿主）：CPython 3.11.9、SQLite 3.45.1；`Dockerfile` 声明 `python:3.12-slim`，但本机 Docker daemon 不可达，镜像未构建（见 AC5 审计与 REVIEW 已知缺口）。

## 5. 如何核验

```bash
python scripts/make_manifest.py     # 重新生成 docs/sha256-manifest.json（文件→sha256）
python scripts/check_sources.py     # 逐文件比对哈希、强制文档齐全、卫生红线扫描
```

`check_sources.py` 的实际输出见 `reports/ac6/sources.log`：它要求 `README.md`、`LICENSE`、`NOTICE.md`、`THIRD_PARTY.md`、`docs/provenance.md`、`docs/sbom.cdx.json`、`docs/milestones.md`、`docs/dependency-graph.svg`、`docs/trial-audit.md`、`docs/sha256-manifest.json` 齐全；并扫描仓库全部文本中的凭据前缀、Bearer 头、回环主机名、裸 IPv4、40 位十六进制串、非保留 domain 邮箱、非白名单 URL。
