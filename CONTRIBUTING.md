# Contributing

PolarCat Hands deliberately keeps a narrow safety boundary. Contributions should
improve interoperability, verification, privacy, operational reliability, or
documentation without silently broadening what an agent can ask a human to do.

## Development setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m compileall -q app scripts tests
```

The test suite uses a fake facilitator and transfers no blockchain funds.

## Pull requests

Keep changes focused and include tests for externally observable behavior. In the
description, state:

- what problem the change solves;
- whether public API, x402 terms, receipts, proofs, telemetry, or persistent state
  change;
- migration and rollback behavior;
- new data stored or published;
- tests performed.

Do not commit `.env` files, access tokens, wallet secrets, MQTT credentials,
databases, evidence, receipt signing keys, buyer artifacts, or production logs.

## Compatibility rules

- Treat the live HTTP 402 challenge as the payment source of truth.
- Preserve payment-identifier idempotency and settlement-before-response behavior.
- Existing SQLite state, receipt keys, and buyer capabilities must survive an
  ordinary upgrade.
- Completion must remain private by default.
- Public photographs must require a separate explicit operator action.
- Do not claim A2A, escrow, attestation, identity, or trusted execution unless the
  corresponding protocol and verification behavior are implemented.
- Do not add arbitrary agent instructions or public uploads to the fixed canary
  endpoint.

Use the interoperability issue template for results from another agent or x402
client. Those reports are as valuable as code changes.

By contributing, you agree that your contribution is licensed under
AGPL-3.0-or-later.
