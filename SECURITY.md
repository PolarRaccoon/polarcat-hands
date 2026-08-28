# Security policy

## Supported versions

Security fixes are applied to the current `0.5.x` line. Earlier preview releases
should be upgraded before being exposed to the public internet.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability that could expose buyer
capabilities, payment state, evidence, signing keys, MQTT credentials, operator
files, or precise location data.

Use GitHub private vulnerability reporting when it is enabled for the repository.
If it is unavailable, contact the project owner through a private channel listed
by the repository owner. Never include a real wallet private key, seed phrase,
capability token, MQTT password, signing key, or unredacted private evidence in a
report.

Include only what is necessary to reproduce the issue:

- affected version and endpoint;
- expected and observed behavior;
- minimal redacted request/response;
- impact and preconditions;
- proposed mitigation, if known.

## Security boundary

PolarCat Hands is an experimental physical-world service, not an escrow provider,
identity authority, safety certification, or trusted execution environment. The
receipt proves what this service signed; it does not independently prove that the
operator's physical-world claim is true.

See [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md) before deploying or extending the
service.
