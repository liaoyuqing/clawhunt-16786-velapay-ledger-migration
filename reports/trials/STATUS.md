# Model trial status — 2026-12-25

Rounds executed: 0 of 4 required (3 flagship + 1 light).

`reports/trials/rounds/` is intentionally absent: no model round has been run, so no round JSON is
fabricated. Two live probes (DSH headless and Claude Code CLI) failed with credential errors before
any model call; see `reports/audit/trial-attempt-dsh.log` and `reports/audit/trial-attempt-claude.log`.

`bash scripts/trial_audit.sh` therefore prints `TRIAL_AUDIT INCOMPLETE ...` and exits 3.
The protocol and exact per-round record schema are in `docs/trial-audit.md`.
