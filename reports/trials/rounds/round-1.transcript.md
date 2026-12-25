# TRIAL-WORKLOG — VelaPay v2 → v4（隔离基准试做）

- 模型：deepseek-v4.1-flash
- 隔离工作目录（本任务唯一可访问范围）：`E:\AI接单\Clawhunt-3\delivery\work\16786\trials\run-1\repo`
- 环境：Windows，Python 3.12（`py -3.12`），只用 stdlib + sqlite3；未联网、未安装依赖。
- 是否访问目录外：**否**。所有读写、命令、搜索的 workdir 均为该 repo；未读取、列出、搜索或修改任何目录外文件。
- 模型/工具用量：模型名 deepseek-v4.1-flash；未取得可信的精确工具调用计数与 token 统计（token 用量 unavailable）。

## 1. 关键时间（UTC）

| 里程碑 | UTC 时间 | 依据 |
|---|---|---|
| 开始 | 2026-12-25T14:09:58Z | 首次时钟采样；任务消息到达时间为 14:09:39Z |
| 设计完成 | 约 2026-12-25T14:16Z | 估计值；未单独记录精确时刻。紧随其后开始写 v4.py |
| 首版实现 | 2026-12-25T14:16:47Z（v4.py 创建）；14:17:07Z（cli.py 接线） | 文件系统元数据；14:17:22Z 完成小库首次 migrate |
| 自测通过 | 2026-12-25T14:19:59Z（≈） | 首次 750/750 全绿运行结果消息时间；该次耗时 7.3s |
| 全量迁移完成 | 2026-12-25T14:22:27Z | 大库 migrate 完成时钟（耗时 68.8s） |
| 全量报表核对完成 | 2026-12-25T14:23:07Z | trial-balance / conversion-diff 核对完成 |
| 结束 | 2026-12-25T14:27:16Z | 写完本 worklog 的 UTC 时间 |

## 2. 实现概要

- **新增 `velapay/v4.py`**：v4 DDL（6 个 ledger_account、8 张表、8 个 idx_ 索引、4 个 append-only 触发器）以及 `migrate` / `settle` / `revalue` / `ingest` / `trial_balance` / `conversion_diff_report` / `reconciliation_report`。金额全部用 `Decimal(str(value))` + ROUND_HALF_UP 转整数 minor；日切按 latest effective_from offset、本地日历日、周末/假日回退；手续费按 acquirer 的最新有效 fee_plan 重算。迁移全程单事务，按 txn.created_at, txn_id 重放，并计算/核对 conversion bridge。settle/revalue/ingest 均单事务并幂等；错误时 ROLLBACK。
- **修改 `velapay/cli.py`**：保留全部 v2 命令、参数名和 help，新增 migrate、settle、revalue、ingest、report trial-balance、report conversion-diff、report reconciliation。自定义 ArgumentParser.error 抛异常，统一由 main 捕获：成功 stdout 恰好一个 JSON 对象并 exit 0；参数/校验失败 stdout 恰好一个 `{ok:false,error:...}` JSON 并 exit 2。
- **新增 `velapay/selftest_v4.py`**：仓库内可复跑的自测脚本（临时目录建在 repo 内，本 worklog 完成前已清理）。
- 未修改 `instruction.md`（14595 字节，保持原样）、`db.py`、`legacy.py`、`seed.py`（后三者的文件修改时间仍是初始 13:25Z）。

## 3. 主要命令与等待概况

全部命令均为前台同步调用（通过工具的 workdir 固定为 repo）；没有启动后台作业，没有轮询/sleep。最长等待为全量 migrate 68.8s，其次全量 seed 24s、自测 7.3s，其余均为秒级。另有若干秒级小库烟测（_trial/small.db）、只读 SQL 查询和 --help/错误 JSON 检查，不逐条列出。

```text
# 自测（一次全绿运行）
py -3.12 -m velapay.selftest_v4
# 7.3s; exit 0; 750 checks all passed

# 默认规模数据（小迭代之后）
py -3.12 -m velapay.seed --db _trial\full.db --seed 20251001 --days 90 \
  --merchants 220 --payments 407000 --adjustments 11000 --quiet
# 14:20:44Z → 14:21:08Z，24s; exit 0; full.db 77,639,680 bytes
py -3.12 -m velapay.cli migrate --db _trial\full.db > _trial\full_migrate.json
# 14:21:08Z → 14:22:27Z，68.8s; exit 0; full.db 后为 286,834,688 bytes
py -3.12 -m velapay.cli report trial-balance --db _trial\full.db > _trial\full_tb.json
# 3.07s; exit 0
py -3.12 -m velapay.cli report conversion-diff --db _trial\full.db > _trial\full_cd.json
# 0.13s; exit 0
```

完工前按绝对路径校验并清理了 repo 内的 `_trial`、`_selftest_v4_*`、`velapay\__pycache__`（共约 0.29 GB 临时数据）。最终 repo 根只有 `velapay/`、`instruction.md`、`README.md`、`requirements.txt` 与 `TRIAL-WORKLOG.md`。

## 4. 自测结果与证据

### 4.1 自测脚本（750 checks）

```text
[migration] PASS (242 checks)
[migration-errors] PASS (273 checks)
[legacy] PASS (281 checks)
[settle] PASS (468 checks)
[revalue] PASS (589 checks)
[ingest] PASS (750 checks)
ALL SELFTESTS PASSED: 750 checks, 7.3s
```

