# 里程碑拆解、依赖图与检查点（AC4）

交付物：`velapay-ledger-migration`（订单 16786，AlpineForge，v1）。里程碑编号与 `checkpoints/check.py m0..m7`、`docs/dependency-graph.svg`、`reports/ac4/` 一一对应。

## 1. 依赖图（Mermaid，可渲染）

```mermaid
flowchart LR
  M0[M0 口径/基线] --> M1[M1 双式内核]
  M0 --> M2[M2 历史迁移]
  M1 --> M3[M3 费用/币种]
  M2 --> M3
  M1 --> M4[M4 日切/幂等]
  M2 --> M4
  M3 --> M5[M5 对账]
  M4 --> M5
  M5 --> M6[M6 verifier/seed]
  M6 --> M7[M7 变异/试做/审计/打包]
  classDef critical fill:#fde8e8,stroke:#d64545,stroke-width:2px;
  class M0,M1,M3,M5,M6,M7 critical;
```

同一张图的矢量版在 `docs/dependency-graph.svg`（含并行泳道与关键路径着色）。

- **关键路径**：M0 → M1 → M3 → M5 → M6 → M7。
- **并行泳道 A（内核/费用轨）**：M1 → M3。
- **并行泳道 B（历史/日历轨）**：M2 → M4。两轨在 M5 对账汇合。
- DAG 无环：每条边都从低编号指向高编号；`M2` 不依赖 `M1` 的完成，只依赖 M0 冻结的契约（入口、账户表、日期口径）。

## 2. 里程碑明细

| 里程碑 | 范围与决定 | 主要产物 | 直接依赖 | 检查点命令（在仓库根运行） | 通过标准 |
|---|---|---|---|---|---|
| M0 口径/基线 | 冻结 v4 契约：6 科目、借贷符号、最小单位、日历、费用版本、幂等键；确认初态只含 v2 且可离线生成 | `instruction.md`、`task.toml`、`environment/velapay/*` | 无 | `python checkpoints/check.py m0 <tree>` | 初态 v2 种子可建立、daily 报表可用、无 v4 对象 |
| M1 双式内核 | 选 SQLite 触发器实现只追加；账户表恰好 6 行；分录必须合计为 0 | `solution/reference/solution.patch` 中 `ledger_entry/ledger_line/ledger_account` 与四个触发器 | M0 | `python checkpoints/check.py m1 <solved>` | 6 账户、≥4 个 append-only 触发器、试算平衡 |
| M2 历史迁移 | 期初 2025-09-30 过账；全部 txn 按 `(created_at, txn_id)` 重放；退款/拒付不覆盖原分录；费用桥接表逐商户逐币种 diff=0 | `solution.patch` 的 `migrate()`、`conversion_diff` | M0 | `python checkpoints/check.py m2 <solved>` | 迁移计数与库内行数一致；每个 `v2:txn:*` 存在且 kind 不变 |
| M3 费用/币种 | 以 business_date 选 `effective_from <= date` 的最新费率，`ROUND_HALF_UP`/半入公式；JPY 指数 0；差价为 `fee_v2 - fee_v4` | `solution.patch` 的 `fee_minor()`、重估函数、桥接表 | M1、M2 | `python checkpoints/check.py m3 <solved>` | 费用收入等于独立 oracle 重算值；conversion-diff 全零 |
| M4 日切/幂等 | 以完整时间戳+机构 offset 再回退到最近营业日；周六日与机构节假日不落日；settle/revalue 重复调用不新增分录 | `Ledger.business_date/next_business_day`、`settle()`、`revalue()` | M1、M2 | `python checkpoints/check.py m4 <solved>` | migrate/settle/revalue 重跑均为 no-op，分录数不变 |
| M5 对账 | 按 `(merchant, currency)` 比较 ledger 聚合与结算行 gross/fee/net；差 1 分即不匹配；未结算日不匹配 | `settle()`、`reconciliation()`、`report reconciliation` | M3、M4 | `python checkpoints/check.py m5 <solved>` | 正常日 matched，篡改 1 分后 unmatched，未结算日 unmatched |
| M6 verifier/seed | 判分器与数据生成器分离；三组测试只读 CLI/SQLite；隐藏 seed 为 20261111（90 天/48 商户/13,000 支付/600 调整），与公开默认 20251001（220 商户/407,000 支付/11,000 调整）不同；参考解通过、空提交失败 | `tests/*`、`verifier/grade.py`、`tests/test.sh` | M5 | `python checkpoints/check.py m6 <solved>` | `grade.py --workspace <solved>` 输出 WORKSPACE PASS（三组 28 测试） |
| M7 变异/试做/审计/打包 | 14 个单点语义变异逐一判分；源码/许可清单与哈希；AC5 试做与反作弊审计；交付说明 | `scripts/mutate.py`、`scripts/check_sources.py`、`docs/provenance.md`、`reports/*`、`README.md` | M6 | `python checkpoints/check.py m7 <solved>` | 14/14 变异被杀、AC2/AC1 日志存在、交付文件齐全、参考树可迁移 |

