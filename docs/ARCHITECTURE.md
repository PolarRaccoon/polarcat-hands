# Architecture

PolarCat Hands separates public payment handling, private operator actions, proof
publication, and Home Assistant telemetry so a failure in one path does not grant
authority in another.

```mermaid
flowchart TD
    A[Buyer agent] -->|Discovery and HTTP 402| B[FastAPI resource server]
    B <-->|Verify and settle| C[x402 facilitator]
    B --> D[(SQLite state and outbox)]
    E[Local human operator] -->|CLI or LAN mobile UI| D
    E -->|Sanitized JPEG| F[Private evidence directory]
    B -->|Protected or opted-in evidence| F
    G[MQTT worker] --> D
    G -->|Privacy-limited state and events| H[Home Assistant]
```

## Components

| Component | Authority |
|---|---|
| FastAPI application | Validates the fixed request, enforces x402, returns private order capabilities, and serves discovery/proofs |
| x402 facilitator | Verifies and settles the payment; never receives PolarCat's receipt signing key |
| SQLite store | Holds order state, settlement results, telemetry outbox, discovery aggregates, and proof publication state |
| Operator CLI | Local path for all lifecycle and proof-publication commands |
| LAN mobile operator | Password-protected port 8766 UI for start, bounded photo upload, and completion only |
| Evidence directory | Stores re-encoded EXIF-free JPEGs outside the public web root |
| Receipt signer | Holds the local Ed25519 private key and signs canonical completion payloads |
| MQTT worker | Publishes privacy-limited outbox events and aggregate state; cannot control orders |

## Purchase transaction

```mermaid
sequenceDiagram
    participant A as Buyer agent
    participant S as PolarCat
    participant F as Facilitator
    A->>S: POST fixed order body
    S-->>A: 402 payment requirements
    A->>S: Same body plus signed payment
    S->>F: Verify
    F-->>S: Valid payer authorization
    S->>S: Create provisional idempotent order
    S->>F: Settle
    F-->>S: Settlement transaction
    S->>S: Mark order queued
    S-->>A: Order, capability, payment response
```

The successful order body is withheld until settlement completes. Payment
identifiers bind retries to the complete signed payload, preventing the identifier
alone from recovering an order capability.

## Completion and publication

The local CLI or LAN mobile operator re-encodes evidence, strips source metadata,
calculates its SHA-256, constructs the completion payload, and signs it with
Ed25519. The mobile service deletes the raw upload after processing. Completion
updates the buyer's private order but creates no public proof.

Public proof state is a separate SQLite record. `publish-proof` exposes receipt and
metadata; `--publish-photo` separately exposes the sanitized JPEG. Withdrawal
deletes only the publication record, not the buyer's order or evidence.

## Persistence

The default state root is `/var/lib/polarcat-hands`. Back up the SQLite database,
WAL files, evidence directory, receipt signing key, and the separately configured
capability secret as one recovery set. Restoring only part of that set can preserve
orders while invalidating receipt identity or buyer access.
