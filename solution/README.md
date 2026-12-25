# Solutions

- `reference/solution.patch` - unified diff against `environment/` that adds `velapay/v4.py` and wires the v4 commands into `velapay/cli.py`. `verifier/grade.py` applies it with a self-contained diff applier, so no git is needed at grading time.
- `empty/` - the untouched starter tree is the empty-submission control; it contains no patch on purpose. `verifier/grade.py solution/empty` copies `environment/` and expects reward 0.

Reproduce:

```bash
python verifier/grade.py solution/reference   # REFERENCE PASS ... reward=1
python verifier/grade.py solution/empty       # EMPTY FAIL ... reward=0
```
