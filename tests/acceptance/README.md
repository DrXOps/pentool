# Acceptance tests

Owner: `team-test` (same ownership rules as `tests/sealed/`).

Acceptance tests live here when a task needs more than one test file or a
scenario-style suite. They are written from the SPEC before implementation and
must fail for the expected behavior reason first.

`tools/check_sealed.py` treats this directory like `tests/sealed/` for the
commit-mixing rule; only `tests/sealed/MANIFEST.sha256` is hashed. Do not edit
acceptance tests in an implementation commit.
