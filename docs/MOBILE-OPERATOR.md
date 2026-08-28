# LAN mobile operator

The optional mobile operator replaces the photo-copy and command-line completion
steps with a small phone interface. It is a second process on TCP port `8766`; it
is not part of the public agent API on port `8765`.

The page lists paid orders, displays the server marker, marks work in progress,
opens the rear camera or gallery, previews one photograph, and completes the order
through the same evidence and receipt functions used by the local CLI. Completion
does not publish the proof or photograph.

## Access boundary

- Keep port `8766` on the trusted LAN or a private VPN.
- Do not create a router port-forward or public Nginx Proxy Manager host for it.
- A separate strong HTTP Basic password is required even on the LAN.
- HTTP Basic credentials are not encrypted by plain HTTP. Use only trusted Wi-Fi
  or VPN transport. Add private TLS later if the LAN itself is not trusted.
- The operator app publishes no OpenAPI document, rejects framing and indexing,
  sets `Cache-Control: no-store`, and requires a non-form header for mutations.
- It never displays payer data, settlement payloads, buyer capability tokens,
  private receipts, or private evidence URLs.

## Enable it

Generate a password on `mediapi`; never paste it into chat or commit it:

```bash
openssl rand -hex 24
```

Add the result to the existing root-only `/etc/default/polarcat-hands`:

```dotenv
POLARCAT_OPERATOR_PASSWORD=PASTE_THE_48_HEX_CHARACTERS_HERE
POLARCAT_OPERATOR_BIND=10.0.0.7
POLARCAT_OPERATOR_PORT=8766
POLARCAT_OPERATOR_MAX_UPLOAD_MIB=15
```

The service deliberately binds to `127.0.0.1` if `POLARCAT_OPERATOR_BIND` is
omitted. Setting the explicit LAN address makes it reachable from the phone
without listening on every interface.

Install and start the additional service:

```bash
install -m 0644 systemd/polarcat-hands-operator.service \
  /etc/systemd/system/polarcat-hands-operator.service

chmod 0600 /etc/default/polarcat-hands
systemctl daemon-reload
systemctl enable --now polarcat-hands-operator
systemctl status polarcat-hands-operator --no-pager
```

Confirm that the process is listening locally and that unauthenticated access is
rejected:

```bash
ss -lntp | grep ':8766'
curl -i http://127.0.0.1:8766/
```

The curl response must be `401 Unauthorized`. On a phone connected to the home
network, open:

```text
http://10.0.0.7:8766/
```

Use username `operator` and the generated password. Bookmark the page. The native
browser authentication prompt normally remembers the login for that browser
session.

## Evidence handling

The browser sends the selected JPEG, PNG, or WebP image directly to `mediapi`;
MQTT never carries the image. The upload defaults to a 15 MiB limit. The raw upload
is mode `0600`, exists only during processing, and is deleted after success or
failure. PolarCat then:

1. validates that Pillow can decode the image;
2. rejects source images above 50 million pixels;
3. applies EXIF orientation;
4. scales the image to at most 2000 by 2000 pixels;
5. converts and re-encodes it as JPEG without source metadata;
6. hashes the sanitized bytes;
7. creates the signed completion receipt;
8. transactionally marks the paid order completed.

The sanitized JPEG remains in `/var/lib/polarcat-hands/evidence` for the buyer's
private capability URL. Public proof and public-photo publication retain their
separate explicit operator commands.

## Home Assistant link

`config/home-assistant-automation.yaml` includes a LAN link for queued and started
orders:

```text
http://10.0.0.7:8766/#ORDER_ID
```

The URL fragment selects and highlights that order but is not sent in the HTTP
request. If the server address changes, update the two links in the automation.
