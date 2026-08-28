# Changelog

All notable changes are documented here. The project is experimental and has not
yet declared a stable `1.0` interface.

## Unreleased

## 0.5.0 — 2026-08-28

- Added a separate password-protected LAN mobile operator service on port 8766.
- Added paid-order selection, marker display, start control, rear-camera/gallery
  selection, local preview, and one-tap evidence completion.
- Streamed uploads through a bounded private temporary file, removed the raw upload
  after processing, and retained EXIF-free JPEG evidence and signed receipts.
- Added Home Assistant notification links that open and highlight the relevant
  order without sending photographs through MQTT.
- Added source-pixel safety limits and cleanup of orphaned sanitized evidence when
  database completion fails.

## 0.4.1 — 2026-08-27

- Published rendered and raw Markdown guides for agent integration, discovery,
  proof verification, and controlled friend-agent testing.
- Added a machine-readable `/v1/docs` documentation index.
- Linked documentation from the homepage, service manifest, `llms.txt`, sitemap,
  OpenAPI, and x402 well-known manifest.
- Prepared the source for public collaboration under AGPL-3.0-or-later.
- Added repository CI, dependency updates, hygiene checks, structured bug and
  interoperability reports, contribution guidance, architecture, and threat model.

## 0.4.0 — 2026-08-27

- Added an operator-approved public proof ledger.
- Kept completed orders and photographs private by default.
- Added separate photograph publication and complete proof withdrawal.
- Published signed receipt, transaction, evidence digest, privacy declarations,
  and testnet/mainnet labeling without buyer capability tokens.
- Added `/.well-known/x402` as a pinned x402 resource-server manifest.
- Added proof publication events and count to MQTT/Home Assistant.

## 0.3.1 — 2026-08-27

- Corrected Home Assistant templates so numeric zero states remain visible.

## 0.3.0 — 2026-08-27

- Added a durable SQLite MQTT outbox, Home Assistant discovery, privacy-limited
  discovery signals, payment intent signals, and lifecycle notifications.

## 0.2.0 — 2026-08-27

- Added x402 v2 exact payment on Base Sepolia and Base.
- Added fixed offer validation, capacity control, idempotent payment identifiers,
  SQLite order state, local evidence sanitization, and Ed25519 receipts.

## 0.1.0 — 2026-08-27

- Published discovery-only FastAPI service, OpenAPI, `llms.txt`, offer manifest,
  health endpoint, robots file, and sitemap.