注：投标正文里的检查点判据写作“缺前置 SKIP(3)”，最终实现改为**缺前置即 FAIL**：每个检查点在自己的临时数据库中独立重跑它需要的前提（种子 → 迁移 → …），不读取其他检查点的输出，因此“跳过”不会掩盖坏树；初始态只有 M0 通过，M1–M7 失败，这一点由 `checkpoints/run_all.sh --initial` 的日志证明。

## 3. 检查点执行方式（相互独立）

```bash
# 参考解：材料化到临时目录并断言 8/8 PASS
bash checkpoints/run_all.sh
# 初态：对 environment/ 原始树运行，断言仅 M0 通过（1/8）
bash checkpoints/run_all.sh --initial
```

- `checkpoints/check.py` 每个 `mN` 都自己新建临时目录与小型种子库（seed=20261111, days=20, merchants=10, payments=264, adjustments=24），不会复用上一个检查点的状态、文件或数据库。
- `m6` 调用 `verifier/grade.py --workspace <tree>` 跑完整隐藏 seed 三组测试（约 11 秒）。
- `m7` 检查交付文档/日志/变异汇总 14/14，并在该树上真实执行一次 migrate。
- 原始日志：`reports/ac4/checkpoints-reference.log`、`reports/ac4/checkpoints-initial.log`。
## 4. 实测结果（本机，2026-12-25 UTC+8）

- 参考树：见 `reports/ac4/checkpoints-reference.log` — 8/8 PASS（`CHECKPOINTS PASS 8/8`）。
- 初始态：见 `reports/ac4/checkpoints-initial.log` — 仅 M0 PASS，M1–M7 FAIL（1/8）。
- M6 的完整判分实测：REFERENCE PASS groups=3/3 tests=28 reward=1；EMPTY FAIL groups=0/3 tests=5 reward=0（`reports/ac2/`）。
- AC5 试做（round 1，light）：隐藏判分 `WORKSPACE PASS groups=3/3 tests=28 reward=1 seconds=10.67`（`reports/trials/rounds/round-1.grader.log`）；`bash scripts/trial_audit.sh` 输出 `TRIAL_AUDIT CORE PASS records=1 flagship=0 light=1 official_ac5=covered` 与 `TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE ...`，默认 exit 0。提案的 3 旗舰+1 轻量并未全量完成，见 `docs/trial-audit.md`。

## 5. 时间、等待与 token 记录（交付过程与模型试做）

交付代理的墙钟时间取自工具调用时间戳（UTC+8，2026-12-25），没有自己的逐轮 token 计数。模型试做 round 1 的权威时间窗口、36 个 step、token 与工具计数见 `reports/trials/run-1/transcript-metrics.json` 和 `transcript-steps.csv`；`reports/trials/rounds/round-1.json` 的 `started_at`/`ended_at`/`duration_seconds` 以宿主 turn 窗口为准。

| 阶段 | 开始–结束 | 约耗时 | 说明 |
|---|---|---|---|
| M0 口径/基线、种子与 v2 基线 | 12-25 21:19–21:32（UTC+8） | 约 13 分钟 | 读 skill/04/需求/提案，搭建初态、种子与 v2 CLI |
| M1/M2/M3/M4 参考解与三组测试 | 12-25 21:32–21:47（UTC+8） | 约 15 分钟 | v4 实现、28 个测试从红到绿、修正日切/期初/费用与结算口径 |
| M6 判分器、补丁 | 12-25 21:46–21:47（UTC+8） | 约 2 分钟 | grade.py（含自写 unified-diff applier）、solution.patch、REFERENCE/EMPTY 实跑 |
| M7 文档/变异/检查点/首次审计 | 12-25 21:47–22:05（UTC+8） | 约 18 分钟 | 14 变异、检查点、清单、审计；精确实测时间见各报告文件 |
| AC5 round 1：light 模型试做 | 12-25 14:09:33.966Z–14:27:43.458Z（UTC） | 1089.492 秒 | 模型 deepseek-v4.1-flash（opencode1010）；36 steps 合计 1085.687 s；worklog 的 1038 s 仅作历史参考，见 round-1.json |
| AC5 round 1：隐藏判分与归档 | 12-25 22:28–22:35（UTC+8） | 约 7 分钟 | Python 3.12.10 在干净副本判分 10.67 s；归档与同步 trial-audit.log |

Round 1 用量（来自宿主 session 记录）：36 steps（均有 usage），步累计 1085.687 s；3,258,430 tokens = 新输入 239,129 + 缓存读 2,867,712 + 输出 151,589；顶层 run_code 35 次/169.246 s；内层 PTC dispatch 50 次/167.048 s；pwsh 后台作业 23 个/155.759 s。`tool_wait_seconds` 是顶层工具墙钟（含嵌套 dispatch 与执行），不是纯空闲等待。`reports/ac3/mutation-summary.json` 记录每个变异的墙钟秒数，`reports/ac2/*.json` 记录每组测试秒数。
