---
name: write-unit-tests
description: >-
  Add unittest tests for an existing function or class in the workspace project: cover the normal case, edge
  cases and errors, run the suite and report the result. Use when the user asks to add, write or extend tests.
metadata:
  version: "1.0.0"
  author: codeagent-market
---

1. Read the code under test and list its behaviours: normal inputs, boundaries, errors it raises.
2. Find the existing test module for it, or create `test_<module>.py` next to the module.
3. Write one test method per behaviour with a name that states it, using `unittest.TestCase`.
4. Do not change the code under test. If a test exposes a bug, report it instead of fixing it.
5. Run `python3 -m unittest -v` with the bash tool and quote the result line in your answer.
