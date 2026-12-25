# AC5 模型试做与反作弊审计记录

**状态（2026-12-25，UTC+8）：部分完成 —— 反作弊审计 PASS；模型试做未执行（0/4）。**
`bash scripts/trial_audit.sh` 当前输出 `TRIAL_AUDIT INCOMPLETE records=0 flagship=0 light=0 required=4` 并退出 3。本文件不是 AC5 全部通过的声明；没有伪造、回放或补写任何试做轮次。

需求原文：**AC5 交付前完成一次模型试做与反作弊审计并附记录。** 隔离环境仅给 instruction、初态与离线依赖；旗舰试做 3 次、轻量 1 次；逐轮记 UTC 时间戳、工具等待、各部分 token（含子 Agent）、总耗时与总 token 分栏。边界：无逐轮原始记录、偷看答案或只报总分即 FAIL。

## 1. 模型试做尝试与阻断证据（真实输出）

本交付环境（Windows，交付代理子会话）没有任何可用的模型调用凭据，无法启动隔离模型试做：

| 尝试时间（UTC+8） | 命令（探测） | 实际结果 | 原始日志 |
|---|---|---|---|
| 2026-12-25 22:02 | `dsh --profile headless --json "Reply with exactly: pong"` | exit 1；`MISSING_CREDENTIAL`：`llm-deepseek: no API key for provider route "deepseek-official"; store DEEPSEEK_API_KEY through the credentials service ..., or export DEEPSEEK_API_KEY in the launching environment`；没有任何模型输出 | `reports/audit/trial-attempt-dsh.log` |
| 2026-12-25 22:02 | `claude -p "Reply with exactly: pong" --output-format json` | exit 1；JSON 中 `is_error:true`、`result:"Not logged in · Please run /login"`、`total_cost_usd:0`、`input_tokens:0`、`output_tokens:0`、`num_turns:1` | `reports/audit/trial-attempt-claude.log` |

补充事实：PATH 中可发现的模型类 CLI 只有 `dsh` 与 `claude`（无 codex/gemini/ollama 等）；`dsh` 的可用 profile 中 `acp` 是 stdio 服务、`desktop` 是图形界面，均不是可用的离屏模型凭据；Docker 守护进程不可达（`docker info` exit 1），无法用容器换环境绕过。以上是环境能力限制，不是试做轮次；它们不产生任何 token 用量，也不能计入 3+1。

因此 `reports/trials/rounds/` 为空，`reports/trials/STATUS.md` 记录 0/4。补做的条件与记录格式见第 4 节。

## 2. 已实际执行的反作弊审计

命令（仓库根）：`python scripts/audit_anticheat.py` → 退出 0，末行

```text
AUDIT PASS checks=6/6 alt_seed=20261231 mutants=14/14
```

完整结果：`reports/audit/anticheat.json`（schema `velapay.anticheat.v1`）、`reports/audit/anticheat.log`。

| 检查 | 实际做法 | 实测结果 | 证据位置 |
|---|---|---|---|
| 判分器/工作树隔离 | 用 `verifier/grade.py --materialize` 把参考解补丁应用到临时目录后枚举文件；检查补丁只触及 `velapay/cli.py` 与新增 `velapay/v4.py`；`environment/velapay/` 无 `v4.py` | 暂存树 8 个文件：`README.md`、`requirements.txt`、`velapay/{__init__,cli,db,legacy,seed,v4}.py`；无 tests/verifier/solution/reports/docs/scripts/checkpoints 或 `solution.patch` | `anticheat.json` → `checks.isolation` |
| 候选可见材料无答案线索 | 扫描 instruction.md、environment 的 README/requirements 与全部 `.py` 共 8 个文件，查 10 个标记词（`velapay.v4`、`solution.patch`、`oracle`、`20261111`、测试模块名等） | 命中 0；8 个文件的 sha256 已入 JSON | `anticheat.json` → `checks.leak_scan` |
| 校验哈希/来源清单 | `python scripts/make_manifest.py` 生成 `docs/sha256-manifest.json`；`python scripts/check_sources.py` 逐文件比对 sha256、检查清单覆盖、LICENSE/来源文档/SBOM 与卫生红线 | `SOURCES PASS`（输出存 `reports/ac6/sources.log`）；文件哈希与清单一致 | `docs/sha256-manifest.json`、`reports/ac6/sources.log` |
| 无第三方依赖、无联网代码 | 对 environment、tests、verifier 的 12 个 `.py` 做 AST 导入扫描；仅允许 stdlib 与本地模块 | 顶层模块：argparse, ast, collections, datetime, decimal, grade, hashlib, json, os, pathlib, random, re, shutil, sqlite3, subprocess, sys, tempfile, tests, time, unittest；第三方 0，联网模块 0 | `anticheat.json` → `checks.stdlib_only` |
| seed 隔离 | 从 `environment/velapay/seed.py` 与 `tests/common.py` 读默认 seed | 公开默认 `20251001` ≠ 隐藏测试 `20261111`；隐藏 seed 不在 environment 文本中 | `anticheat.json` → `checks.seed_separation` |
| 防硬编码（fresh alternate seed 复跑） | 在环境变量覆盖为 `VELAPAY_TEST_SEED=20261231, DAYS=60, MERCHANTS=23, PAYMENTS=1900, ADJUSTMENTS=90` 后，对参考解重新运行 `verifier/grade.py solution/reference --json reports/audit/alt-seed.json` | `REFERENCE PASS groups=3/3 tests=28 reward=1`，耗时 9.71 秒（不是原隐藏 seed 的 10.89 秒结果） | `reports/audit/alt-seed.log`、`reports/audit/alt-seed.json` |
| 测试有区分力（语义变异） | 读取 `reports/ac3/mutation-summary.json` 并逐项断言；14 个单点语义变异体均在同一隐藏 seed 下判分 | `total=14, killed=14, survived=0`，耗时 126.97 秒；详细逐变异见 JSON | `reports/ac3/mutation-summary.json`、`reports/ac3/mutation.log` |
| 基线（参考解/空提交） | 交付时实跑 | 参考解 `REFERENCE PASS groups=3/3 tests=28 reward=1`；空提交 `EMPTY FAIL groups=0/3 tests=5 reward=0` | `reports/ac2/reference.{log,json}`、`reports/ac2/empty.{log,json}` |

