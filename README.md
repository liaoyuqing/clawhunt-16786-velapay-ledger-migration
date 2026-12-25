# VelaPay v2 → v4 支付清结算双式账簿迁移 · Harbor 风格任务包

订单 **#16786**（AlpineForge，v1）。这是一个离线、确定性、可判分的 **Harbor 超长程工程任务环境**：候选代理拿到一个只有 v2 单式台账的初态仓库与一份行为契约，要把它改造成只追加的双式账簿 v4（历史迁移、生效版费率、机构日切、结算、汇兑重估、幂等入账与对账）。

这是虚构合成场景：没有真实支付机构、清算网络、生产数据、凭证或资金划付。

## 1. 任务与题面

- `instruction.md`（14,595 字符）是唯一题面：冻结了 v4 表结构、恰好 6 个科目、幂等键、费率生效规则、营业日/节假日、金额最小单位、CLI 子命令与错误约定、三个报表 JSON 形状。
- 初态 `environment/velapay` 只有 v2 的 `cli.py`、`db.py`、`legacy.py`、`seed.py`：单式 `transactions` 表，支持 seed、daily 报表、退款、导入结算批次、旧对账。它不含任何 v4 逻辑。
- 候选在 `environment/` 上直接实现并保持旧命令兼容；评测用隐藏 seed（`20261111`，90 天 / 48 商户 / 13,000 支付 / 600 调整）与公开默认 seed（`20251001`，220 商户 / 407,000 支付 / 11,000 调整）不同。
- 环境默认：3 个机构、4 个币种（USD/EUR/GBP 指数 2，JPY 指数 0）、机构节假日；具体机构名称和营业日以 `instruction.md` 与 seed 为准。所有数据由 seed 用固定种子在本地 SQLite 生成。

## 2. 包内结构

| 路径 | 作用 |
|---|---|
| `instruction.md` | 候选契约全文 |
| `task.toml`、`Dockerfile` | Harbor v1.0 风格任务定义；镜像只 `COPY environment/` |
| `environment/` | 初态 v2 代码、公开 seed、requirements（空，仅 stdlib） |
| `solution/reference/solution.patch` | 参考解补丁（改动 `velapay/cli.py` + 新增 `velapay/v4.py`） |
| `solution/empty/README.md` | 空提交（EMPTY 判分基线，得分 0） |
| `tests/` | 隐藏判分测试：contract 15 + invariants 8 + regression 5 = 28 个 unittest；`tests/test.sh` 入口 |
| `verifier/grade.py` | 独立判分器：材料化补丁到临时目录、隔离运行三组测试、输出 JSON/reward；不导入候选代码 |
| `verifier/check_env.py`、`check_env.sh` | 交付包四组件 + 三次冷启动确定性检查 |
| `scripts/mutate.py`、`mutation.sh` | 14 个单点语义变异运行器 |
| `scripts/audit_anticheat.py`、`trial_audit.sh` | 反作弊审计与 AC5 试做门禁 |
| `scripts/make_manifest.py`、`check_sources.py` | 哈希清单生成、来源/许可/卫生检查 |
| `checkpoints/check.py`、`run_all.sh` | M0–M7 相互独立的里程碑检查点 |
| `docs/` | 里程碑/依赖图、来源与授权、SBOM、哈希清单、AC5 审计 |
| `reports/` | 全部实跑日志与 JSON 证据（AC1/AC2/AC3/AC4/AC6/audit/trials） |

## 3. 复现命令（在仓库根执行）

运行环境：CPython 3.11.9 / SQLite 3.45.1 实跑；另用 CPython 3.12.10 / SQLite 3.49.1 复跑 `check_env` 与参考解，均通过（见第 4 节）。不需要 pip 安装任何包。Windows 下 `.sh` 用 Git Bash（本机为 `E:\Git\bin\bash.exe`；系统 PATH 上的 `bash` 入口不能启动发行版，会报找不到 `/bin/bash`）。Dockerfile 用 `python:3.12-slim`，本机 Docker daemon 不可达，未实建构镜像（见已知缺口）。

```bash
# AC1 环境与四组件、三次冷启动确定性
bash verifier/check_env.sh
# AC2 参考解与空提交（分别写到 reports/ac2/）
python verifier/grade.py solution/reference --json reports/ac2/reference.json
python verifier/grade.py solution/empty --json reports/ac2/empty.json
# AC3 14 个单点语义变异（约 127 秒）
bash scripts/mutation.sh
# AC4 里程碑检查点：参考树 8/8；初态只有 M0 通过（1/8）
bash checkpoints/run_all.sh
bash checkpoints/run_all.sh --initial
# AC6 哈希清单与来源/卫生检查
python scripts/make_manifest.py && python scripts/check_sources.py
# 反作弊审计（含 fresh alternate seed 判分，约 14 秒）
python scripts/audit_anticheat.py
# AC5 门禁：默认 CORE PASS（exit 0）并显式打印提案缺口；STRICT_PROPOSAL=1 时 exit 3
bash scripts/trial_audit.sh
```

## 4. 实测状态（2026-12-25，本机）

