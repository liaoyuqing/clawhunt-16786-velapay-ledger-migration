# Third-party components, origins and licences

The delivered repository vendors no third-party source code, dataset, model, font or image. Files under
`environment/`, `tests/`, `verifier/`, `solution/`, `scripts/`, `checkpoints/` and `docs/` are original
work written for order 16786 by AlpineForge. No file was copied from an existing project. Synthetic
data is produced at runtime by `environment/velapay/seed.py` (fixed seed, fully deterministic).

## Runtime and build inputs (not vendored)

| Component | Origin / availability | Version in measured runs | Licence | Role |
|---|---|---|---|---|
| CPython interpreter | host interpreter; also `python:3.12-slim` image | host 3.11.9 (measured); image tag 3.12 | PSF-2.0 | runs CLI, grader, tests |
| SQLite (via stdlib `sqlite3`) | Python standard library | SQLite 3.45.1 (measured on host) | public domain | embedded database |
| `python:3.12-slim` | official Docker base image (declared in Dockerfile) | tag 3.12-slim | PSF-2.0 plus Debian components | solver container base |

The base image was not pulled or built during delivery because the local Docker daemon was unreachable
(probe exit 1). The Dockerfile is a two-line build over the same offline sources; the measured runs use
the host CPython 3.11.9. No package is installed from PyPI: `environment/requirements.txt` contains only
comments, and every import in shipped code is from the standard library (see `reports/audit/anticheat.json`).

## Test and analysis tooling

| Tool | Origin | Licence | Role |
|---|---|---|---|
| `unittest` | Python standard library | PSF-2.0 | runs the 28 acceptance tests |
| `scripts/mutate.py` | original code in this repository | Apache-2.0 | single-point mutation campaign runner |

The bid named pytest and mutmut as candidate tooling. The final package deliberately uses neither:
tests are stdlib `unittest` modules and the mutation runner is in-repo. No deliverable format or acceptance
criterion depends on pytest or mutmut, and no lockfile or vendored copy of them exists.

## Licence texts

The Apache License 2.0 text in `LICENSE` was obtained unmodified from the Apache Software Foundation
(`www.apache.org/licenses/LICENSE-2.0.txt`) and has not been edited.