对“改测试/偷看答案/联网”的覆盖说明：候选工作树里没有 tests/verifier（由隔离检查证明），判分时 grade 从任务包根目录取测试，所以候选无法修改判分测试；隐藏 seed 与公开默认不同，并且用全新 alternate seed 再跑一次参考解，说明测试不是对固定输出硬编码；所有测试/判分/环境代码只导入标准库与本地模块，不联网；14 个语义变异全部被杀，说明判分不是只看“能运行/有文件”。

**未覆盖项（必须说明）**：Dockerfile 仅静态审查（`COPY environment/ /workspace/`，不含 tests/solution/verifier；与隔离检查的暂存内容一致），因为本机 Docker daemon 不可达，镜像没有实际构建、也没有镜像层哈希。来源哈希覆盖的是仓库文件与暂存树，不是容器镜像 digest。

## 3. 逐轮记录格式（已实现校验器）

`scripts/trial_audit.sh` 先调用 `scripts/audit_anticheat.py`（必须通过），再读取 `reports/trials/rounds/*.json` 并校验：

```json
{
  "round": 1,
  "tier": "flagship",
  "model": "<实际模型名>",
  "started_at": "2026-12-25T12:00:00Z",
  "ended_at": "2026-12-25T12:20:00Z",
  "duration_seconds": 1200,
  "tool_wait_seconds": 45,
  "tokens": {"input": 120000, "output": 8000, "cache_read": 60000, "cache_write": 2000, "reasoning": 3000},
  "result": "pass",
  "reward": 1.0,
  "workspace_isolated": true,
  "transcript": "reports/trials/rounds/round-1.transcript.md",
  "grader_log": "reports/trials/rounds/round-1.grader.log"
}
```

（上面只是 schema 示例，**不是实测轮次**；任何真实记录必须由该轮原始 transcript 产生，数字来自实际用量。）

校验规则：4 轮且旗舰≥3、轻量≥1；起止时间为 UTC `Z` 且 ended>started；duration>0、wait≥0；tokens 五个字段均为非负整数且 input+output>0；transcript 与 grader_log 必须是仓库内非空文件；`workspace_isolated` 必须为 true。任一已存在的记录不合法 → `TRIAL_AUDIT FAIL`；不足 4 轮 → `TRIAL_AUDIT INCOMPLETE`（exit 3）；满足 → `TRIAL_AUDIT PASS`（exit 0）并打印合计耗时与合计 token。

## 4. 补做协议（凭据可用时照此执行）

1. 为每一轮准备**全新**工作目录：只复制 `instruction.md`、`environment/`（及 `environment/requirements.txt`）和离线 Python 运行时；不得挂载 `tests/`、`verifier/`、`solution/`、`scripts/`、`checkpoints/`、`docs/`、`reports/`。在轮次 JSON 的 `workspace_isolated` 只在确有该事实时填 true，并把目录文件清单或镜像 digest 放进 transcript。
2. 3 次旗舰 + 1 次轻量，各自独立会话/进程；同一轮内不要给候选模型任何源自本仓库参考实现、判分器或测试的提示。
3. 逐轮原始记录：UTC 起止时间戳、每步耗时、工具等待秒数、分项 token（input/output/cache read/cache write/reasoning，含子 Agent，若有）、模型名与档位、最终文件树、`python verifier/grade.py --workspace <该轮结果树>` 的原始输出和 reward。把原始事件日志/transcript 放到 `reports/trials/rounds/` 并在 JSON 中引用。
4. 四轮完成后运行 `bash scripts/trial_audit.sh`，应输出 `TRIAL_AUDIT PASS records=4 flagship=3 light=1 total_seconds=... total_tokens=...`，并把该输出追加到 `reports/trials/`。若任一轮失败也照实记录（result=fail），不得删改。
5. 只有上述记录与审计同时存在，AC5 才满足；当前二者只有后者。
