# VelaPay starter workspace (v2)

Python 3.12 standard library only. No build step, no third-party packages, no network.

```text
python -m velapay.cli init --db /tmp/velapay-v2.db
python -m velapay.seed --db /tmp/velapay-v2.db --seed 20251001 --days 90 --merchants 220 --payments 407000 --adjustments 11000
python -m velapay.cli report daily --db /tmp/velapay-v2.db --date 2025-10-05
```

Use your own writable directory instead of the example path. `python -m velapay.seed --help` lists all generator flags. The default seed produces about 418,000 transaction rows in roughly 40 seconds and a database of about 80 MB; pass smaller numbers while iterating.

The v2 modules are `db.py` (schema), `seed.py` (synthetic data), `legacy.py` (commands) and `cli.py` (argument parsing). v4 code should live beside them and be wired into the same CLI.
