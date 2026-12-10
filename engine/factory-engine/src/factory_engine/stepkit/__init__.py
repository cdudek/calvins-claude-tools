"""Step modules over the kept 1.x code. One module per step folder in `steps/`.

A step module has `run(doc, kit)`, `evaluate(doc, kit)` and `prepare(doc, kit)` as the step needs
them, or `native(call, env)` for a step that starts agents itself. The `run.py` and `eval.py`
files in a step folder are shims (`entry.main`), so the logic is typed and unit-tested here.
"""