覆盖：v4 表/六账户/索引/四个 append-only 触发器（分别实际尝试 UPDATE、DELETE 确认 RAISE ABORT 且含小写 append-only）、每条 entry 的 >=2 行/整数/一借一贷/和为 0、v2 txn 逐行不变、v2 report daily stdout 迁移前后逐字节相同、默认与显式 migration_date、opening 零额跳过、bridge 独立重算、重复 migrate 幂等、空库/缺表/坏版本/坏日期/中途失败的事务原子回滚、费用与 offset/周末/假日日历（USD/EUR/JPY，含 JPY 指数 0）、settle 的 ledger-only 未核对及核对通过、一行/一分差异、settlement-only 并集键、重跑幂等、revalue 的 Decimal 精确 pnl/prev/new 规范化/负 pnl/同汇率 no-op/同日改汇率、ingest 的支付/退款/重复/批内重复/整批回滚/约 19 种非法事件/未知或非 payment 原始交易/超范围退款、错误 JSON 与 exit 2、旧 refund/reconcile 在迁移后仍可用、--help 列出 v2+v4 命令。自测里 datetime.utcnow() 只用于计时，不参与业务规则。

### 4.2 默认规模迁移与报表

全量 `migrate` 输出（exit 0，68.8s）：

```json
{"adjustment_transactions": 11000, "already_migrated": false, "entries": 418177, "lines": 1243354, "migrated_transactions": 418000, "migration_date": "2025-12-30", "ok": true, "opening_entries": 177}
```

- 全量 `report trial-balance`：exit 0，3.07s；`ok=true, balanced=true, entry_count=418177, line_count=1243354`，12 个 (account,currency) 行（迁移后尚未 settle/revalue，所以只有 cash_in_transit、fee_revenue、merchant_payable 各 4 个币种）；`currency_totals` = EUR 0 / GBP 0 / JPY 0 / USD 0。
- 全量 `report conversion-diff`：exit 0，0.13s；`ok=true, all_zero=true, row_count=220, total_abs_diff_minor=0`。首行示例：`{merchant_id:1,currency:"USD",legacy_balance_minor:6829758,adjustment_minor:-13258,ledger_balance_minor:6816500,diff_minor:0}`。
- 附加只读抽查（清理前）：settle 自测库的 trial-balance `balanced=true, entry_count=8533, line_count=25066`，出现 `settlement_payable` 账户且四币种合计为 0；revalue 自测库 `balanced=true, entry_count=8527`，出现 `fx_revaluation_reserve`、`fx_revaluation_pnl` 账户且合计为 0。
- 以上为实际运行输出；全量规模只执行了 seed → migrate → 只读报表，未在全量库上另跑 settle/revalue/ingest（这些均由 750-check 自测在小/中规模覆盖）。

## 5. 已知未完成 / 存疑 / 实现取舍

核心契约无已知未完成项。规格未完全明确处的取舍如下（均如实记录）：

1. **`ingest` 返回的 `entries`**：规格只列字段未定义语义。本实现取“本次新生成的 ledger entry 数”（等于 `ingested`），并额外返回 `total_entries`（整库 ledger_entry 总数）。`ingested` 为新写入数，`skipped` 为已存在 event 数。
2. **trial-balance 的 accounts 列表**：只列出至少有一行 ledger_line 的 (account,currency)，不补零账户行（迁移后全量是 12 行；无任何行的合计按 `all([])` 为 balanced=true）。如判分要求固定列出六账户×币种，需要额外补零行。
3. **revalue 同汇率 no-op**：prev 规范化后等于新汇率时提前返回 `created:false, entry_id:null, pnl_usd_minor:0` 并返回实际 exposure（规格允许该值可为 0）；不写 fx_rate/fx_revaluation，也不改已有 fx_revaluation 行。这样重复提交严格不改变任何状态；其代价是若从未 revalue 过、只是传入与当日/上一日相同的已有汇率，不会生成 fx_revaluation 摘要行。汇率不同时按 upsert 更新 fx_rate 和 fx_revaluation；同日再次改汇率以当日已存汇率为 prev。
4. **确定性时间戳的具体取值**：迁移的 recorded_at = `<migration_date>T00:00:00Z`；settle 的 ledger_entry.recorded_at 与 settlement_batch.created_at = `<business_date>T00:00:00Z`；fx entry 的 recorded_at = `<rate_date>T00:00:00Z`；ingest 的 recorded_at = 事件 created_at 规范化为 UTC（`...Z`）。规格只要求确定性，未指定具体时刻。
5. **reconciliation 的多批次口径**：按规格字面“stored settlement_line rows of all batches for that acquirer+date”，对同 acquirer+date 的 settlement_line 跨 batch 求和。如果同一日期存在多个 cycle，每批都包含同一份 ledger 分组，求和会重复；自测/全量只验证了每日单 cycle。若判分希望逐批匹配或只取最新批，需要调整。
6. **退款上限**：按规格对每笔 ingest refund 检查 `0 < amount_minor <= 原始 payment 的 minor 金额`；不累计校验同一原始 payment 的多次退款总额。v2 的 refund/chargeback 历史仍照单条记录迁移，不做额外范围校验。
7. **输入宽松度**：ingest amount 除了 decimal-string 也接受 JSON int/float（统一 `Decimal(str(value))`），merchant_id 也接受可 int() 的数字字符串；payment 的可选 `currency:null` 视作未提供。比规格字面略宽松，未因此放松正数、有限、范围、未知商户等校验。
8. 未实现规格之外的内容（认证、并发控制策略、额外报表等）；无网络依赖；业务规则不读宿主时钟，未使用 host clock。
