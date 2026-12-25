# Sealed acceptance tests

Owner: `team-test` (the only role allowed to write this directory).

Sealed tests are written from the SPEC (`pentool/develop/specs/<task_id>.md`)
before implementation exists. They are the contract the implementer is judged
against and must not be changed by implementers, QA, or the dispatcher.

Rules:

- One task packet = one sealed test file `test_<task_id>_<behavior>.py`.
- Cover the happy path, error paths, and at least one boundary condition from
  the SPEC; every test needs a meaningful assertion or observable result.
- Do not mock the module under test, the screen, the tab panel, the message
  handler, or the function being fixed. Mock only external boundaries named by
  the task packet.
- The tests must FAIL for the expected behavior reason before implementation
  (RED evidence: command, exit code, failing test names, failure reason).
- Commit sealed tests as their own commit:
  `test(<task_id>): sealed <short description>`.
- Update `MANIFEST.sha256` with `python tools/check_sealed.py --write` in the
  same commit as the test files.
- A commit must not mix sealed/acceptance tests and production source.
- The manifest is verified by pre-commit (`tools/check_sealed.py --staged`) and
  CI (`--range`).

Run the gate from the repo root:

```sh
python tools/check_sealed.py --check
```
