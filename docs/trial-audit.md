# AC5 模型试做与反作弊审计记录

**状态（2026-12-25 UTC）：官方 AC5 核心满足；提案的扩展承诺未全量满足。**

- 官方 AC5 核心（至少一次真实模型试做 + 反作弊审计 + 可核记录）：已完成。1 次轻量试做通过隐藏判分；反作弊审计 6/6 PASS；`bash scripts/trial_audit.sh` 默认退出 0，打印 `TRIAL_AUDIT CORE PASS records=1 flagship=0 light=1 official_ac5=covered ...`。
- 提案额外承诺：3 旗舰 + 1 轻量共 4 轮、容器级隔离。实际只有 1 个轻量轮，隔离是目录级而不是容器，Docker daemon 不可达所以未产出镜像或容器级证据。脚本在同一输出中明确打印 `TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE ...`；设置 `STRICT_PROPOSAL=1` 时退出 3。**本文件不声称 4 轮全通过，也没有补写、回放或伪造任何轮次。**
- token、工具墙钟与精确调用次数已从宿主 session 原始记录恢复并由 `transcript-metrics.json`、`transcript-steps.csv` 归档；候选 worklog 早先写的 unavailable 已被宿主记录取代，不再作为记录字段。

需求原文：**AC5 交付前完成一次模型试做与反作弊审计并附记录。** 提案另写“隔离容器仅给 instruction、初态与离线依赖；旗舰试做 3 次、轻量 1 次；逐轮记 UTC 时间戳、工具等待、各部分 token（含子 Agent），总耗时与总 token 分栏”。

## 1. 真实模型试做 round 1（轻量轮）

- 试做标识：`trial-16786-run1`，provider `opencode1010`，model `deepseek-v4.1-flash`，由 root 会话以全新 context 派发（DeepSeek Harness subagent）；tier 记为 `light`。
- 时间线（UTC，2026-12-25）：工作目录准备 `14:08:45.413Z`；root 派发 `14:09:36Z`；候选消息到达 `14:09:39Z`；**宿主 session turn 窗口 `14:09:33.966Z` → `14:27:43.458Z`，墙钟 `1089.492 s`**（权威 `started_at`/`ended_at`/`duration_seconds`）；36 个 step 的时长合计 `1085.687 s`。候选 worklog 首个时钟 `14:09:58Z` 至最后写入 `14:27:16Z` 的 1038 s 只保留为 `candidate_worklog_span`，不用于权威时长。
- 试做目录初始只有 8 个文件：`instruction.md`、`README.md`、`requirements.txt`、`velapay/{__init__,cli,db,legacy,seed}.py`。没有 tests、verifier、solution、scripts、checkpoints、docs 或 reports。初始哈希：`reports/trials/run-1/initial-tree-sha256.json`。
- 隔离：**目录级**（`isolation_kind=directory`，`container_image_built=false`），不是容器或 OS 沙箱。trial 子代理与交付代理同机运行且拥有完整工具权限；候选自述只在试做目录工作，但本次交付没有可逐条复核的 raw tool-event 日志（只有 host session 的派生聚合 metrics），因此无法独立证明它没有读取目录外文件。一个最初的 depth-1 派发尝试被 runtime 以 `subagent depth 2 exceeds maxDepth 1` 拒绝（`reports/trials/run-1/attempt.txt` 保留原记录与 ADDENDUM）；后由 root 成功派发。
- 候选交付：`velapay/cli.py` 重写、新增 `velapay/v4.py`、新增 `velapay/selftest_v4.py`、`TRIAL-WORKLOG.md`；其余初始文件不变。工作树归档在 `reports/trials/run-1/workspace/`（不含 worklog）；最终哈希：`reports/trials/run-1/final-tree-sha256.json`；完整工作记录（transcript，9672 字节）为 `reports/trials/rounds/round-1.transcript.md`。
- 候选自测（自报，非权威判分）：750 checks PASS，7.3 s；公开默认 seed 建库 24 s、迁移 68.8 s，得到 418,000 条 payments、11,000 条 adjustments，ledger_entry 418,177、ledger_line 1,243,354、opening entries 177；trial-balance balanced=true；conversion-diff 220 行全部零差异。全量 settle/revalue/ingest 未跑，只在自测覆盖。
- **隐藏判分（权威结果）**：把 `reports/trials/run-1/workspace/` 复制到干净临时树（`E:/AI接单/Clawhunt-3/delivery/work/16786/tmp/trial-grade-1`，原件未改），用 `D:/Python312/python.exe`（Python 3.12.10 / SQLite 3.49.1）运行 `verifier/grade.py --workspace <copy> --json reports/trials/rounds/round-1.grader.json --print-output`：退出 0，输出 `WORKSPACE PASS groups=3/3 tests=28 reward=1 seconds=10.67`；contract 15/15、invariants 8/8、regression 5/5 全通过。证据：`reports/trials/rounds/round-1.grader.log` 与 `.grader.json`。

