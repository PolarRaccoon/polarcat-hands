## Purpose

Describe the problem and the smallest change that solves it.

## External behavior

- API/x402/receipt/proof/telemetry changes:
- Persistent-state or migration changes:
- New data stored or published:
- Rollback behavior:

## Safety and privacy

- [ ] The fixed-task input boundary remains closed, or the security implications are documented.
- [ ] No secret, buyer capability, private evidence, database, key, or precise location is included.
- [ ] Completion remains private by default.
- [ ] Public photographs still require separate explicit operator approval.

## Validation

- [ ] `python scripts/repository_check.py`
- [ ] `python -m compileall -q app scripts tests`
- [ ] `python -m pytest -q`