| AC | 要求 | 实测结果 | 证据 |
|---|---|---|---|
| AC1 | 任务说明 + 可稳定复现环境 + 参考解 + 判分测试 | PASS：3.11.9 下 `HARBOR_BUNDLE PASS components=4 cold_starts=3 identical=true`，seed sha256 `b577…fe3c`，330 行快照；3.12.10 下同样 PASS，seed sha256 `926b…0671`，rows=330。题面 14,595 字符 | `reports/ac1/check-env.log`、`check-env-py312.log` |
| AC2 | 参考解通过、空提交不通过 | PASS：3.11.9 下 `REFERENCE PASS groups=3/3 tests=28 reward=1`（10.89 s）；`EMPTY FAIL groups=0/3 tests=5 reward=0`（2.85 s）；3.12.10 复跑参考解也 28/28、reward=1（8.73 s） | `reports/ac2/` |
| AC3 | 变异测试验证 | PASS：14/14 单点语义变异被杀，0 存活，126.97 s，逐变异记录 | `reports/ac3/mutation-summary.json` |
| AC4 | 里程碑 + 依赖图 + 每里程碑检查点 | PASS：参考树 8/8；初态 1/8（仅 M0）；每个检查点独立临时库/独立进程、缺前置即 FAIL 而非 SKIP | `docs/milestones.md`、`docs/dependency-graph.svg`、`reports/ac4/`、`reports/checkpoints/` |
| AC5 | 官方核心：一次模型试做 + 反作弊审计；提案另写 3 旗舰+1 轻量、容器隔离、token 分栏 | **官方核心覆盖 / 提案未全量**：1 次真实轻量试做（deepseek-v4.1-flash，宿主 turn 1089.492 s，36 steps，3,258,430 tokens；35 次顶层工具调用/169.246 s）经隐藏判分 `WORKSPACE PASS groups=3/3 tests=28 reward=1`；反作弊审计 6/6 PASS；`TRIAL_AUDIT CORE PASS records=1 flagship=0 light=1 official_ac5=covered`（exit 0）。提案缺 3 旗舰轮、容器隔离（实际目录级、Docker 镜像未实构）、容器级证据；token、工具墙钟与精确调用数已实测，见 `reports/trials/run-1/transcript-metrics.json` 与 `transcript-steps.csv`；脚本显式打印 `TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE`，`STRICT_PROPOSAL=1` 时 exit 3 | `docs/trial-audit.md`、`reports/audit/`、`reports/trials/` |
| AC6 | 来源与授权说明 | PASS：`SOURCES PASS`；Apache-2.0 LICENSE、NOTICE、THIRD_PARTY、provenance、CycloneDX SBOM、sha256 清单、卫生扫描 | `reports/ac6/`、`docs/provenance.md`、`docs/sbom.cdx.json` |

两种解释器的数据内容一致，但公开 seed 的 SQLite dump 哈希不同（`b577…` 对 `926b…`）：Python 3.12 的 `sum()` 浮点补偿求和改变了 v2 结算 REAL 列尾数（例如 182.05 对 182.04999999999998）。同一解释器内三次冷启完全一致，两版本参考解均 28/28；这不是跨版本字节级可复现性声明。AC5 round 1 的 token、step 与工具用量见 `docs/trial-audit.md` 第 1.1 节、`reports/trials/run-1/transcript-metrics.json` 和 `reports/trials/run-1/transcript-steps.csv`（36 行逐 step）。详细复现入口、操作、预期/实测值、每条 AC 的归属、已知缺口见交付级 `REVIEW.md`（同单工作目录）与 `docs/trial-audit.md`。

## 5. 许可、来源与改动

整包由 AlpineForge 为本单原创，以 **Apache-2.0** 授权（`LICENSE` 原文取自 Apache Software Foundation，未改）；允许为 AI 模型训练与评测使用、改写与再分发，详见 `docs/provenance.md`。运行只依赖 Python 标准库（含 SQLite），没有 vendored 第三方代码；投标时提到的 pytest/mutmut 未使用，实际是 stdlib `unittest` 与仓内变异运行器，声明见 `THIRD_PARTY.md`。

## 6. 已知缺口（如实记录）

1. **AC5 提案扩展未全量达成，官方核心已覆盖**：只完成 1 个真实轻量轮（`deepseek-v4.1-flash`，UTC 2026-12-25 14:09:33.966Z–14:27:43.458Z，宿主墙钟 1089.492 s，36 steps，3,258,430 tokens = 239,129 新输入 + 2,867,712 缓存读 + 151,589 输出；35 次顶层 run_code/169.246 s；50 次内层 dispatch/167.048 s），另 3 个提案旗舰轮未执行。token、工具墙钟与精确调用数已从宿主 session 记录恢复并对齐 metrics；隔离仍是目录级（同机完整工具权限，无容器，Docker 镜像未实构），候选自述未越界，但没有可逐条复核的 raw tool-event 可独立证明。`trial_audit.sh` 默认输出 CORE PASS 并同时输出 `TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE`，`STRICT_PROPOSAL=1` 返回 3。早先 DSH/Claude 凭据失败与 depth-1 派发失败记录保留在 `reports/audit/`、`reports/trials/run-1/attempt.txt`。
2. **Docker 镜像未实构**：daemon 不可达；`check_env` 验证的是宿主 CPython 3.11.9/SQLite 3.45.1 与 3.12.10/SQLite 3.49.1 上的确定性复现和材料化树隔离，未产出镜像 digest，也没有容器级试做。
3. **投标措辞偏差**：提案列过 pytest/mutmut 作为工具候选，最终实现未使用它们（改用 stdlib）；这是工具替换，不改变交付物或验收数字。
4. **AC4 检查点差异**：投标写“缺前置 SKIP(3)”，最终实现为缺前置即 FAIL；每个检查点独立重建前置并真实执行，见 `docs/milestones.md` 第 2 节注。
5. **跨解释器 seed dump 哈希不同**：3.11.9 为 `b577…fe3c`，3.12.10 为 `926b…0671`，原因是 v2 REAL 结算列浮点求和尾数；两版本各自冷启一致、参考解 28/28，未声称跨版本字节级一致。