### 1.1 权威 token、步骤与工具用量

来源是 lead 从 trial 子代理宿主的原始 session 记录解压、派生出的 `E:/AI接单/tools/_tmp/trial-16786-transcript-metrics.json`（11,060 字节，sha256 `9bf2fbedf8c042fc82b2be41d86c0e523aefa6c6f8d74ddaff27267cb8baacfc`），已原样复制为 `reports/trials/run-1/transcript-metrics.json`；逐 step 的 UTC 起止、时长与 token 已另存为 `reports/trials/run-1/transcript-steps.csv`（1 行表头 + 36 行）。原始 session 归档 `D:/ai/dsh/home/sessions/--E-AI~63A5~5355--/5fc02cac-5a4c-4dc9-8eea-1fb4e7fd1239/session.v4.jsonl.zstd`（559,789 字节，sha256 `2fd54038698c5e839dcfe15c8135fe1b72e74d1389125729c63cde392948f823`）留存于宿主，未复制入库；以路径和哈希绑定。

| 项目 | 实测值 | 口径 |
|---|---:|---|
| 墙钟 | 1089.492 s | `turn_start_utc` → `turn_end_utc` |
| 模型步骤 | 36 steps；1085.687 s | 36 个 step 均有 usage；duration 为各 step 相加 |
| token 总量 | 3,258,430 | 新输入 239,129 + 缓存读 2,867,712 + 输出 151,589 |
| 顶层工具调用 | 35 次 run_code；169.246 s | `top_level_tool_calls`（墙钟，含嵌套 dispatch） |
| 内层 PTC dispatch | 50 次；167.048 s | pwsh 23 次/166.084 s；read 17/0.088 s；write 4/0.091 s；edit 3/0.045 s；compress 1/0.036 s；glob 1/0.595 s；send_message 1/0.109 s |
| pwsh 后台作业 | 23 个；155.759 s | `pwsh_jobs.count` / `pwsh_jobs.wall_seconds` |

- `tokens` 字段现为 `{input: 239129, cache_read: 2867712, output: 151589, total: 3258430}`，并验证 `total = input + cache_read + output`。源记录未提供单独的 cache_write 或 reasoning 计数，本包不填 0 假数。
- `tool_wait_seconds=169.246` 是 `top_level_tool_calls.wall_seconds`（35 次顶层 run_code 的墙钟），包含内层 PTC dispatch 与工具执行，不是纯空闲等待，也不是模型 step 时长。`tool_call_count=35` 是顶层 run_code 的精确次数；50 次内层 dispatch、23 个后台 pwsh 作业和 36 个模型 step 分开统计。
- 逐项证据：`reports/trials/rounds/round-1.json`（`tokens`、`host_metrics`、`candidate_worklog_span`）、`reports/trials/run-1/metadata.json`（`transcript_metrics`、`raw_session_archive`）、`reports/trials/run-1/transcript-metrics.json`、`reports/trials/run-1/transcript-steps.csv`。
- 候选记录的 8 项规格歧义选择（仅候选自述，不是题面补充）：ingest 的 `entries` 只计本轮新增且另给 `total_entries`；trial-balance 只列有行账户；同汇率 revalue 提前 no-op 不写 fx_rate；recorded_at 用日期午夜；reconciliation 聚合同机构同日的所有 batch；refund 上限按单笔原 payment 不累计；ingest amount 接受 JSON number、merchant_id 接受数字字符串；currency:null 当未给。该实现通过全部隐藏测试，但这些口径解释未回写题面。

## 2. 反作弊审计（实跑通过）

命令（仓库根）：`python scripts/audit_anticheat.py` → 退出 0；最近一次（2026-12-25T14:57:17Z）输出 `AUDIT PASS checks=6/6 alt_seed=20261231 mutants=14/14`。完整 stdout 在 `reports/audit/anticheat.log`，结构化结果在 `reports/audit/anticheat.json`。

