<!-- Thanks for the contribution. A few prompts so the review is fast. -->

## Summary

<!-- One or two sentences -- what changes, and why. -->

## Why

<!-- Concrete use case. If this fixes an issue, link it (`Closes #123`). -->

## Changes

<!-- Bullet list of behaviour changes a user would notice. Include any
     new public API, new docs, new dependencies, etc. -->

-

## Tests

<!-- What did you add / change in `tests/`? Did you run the suite under
     MicroPython locally (or rely on CI)? Any flaky-test caveats? -->

-

## Checklist

- [ ] `ruff check .` clean
- [ ] `python run_tests.py` green on CPython
- [ ] Tests added / updated for the new behaviour
- [ ] `CHANGELOG.md` updated under `## [Unreleased]`
- [ ] Docs updated (`docs/` or `README.md`) if user-facing behaviour changed
- [ ] No new runtime dependencies (dev deps OK in `pyproject.toml`)
- [ ] Builds and runs under MicroPython 1.21+ (or call out the constraint)
