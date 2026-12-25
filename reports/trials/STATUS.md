# Model trial status — 2026-12-25

Official AC5 core: **covered** — one real light trial plus a PASS anti-cheat audit, with records.

- Trial: `trial-16786-run1`, provider `opencode1010`, model `deepseek-v4.1-flash`, tier `light`,
  UTC 2026-12-25 14:09:58Z–14:27:16Z (1038 s); hidden grading `WORKSPACE PASS groups=3/3 tests=28 reward=1`.
- Gate: `TRIAL_AUDIT CORE PASS records=1 flagship=0 light=1 official_ac5=covered ...` (exit 0), followed by
  `TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE ...`.
- Proposal extras: 3 flagship + 1 light requested, only 1 light executed; tokens, tool wait and exact call count
  are unavailable from the host; isolation was directory-level, not a container.
- Records: `reports/trials/rounds/round-1.json`, `round-1.transcript.md`, `round-1.grader.log`,
  `reports/trials/run-1/` and `docs/trial-audit.md`.
- Earlier probes failed with credential errors before any model call; their logs are kept. They are not rounds.

Proposal-level full target (4 rounds / container / token columns) is NOT met; see `docs/trial-audit.md`.
