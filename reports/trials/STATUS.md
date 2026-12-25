# Model trial status — 2026-12-25

Official AC5 core: **covered** — one real light trial plus a PASS anti-cheat audit, with records.

- Trial: `trial-16786-run1`, provider `opencode1010`, model `deepseek-v4.1-flash`, tier `light`,
  UTC 2026-12-25 14:09:33.966Z–14:27:43.458Z, host wall 1089.492 s, 36 steps (1085.687 s),
  3,258,430 tokens (new input 239,129 + cache read 2,867,712 + output 151,589);
  hidden grading `WORKSPACE PASS groups=3/3 tests=28 reward=1`.
- Host session tools: 35 top-level run_code calls / 169.246 s; 50 inner PTC dispatches / 167.048 s;
  23 background pwsh jobs / 155.759 s. The earlier worklog clock span (1038 s) is kept only as `candidate_worklog_span`.
- Gate: `TRIAL_METRICS ...`, then `TRIAL_AUDIT CORE PASS records=1 flagship=0 light=1 official_ac5=covered ...` (exit 0),
  followed by `TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE ...`.
- Proposal extras: 3 flagship + 1 light requested, only 1 light executed; isolation was directory-level, not a container;
  Docker daemon was unavailable and no image was built. Token, tool wall and exact call counts are now measured from the host session record.
- Records: `reports/trials/rounds/round-1.json`, `round-1.transcript.md`, `round-1.grader.log`,
  `reports/trials/run-1/` (including `transcript-metrics.json`, `transcript-steps.csv`, `metadata.json`) and `docs/trial-audit.md`.
- Earlier probes failed with credential errors before any model call; their logs are kept. They are not rounds.

Proposal-level full target (4 rounds / container) is NOT met; see `docs/trial-audit.md`.
