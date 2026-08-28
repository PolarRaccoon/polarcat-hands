# Threat model

## Protected assets

- buyer capability tokens;
- payment and order integrity;
- Ed25519 receipt signing key;
- private evidence and precise physical location;
- MQTT credentials and Home Assistant state;
- operator filesystem and service account;
- availability and one-order capacity.

Wallet signing keys are explicitly outside the server: the buyer signs with its
wallet, and the receiving wallet does not need to sign on PolarCat.

## Trust boundaries

| Boundary | Assumption |
|---|---|
| Buyer → public API | All input is hostile, including headers, bodies, retries, identifiers, and user-agent strings |
| API → facilitator | The configured facilitator is trusted only to report verification and settlement; live terms remain validated |
| Operator → local console | The local `polarhands` account is trusted to act on orders and publish evidence |
| Operator phone → LAN service | The LAN/VPN transport and strong Basic password protect mobile start/upload/completion; port 8766 is never publicly forwarded |
| API → SQLite/filesystem | State directory permissions and systemd confinement prevent unrelated users from reading or writing state |
| MQTT worker → broker | Only privacy-limited telemetry leaves through MQTT; broker credentials grant telemetry publication, not order control |
| Public proof → verifier | A valid signature proves PolarCat signed the payload, not that the physical claim is independently true |

## Implemented controls

- one hard-coded offer and a Pydantic body that rejects extra properties;
- no public uploads, arbitrary task text, credentials, code, or target location;
- x402 verification and settlement before returning an actionable order;
- transactional one-order capacity and idempotent payment identifiers;
- capability-token authorization with private/no-store responses;
- SQLite full synchronization and an outbox decoupled from payment success;
- evidence re-encoding, dimension bounds, EXIF/source metadata removal, SHA-256,
  and storage outside the public web root;
- bounded mobile uploads through a mode-0600 temporary file that is removed after
  success or failure, plus a 50-million-source-pixel limit;
- separate LAN operator authentication, no-store/no-index responses, framing
  denial, restrictive browser policy, and a non-form mutation header;
- Ed25519 receipt signatures with a separately published verification key;
- private-by-default completion and separate public-photo opt-in;
- pinned canonical URLs rather than request-controlled Host headers;
- daily rotating discovery fingerprints without raw client-address retention;
- unprivileged systemd services, no capabilities, read-only system protection, and
  restricted writable paths.

## Residual risks

- A human operator can make a false physical-world claim and sign it.
- A photograph can reveal visual location or personal information despite removed
  metadata; operator review remains necessary.
- A public transaction hash can reveal on-chain sender and receiver addresses.
- A compromised facilitator or network dependency can deny service or misreport
  settlement; blockchain confirmation remains the final payment reference.
- A stolen buyer capability reveals that order until the capability mechanism is
  rotated or a revocation feature is added.
- The current receipt key has no external transparency log or hardware-backed
  attestation.
- SQLite and local evidence rely on host security and backups.
- Plain HTTP on the trusted LAN does not encrypt the operator password or image;
  use a private VPN or private TLS when the network transport is not trusted.
- Discovery telemetry cannot reliably distinguish an autonomous agent from a
  browser, crawler, proxy, or scripted test.
- Withdrawal makes a proof unavailable at PolarCat but cannot retract copies
  already downloaded by third parties.

## Extension rule

Adding more task types is a security change, not merely a catalog change. Each task
needs a closed input schema, explicit refusal rules, price/capacity policy,
evidence contract, privacy review, operator procedure, and adversarial tests before
it can share the paid endpoint.