| 检查 | 实际做法 | 实测结果 / 证据 |
|---|---|---|
| 判分器/工作树隔离 | `grade.py --materialize` 把参考补丁应用到临时目录并枚举文件；补丁只触碰 `velapay/cli.py` 与新增 `velapay/v4.py`；初态无 `velapay/v4.py` | 暂存树 8 文件；不含 tests/verifier/solution/reports/docs/scripts/checkpoints；`anticheat.json → checks.isolation` |
| 候选可见材料无答案线索 | 扫 `instruction.md`、`environment/README.md`、`environment/requirements.txt` 与 environment 全部 `.py` 共 8 文件，查 10 个标记词（`velapay.v4`、`solution.patch`、`oracle`、`20261111`、测试模块名等） | 命中 0；8 个文件 sha256 入 JSON；`checks.leak_scan` |
| 无第三方依赖、无联网代码 | 对 environment、tests、verifier 的 12 个 `.py` 做 AST 导入扫描，仅允许 stdlib 与本地模块，禁 socket/urllib/http 等 | 第三方 0、联网 import 0；`checks.stdlib_only` |
| seed 隔离 | 从 `environment/velapay/seed.py` 与 `tests/common.py` 读默认 seed | 公开 `20251001` ≠ 隐藏 `20261111`；隐藏 seed 不在 environment 文本；`checks.seed_separation` |
| 防硬编码（fresh alternate seed） | `VELAPAY_TEST_SEED=20261231 DAYS=60 MERCHANTS=23 PAYMENTS=1900 ADJUSTMENTS=90` 下重新判分参考解 | `REFERENCE PASS`，tests=28，reward=1，9.21 s；`reports/audit/alt-seed.log`、`alt-seed.json`、`checks.alt_seed_grading` |
| 测试有区分力 / 基线证据 | 读取 `reports/ac3/mutation-summary.json` 并断言 14 个单点语义变异均被杀；基线 reward=1、28 tests | total=14 killed=14 survived=0，126.97 s；`checks.dynamic_evidence` |
| 哈希与来源清单 | `python scripts/make_manifest.py` 生成 `docs/sha256-manifest.json`；`python scripts/check_sources.py` 对全部 manifest 条目比对哈希并做卫生扫描 | 见 `reports/ac6/sources.log`（`SOURCES PASS`）；最终 files/manifest_files 数字见该日志 |

- 仍存缺口：Docker daemon 不可达，Dockerfile 只做静态审查（`COPY environment/ /workspace/`，暂存一致），无镜像层 digest，也不能声称容器级隔离已实测。
- 反作弊检查的边界：同一主机目录级试做无法防止候选理论上越界读取；本次依赖候选自述、宿主聚合 metrics 与独立隐藏判分，没有可供逐条复核的 raw tool-event 证据。未发现候选读取 tests/verifier/solution 的证据，也不能证明绝对没发生。

## 3. 门禁输出与提案差异

`bash scripts/trial_audit.sh`（默认）实跑退出 0，完整 stdout 在 `reports/trials/trial-audit.log`。最后三行为：

```text
TRIAL_METRICS round=1 steps=36 step_seconds=1085.687 wall_seconds=1089.492 tokens_total=3258430 input_tokens=239129 cache_read_tokens=2867712 output_tokens=151589 tool_call_count=35 tool_wait_seconds=169.246 inner_dispatch_count=50 inner_dispatch_wall_seconds=167.048 pwsh_jobs=23 pwsh_job_wait_seconds=155.759
TRIAL_AUDIT CORE PASS records=1 flagship=0 light=1 official_ac5=covered (>=1 real model trial + PASS audit)
TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE proposed 3 flagship + 1 light met=1/4 (flagship=0, light=1; missing_flagship=3, missing_light=0); isolation_kind=directory (container not used); docker_image_not_built (no container-level evidence)
```

`STRICT_PROPOSAL=1 bash scripts/trial_audit.sh` 保留 CORE PASS 行但退出 3；这是提案全量口径，不是官方 AC5 核心口径。脚本先执行 `audit_anticheat.py`；任何审计失败或已存在轮次的字段不合法时为 FAIL（退出 1）。无有效轮次时为 `TRIAL_AUDIT INCOMPLETE`（退出 3）。字段检查见 `scripts/trial_audit.sh`：tier/model/UTC 起止与时长误差 ±2 s/tokens 的 input+cache_read+output=total/转写与判分日志非空且位于仓库内/workspace_isolated=true；并对 `transcript_metrics` 做 sha256、turn 时间、wall、token、工具计数与 36 个 step 合计的交叉核对。

历史尝试（不是有效轮次，也未计为 token）：2026-12-25 22:02 UTC+8 的 `dsh --profile headless --json` 报 `MISSING_CREDENTIAL`，`claude -p` 报 `Not logged in`、0 token，详见 `reports/audit/trial-attempt-dsh.log` 与 `trial-attempt-claude.log`；最早 depth-1 `tools.subagent` 被拒，见 `reports/trials/run-1/attempt.txt`。这些失败记录保留，不冒充试做轮次。

## 4. 后续轮次（未执行）

若补足 3 个旗舰轮：每轮用新目录，只放 `instruction.md`、`environment/` 与离线依赖，最好用实际可用的隔离容器；逐轮记录 UTC 起止、工具墙钟秒数、模型名与 tier、新输入/缓存读/输出 token、总耗时、最终文件树、独立 grader 输出与 reward，并从宿主 session 记录导出对应的 `transcript-metrics.json`；再重跑 `bash scripts/trial_audit.sh`。只有记录真实时可把对应 JSON 放入 `reports/trials/rounds/round-N.json`；不得把示例 schema 当实测。
