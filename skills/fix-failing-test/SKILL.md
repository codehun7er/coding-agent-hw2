---
name: fix-failing-test
description: >-
  Find and fix the cause of a failing unit test in the workspace project: run the tests, read the error,
  locate the code under test, fix the code and confirm the whole suite passes. Use when the user reports
  a failing, red or broken test, or asks to make the tests pass.
metadata:
  version: "1.0.0"
  author: codeagent
---

Adapted from the "investigate-test-failure" example of the course.

1. Run the suite first with the bash tool: `python3 -m unittest -v`, cwd `.`. Read the full error, not only the last line.
2. Open the failing test with read_file and find which function it calls and what it expects.
3. Find where that function is defined. It is often in a different module than the test name suggests; use list_files and read_file, and follow imports.
4. State one hypothesis about the cause in a sentence before editing, for example "apply_discount subtracts the percent as an absolute amount".
5. Fix the code under test with write_file. Never edit test files to make them green, never delete or skip tests, and keep the function signatures the tests use.
6. Run `python3 -m unittest -v` again after your last change. If anything still fails, go back to step 2.
7. Reply with the cause, the file you changed and the actual test result line, for example "Ran 6 tests ... OK". Do not claim success without that run.
