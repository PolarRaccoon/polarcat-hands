# PolarCat Hands

PolarCat Hands is a small, agent-readable service that sells one tightly bounded
physical-world task: a human operator places a server-generated marker at a private
test site in Schleswig, Germany, and returns sanitized photographic evidence plus a
signed completion receipt.

Version 0.5.0 adds a password-protected LAN mobile operator for camera/gallery
evidence upload and order completion. It builds on the public integration,
discovery, proof, and friend-agent testing guides, operator-approved proof ledger,
`/.well-known/x402` capability manifest, x402 v2 `exact` payment, signed evidence,
SQLite outbox, and Home Assistant telemetry flow. Proofs remain private after
completion until the operator publishes one, and a photograph needs a second
explicit opt-in. The server needs only a public receiving address; it never holds
a wallet private key.

## Public reference deployment

The experimental reference service is live at
[hands.polarcat.org](https://hands.polarcat.org). It currently uses Base Sepolia
test USDC; the live `/v1/offers` response is authoritative for payment mode,
network, price, and availability.

The first complete public canary is available as a metadata-only proof:

- [human-readable proof ledger](https://hands.polarcat.org/proofs)
- [signed public proof](https://hands.polarcat.org/v1/proofs/ord_df1e175e9ee44da5a910db4235a45393)
- [receipt verification key](https://hands.polarcat.org/v1/receipt-key)

The photograph remains private. The public record exposes a testnet transaction,
receipt, marker nonce, and evidence hash; it is an interoperability demonstration,
not an identity, escrow, safety, or trusted-execution claim.

## Interfaces

| Endpoint | Purpose | Access |
|---|---|---|
| `GET /v1/service` | Machine-readable service manifest | Public |
| `GET /v1/offers` | Fixed offer, price, network, and exact order body | Public |
| `GET /.well-known/x402` | Self-published x402 resource-server manifest | Public |
| `GET /guide` | Human-readable documentation index | Public |
| `GET /guide/{slug}` | Rendered integration, discovery, proof, or testing guide | Public |
| `GET /guide/{slug}/raw` | Canonical Markdown guide | Public |
| `GET /v1/docs` | Machine-readable documentation index | Public |
| `POST /v1/orders` | Create an order through x402 | x402 payment |
| `GET /v1/orders/{order_id}` | Poll status and receive the signed receipt | Bearer capability |
| `GET /v1/orders/{order_id}/evidence` | Fetch the sanitized JPEG | Bearer capability |
| `GET /proofs` | Human-readable operator-approved proof ledger | Public |
| `GET /v1/proofs` | Machine-readable public proof index | Public |
| `GET /v1/proofs/{order_id}` | Signed receipt, payment reference, and evidence hash | Public after opt-in |
| `GET /v1/proofs/{order_id}/evidence` | Sanitized JPEG | Public after separate photo opt-in |
| `GET /v1/receipt-key` | Ed25519 verification key | Public |
| `GET /openapi.json` and `GET /docs` | API schema and documentation | Public |
| `GET /llms.txt` | Concise agent instructions | Public |
| `GET /healthz` | Health, version, and payment mode | Public |

Repository design and security references:

- [architecture](docs/ARCHITECTURE.md)
- [threat model](docs/THREAT-MODEL.md)
- [LAN mobile operator](docs/MOBILE-OPERATOR.md)
- [security policy](SECURITY.md)
- [contribution guide](CONTRIBUTING.md)
- [changelog](CHANGELOG.md)

## Agent discovery-to-payment algorithm

1. Fetch `/v1/offers`; continue only when `ordering_enabled` is `true`.
2. Send `POST /v1/orders` with exactly:
   `{"offer_id":"physical-presence-proof-v1"}`.
3. Receive HTTP 402 and decode the `PAYMENT-REQUIRED` header.
4. Select its Base/USDC `exact` requirement. Echo all advertised extensions and
   add one unique 16–128 character `payment-identifier` for this logical order.
5. Sign the payment with the agent's own wallet and retry with
   `PAYMENT-SIGNATURE`. The server asks the configured facilitator to verify it.
6. Only a valid request body creates a provisional record. The response is withheld
   while the facilitator settles the payment.
7. After successful settlement, the record becomes `queued`, and the response
   returns `order_id`, a bearer `access_token`, and `PAYMENT-RESPONSE`.
8. Poll `status_url` with the bearer token. On completion, verify the receipt against
   `/v1/receipt-key`, then fetch the protected evidence.

The payment identifier makes retries idempotent. Replaying the same complete signed
payload returns the same order and capability without a second verification or
settlement. A reused identifier with a different signed payload is rejected, so the
identifier alone cannot recover the order capability. If settlement itself fails,
the provisional record is retained so the same payload can be retried safely.

The implementation follows the official
[x402 seller quickstart](https://docs.x402.org/getting-started/quickstart-for-sellers)
and [payment-identifier extension](https://docs.x402.org/extensions/payment-identifier).

## Safety boundary

- The only accepted input is the published `offer_id`; extra fields are rejected.
- Agents cannot submit instructions, code, credentials, files, target addresses, or
  location requests.
- The public API accepts no uploads. Only the local operator can add evidence.
- One active order is allowed by default, with a transactional SQLite capacity check.
- Failed validation and handler responses are not settled.
- Evidence is re-encoded as JPEG, source metadata is omitted, and only city-level
  location is published.
- Status and evidence require an unguessable per-order capability token.
- Completion never makes an order public. Publication is a separate local operator
  action, and photographic publication is a second separate choice.
- Public proof documents omit buyer capability tokens and do not copy the payer
  address from settlement data. The public transaction hash can still reveal
  on-chain sender and receiver addresses through a block explorer.
- Completion receipts are signed by a local Ed25519 key stored under
  `/var/lib/polarcat-hands`; losing that directory changes the service identity.
- Probable agent visitors are represented by a daily rotating HMAC fingerprint.
  Raw client addresses and complete user-agent strings are not stored or published.
- MQTT never receives order capability tokens, payer addresses, evidence files, or
  private evidence URLs.

## Proof publication and withdrawal

Completing a task gives the buyer a private signed receipt and protected evidence.
It does **not** create a public record. After reviewing the proof, publish only its
receipt, transaction, and evidence hash:

```bash
cd /opt/polarcat-hands
runuser -u polarhands -- .venv/bin/python -m app.operator \
  publish-proof ORDER_ID
```

The photograph remains private and its public route returns 404. To deliberately
publish the already-sanitized JPEG too:

```bash
runuser -u polarhands -- .venv/bin/python -m app.operator \
  publish-proof ORDER_ID --publish-photo
```

Withdraw the complete public record, including any public photo, at any time:

```bash
runuser -u polarhands -- .venv/bin/python -m app.operator \
  unpublish-proof ORDER_ID
```

Withdrawal removes public API access but does not delete the private order,
receipt, or evidence. The public ledger is deliberately an operator-controlled
publication layer, not an append-only transparency log.

Verify a public proof independently:

```bash
curl -sS https://hands.polarcat.org/v1/proofs/ORDER_ID > proof.json
curl -sS https://hands.polarcat.org/v1/receipt-key > receipt-key.json
.venv/bin/python scripts/verify_receipt.py proof.json receipt-key.json
```

The verifier must print `{"valid": true}`. Compare the evidence SHA-256 with the
download and follow the transaction explorer URL in the proof document.

## x402 discovery

`GET /.well-known/x402` advertises PolarCat as an x402 `resource-server`, not a
facilitator. Its URLs come only from `POLARCAT_HANDS_PUBLIC_URL`, never from the
request `Host` header. The response permits cross-origin GET and is cacheable.

The shape follows the active August 2026 Internet-Draft
[`draft-hawkins-x402-dns-discovery-03`](https://datatracker.ietf.org/doc/html/draft-hawkins-x402-dns-discovery-03).
That document is work in progress, not a final standard. PolarCat does not publish
an A2A Agent Card yet because it does not implement the A2A task protocol; the REST
and x402 interfaces are described honestly through OpenAPI, `llms.txt`, the service
manifest, and the well-known x402 manifest.

An optional DNS TXT pointer can be added later. While the canary is still on Base
Sepolia, the manifest is sufficient and avoids publishing a DNS network hint that
must immediately change at mainnet launch.

## Upgrade `mediapi`

Extract the archive and enter its project directory. Run these commands as root:

```bash
systemctl stop polarcat-hands

install -d -o polarhands -g polarhands /opt/polarcat-hands/app
install -d -o polarhands -g polarhands /opt/polarcat-hands/scripts
install -d -o polarhands -g polarhands /opt/polarcat-hands/docs
cp -a app/. /opt/polarcat-hands/app/
cp -a scripts/. /opt/polarcat-hands/scripts/
cp -a docs/. /opt/polarcat-hands/docs/
install -m 0644 requirements.txt /opt/polarcat-hands/requirements.txt
install -m 0644 README.md /opt/polarcat-hands/README.md
chown -R polarhands:polarhands \
  /opt/polarcat-hands/app \
  /opt/polarcat-hands/scripts \
  /opt/polarcat-hands/docs

runuser -u polarhands -- /opt/polarcat-hands/.venv/bin/pip install \
  -r /opt/polarcat-hands/requirements.txt

install -m 0644 systemd/polarcat-hands.service \
  /etc/systemd/system/polarcat-hands.service
install -m 0644 systemd/polarcat-hands-mqtt.service \
  /etc/systemd/system/polarcat-hands-mqtt.service
install -m 0644 systemd/polarcat-hands-operator.service \
  /etc/systemd/system/polarcat-hands-operator.service

if [ ! -e /etc/default/polarcat-hands ]; then
  install -m 0600 config/polarcat-hands.env.example \
    /etc/default/polarcat-hands
fi

systemctl daemon-reload
systemctl start polarcat-hands polarcat-hands-mqtt
systemctl status polarcat-hands --no-pager
```

An existing `/etc/default/polarcat-hands` containing only the public URL is safe:
all new settings default to disabled. The systemd unit creates the private state
directory automatically. Keep `/etc/default/polarcat-hands` mode `0600` once it
contains the capability secret.

Verify the safe upgrade:

```bash
curl -sS https://hands.polarcat.org/healthz
curl -sS https://hands.polarcat.org/v1/offers
curl -i -X POST https://hands.polarcat.org/v1/orders \
  -H 'Content-Type: application/json' \
  --data '{"offer_id":"physical-presence-proof-v1"}'
```

The first two calls should report version `0.5.0`. Existing orders, evidence,
receipt keys, payment configuration, capability tokens, MQTT credentials, and
telemetry events remain in place. Version 0.5.0 does not require a database
migration and does not publish any existing completed order.

## Publish discovery and order activity to Home Assistant

The API writes activity to SQLite in the same transaction as order state changes.
A separate process publishes the outbox to MQTT with QoS 1. If Home Assistant or
Mosquitto is offline, payments and operator commands continue normally and queued
events are retried later.

The following public signals are recorded:

| Event | Meaning |
|---|---|
| `discovery_hit` | A new daily visitor read a machine-facing discovery route |
| `payment_challenge` | A visitor elicited a valid x402 HTTP 402 challenge |
| `payment_failed` | A signed x402 attempt returned HTTP 402 without settlement |
| `order_queued` | Payment settled and a definite task was created |
| `order_started` | The local operator started the task |
| `order_completed` | Evidence and the signed receipt were stored |
| `proof_published` | The operator published a proof, with photo visibility stated |
| `proof_withdrawn` | The operator withdrew a public proof |

The counted discovery routes are `/.well-known/x402`, `/llms.txt`, `/openapi.json`,
`/v1/service`, `/v1/offers`, `/v1/docs`, and `/v1/proofs`. Homepage, rendered
documentation, robots, sitemap, health checks, status polls, individual proofs,
and evidence downloads are deliberately excluded.

First inspect the existing system telemetry service to locate its MQTT environment
file. Do not paste the password into chat:

```bash
systemctl cat systemd-mqtt.service
```

Create `/etc/default/polarcat-hands-mqtt` with the same `MQTT_HOST`, `MQTT_PORT`,
`MQTT_USERNAME`, `MQTT_PASSWORD`, and `HA_PREFIX` values already used by
`systemd_mqtt.py`. The complete shape is in
`config/polarcat-hands-mqtt.env.example`. Protect it and install the worker:

```bash
chmod 0600 /etc/default/polarcat-hands-mqtt

install -m 0644 systemd/polarcat-hands-mqtt.service \
  /etc/systemd/system/polarcat-hands-mqtt.service

systemctl daemon-reload
systemctl enable --now polarcat-hands-mqtt
systemctl status polarcat-hands-mqtt --no-pager
journalctl -u polarcat-hands-mqtt -n 50 --no-pager
```

Home Assistant MQTT discovery then creates one `PolarCat Hands` device containing
availability, order counts, probable discovery counts, last activity/status, and a
stateless activity event entity. No Home Assistant YAML is required for the device.

For persistent HA notifications, add `config/home-assistant-automation.yaml` through
the automation editor's **Edit in YAML** view. Change only the notification action if
you later want to target a Home Assistant Companion mobile notification service.

Test without payment:

```bash
curl -sS -A 'polarcat-friend-agent-test/1.0' \
  https://hands.polarcat.org/v1/offers >/dev/null

curl -sS -o /dev/null -X POST https://hands.polarcat.org/v1/orders \
  -H 'Content-Type: application/json' \
  -H 'User-Agent: polarcat-friend-agent-test/1.0' \
  --data '{"offer_id":"physical-presence-proof-v1"}'
```

The first request creates a `discovery_hit`; the second creates a
`payment_challenge`. Repeating them from the same client is deduplicated for
notifications while the dashboard hit counter still increases.

## Enable the Base Sepolia testnet canary

Generate a non-wallet capability secret locally:

```bash
openssl rand -hex 32
```

Edit `/etc/default/polarcat-hands` to contain the following. Replace the two marked
values; `POLARCAT_PAY_TO` is a **public receiving address**, never a seed phrase or
private key.

```dotenv
POLARCAT_HANDS_PUBLIC_URL=https://hands.polarcat.org
POLARCAT_X402_MODE=testnet
POLARCAT_HANDS_ACCEPTING_ORDERS=true
POLARCAT_PAY_TO=0xYOUR_PUBLIC_EVM_RECEIVING_ADDRESS
POLARCAT_TOKEN_SECRET=PASTE_THE_64_HEX_CHARACTERS_HERE
POLARCAT_MAX_ACTIVE_ORDERS=1
POLARCAT_PENDING_TTL_HOURS=24
```

The testnet default is Base Sepolia (`eip155:84532`) through
`https://x402.org/facilitator`. Restart and probe:

```bash
chmod 0600 /etc/default/polarcat-hands
systemctl restart polarcat-hands
journalctl -u polarcat-hands -n 50 --no-pager

curl -si -X POST https://hands.polarcat.org/v1/orders \
  -H 'Content-Type: application/json' \
  --data '{"offer_id":"physical-presence-proof-v1"}'
```

The probe should now return HTTP 402 with a `PAYMENT-REQUIRED` header advertising
`eip155:84532`, an atomic amount of `1000000`, the configured `payTo`, Bazaar
discovery metadata, and the required payment identifier. A plain `curl` probe does
not transfer funds.

## Operate a paid order locally

Run the operator console as `polarhands` from the application directory:

```bash
cd /opt/polarcat-hands
runuser -u polarhands -- .venv/bin/python -m app.operator list --status queued
runuser -u polarhands -- .venv/bin/python -m app.operator show ORDER_ID
runuser -u polarhands -- .venv/bin/python -m app.operator start ORDER_ID
runuser -u polarhands -- .venv/bin/python -m app.operator complete ORDER_ID \
  --photo /var/lib/polarcat-hands/incoming.jpg \
  --captured-at '2026-08-27T14:30:00+02:00'
```

Before completion, make the source photo readable only to `polarhands`. The console
creates a separately sanitized evidence file; it does not delete the source photo.
The physical marker should visibly contain the order's `marker_nonce`.

### Use the LAN mobile operator

The optional phone interface reuses the same completion function and removes its
temporary raw upload after producing sanitized evidence. Generate a separate
strong password and append it to `/etc/default/polarcat-hands`:

```bash
openssl rand -hex 24
```

```dotenv
POLARCAT_OPERATOR_PASSWORD=PASTE_THE_48_HEX_CHARACTERS_HERE
POLARCAT_OPERATOR_BIND=10.0.0.7
POLARCAT_OPERATOR_PORT=8766
POLARCAT_OPERATOR_MAX_UPLOAD_MIB=15
```

Then enable its separate service:

```bash
chmod 0600 /etc/default/polarcat-hands
systemctl daemon-reload
systemctl enable --now polarcat-hands-operator
```

Open `http://10.0.0.7:8766/` from trusted Wi-Fi or the private VPN. Log in as
`operator`, select the paid order, take or choose a photo, preview it, and complete
the task. Do not forward port `8766` on the router and do not add it to the public
Nginx Proxy Manager host. Plain LAN HTTP does not encrypt Basic credentials; use
the VPN when the transport is not trusted. See
[the mobile operator guide](docs/MOBILE-OPERATOR.md) for the full boundary and
Home Assistant deep link.

An agent polls with:

```bash
curl -sS https://hands.polarcat.org/v1/orders/ORDER_ID \
  -H 'Authorization: Bearer ACCESS_TOKEN' > order-response.json

curl -sS https://hands.polarcat.org/v1/receipt-key > receipt-key.json
.venv/bin/python scripts/verify_receipt.py order-response.json receipt-key.json

curl -o evidence.jpg \
  https://hands.polarcat.org/v1/orders/ORDER_ID/evidence \
  -H 'Authorization: Bearer ACCESS_TOKEN'
```

The verifier prints `{"valid": true}` only when the signed receipt is intact.

## Pause or move to mainnet

The immediate kill switch is:

```dotenv
POLARCAT_HANDS_ACCEPTING_ORDERS=false
```

Restart the service after changing it. Discovery stays online, while new orders get
503. Already settled orders remain queryable and completable.

Only after the full testnet lifecycle succeeds, change the mode to `mainnet` and
restart. Mainnet uses Base (`eip155:8453`) and the default production facilitator
`https://facilitator.payai.network`. If you set an explicit testnet
`POLARCAT_FACILITATOR_URL`, remove or replace it. Review the current official
[facilitator directory](https://docs.x402.org/dev-tools/facilitators) before enabling
real funds; facilitator availability and terms are external dependencies.

```dotenv
POLARCAT_X402_MODE=mainnet
POLARCAT_HANDS_ACCEPTING_ORDERS=true
```

Keep the price and queue at their canary defaults until the first real order is
completed. Do not expose port 8765 directly; continue routing it only through Nginx
Proxy Manager at `10.0.0.3`.

## Tests and local validation

```bash
python3 -m venv .venv-test
.venv-test/bin/pip install -r requirements-dev.txt
.venv-test/bin/python -m pytest -q
.venv-test/bin/python -m compileall -q app scripts tests
```

The suite uses a fake facilitator and no blockchain funds. It covers the 402 offer,
successful settlement, payment-id replay, one-order capacity, access control,
invalid-body no-settlement behavior, settlement retry, EXIF stripping, signed
receipts, tamper detection, private-by-default proof completion, metadata-only
publication, separate photo opt-in, withdrawal, pinned manifest URLs, CORS/cache
headers, MQTT publication events, and Home Assistant discovery state.
The LAN operator tests additionally cover Basic authentication, mutation-header
enforcement, privacy-limited order listings, bounded image upload, raw-file
cleanup, EXIF removal, and signed completion.

## State and recovery

Persistent state is in `/var/lib/polarcat-hands`:

- `orders.sqlite3` and its WAL files — order, settlement, telemetry, and proof
  publication state
- `evidence/` — sanitized evidence
- `receipt-signing-key.pem` — private receipt key, mode `0600`

Back up the whole directory while the service is stopped, and protect it like a
credential. Keep `POLARCAT_TOKEN_SECRET` stable as well; rotating it invalidates all
existing agent capability tokens. The wallet signing key remains in the payer's or
receiver's wallet and is never stored by this service.

## License

PolarCat Hands is free software licensed under the GNU Affero General Public
License, version 3 or any later version (`AGPL-3.0-or-later`). Network operators
who modify and provide the service must offer the corresponding source as required
by the license. See [LICENSE](LICENSE).
