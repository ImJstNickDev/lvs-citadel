# Device protocol v1

How LVS Sentinel and LVS Citadel talk. HTTPS + JSON under `/api/v1/`. The tablet always
initiates; nothing listens on it. Status: implemented in Citadel 0.2 (activation,
check-in, signed state). Commands arrive with later milestones.

## Keys

| Key | Type | Where | Signs |
|---|---|---|---|
| Instance key | ECDSA P-256 | `data/keys/instance-p256.pem` on the Citadel host | license documents, activation replies, states, commands |
| Device key | ECDSA P-256 | Android Keystore on the tablet (alias `lvs-device`, not exportable) | every request the tablet sends |

P-256 everywhere: Android 14 has no Ed25519 provider, while `SHA256withECDSA` works in
both the platform and the Keystore. Public keys travel as base64url (no padding) DER
`SubjectPublicKeyInfo`. The instance **fingerprint** is the lowercase hex SHA-256 of that DER.

## Signed envelopes (Citadel → tablet)

```json
{"p": "<base64url of the UTF-8 JSON payload>", "s": "<base64url of the DER ECDSA-SHA256 signature over those bytes>"}
```

The tablet verifies `s` over the decoded bytes of `p` **before** parsing them, so no JSON
canonicalisation is needed. Every payload has a type `t`; the tablet rejects a payload
whose type is not the one it expects at that point.

## License document (`lvs.json`)

Written into the image at `/system/product/etc/lvs/lvs.json` (downloadable from the license
page for development):

```json
{"v": 1, "instance_key": "<SPKI>", "license": <envelope>}
```

License payload: `{"t": "license", "v": 1, "license": "0001", "instance": "<fingerprint>",
"name": "<instance name>", "url": "https://citadel.example.com", "issued": <unix time>}`.

Sentinel accepts the file only if `sha256(instance_key) == instance` and the signature
verifies. The `instance_key` becomes the trust anchor for everything that follows; the
URL can later be overridden on the tablet (maintenance PIN) or by a signed command.

## License QR code

```
LVS1:<4-digit license>:<26-char secret>
```

Upper-case `A–Z` (no `I`, `O`), `2–9` and `:` only, so QR codes use the compact
alphanumeric mode. The secret is single use (130 bits) and is consumed by a successful
activation. For typing by hand the panel shows it in groups of four; spaces and case are
ignored. Sentinel refuses a QR whose license number differs from its `lvs.json`.

## Request signatures (tablet → Citadel)

Headers on every request:

| Header | Value |
|---|---|
| `X-LVS-License` | `0001` |
| `X-LVS-Seq` | request counter, strictly increasing per device (activation uses `1`) |
| `X-LVS-Signature` | base64url DER ECDSA-SHA256 over the signing string |

Signing string (UTF-8, `\n`-separated, no trailing newline):

```
LVS1
POST
/api/v1/checkin
0001
42
<lowercase hex SHA-256 of the exact request body bytes>
```

A replayed or reordered request fails the counter check; a reply is bound to its request
by echoing the counter in `req`.

## `POST /api/v1/activate`

Signed with the **new** device key (proof of possession), `X-LVS-Seq: 1`.

```json
{"license": "0001", "secret": "<from the QR>", "device_key": "<SPKI>",
 "device": {"serial": "…", "model": "…", "manufacturer": "…", "build": "…", "android": "14",
            "sentinel": "0.1.0", "sentinel_code": 1}}
```

`200` → `{"activation": <envelope>}` with payload
`{"t": "activation", "license", "instance", "state", "seq", "req": 1, "interval", "issued",
"unlock_secret": "<base64url, 32 bytes>"}`.
The device key replaces any previous one: a re-activated license locks out the old tablet.
`unlock_secret` seeds the offline unlock codes (M4); Sentinel keeps it in device-protected storage.

## `POST /api/v1/checkin`

```json
{"status": {"battery": 87, "charging": true, "uptime": 5400, "storage_free": 0, "storage_total": 0,
            "network": "wifi", "sentinel": "0.1.0", "sentinel_code": 1, "build": "…", "android": "14",
            "device_owner": true, "setup_complete": true, "state_seq": 1}}
```

Unknown fields and wrong types are dropped. `200` → `{"state": <envelope>}` with payload
`{"t": "state", "license", "instance", "state": "active" | "revoked", "seq", "req",
"interval", "commands": [], "issued"}`.

The tablet accepts the state only if `license` and `instance` match its own, `req` equals
the counter it sent and `seq` is not lower than the last state it accepted. `interval` is
the delay before the next check-in, in seconds.

## Errors

JSON `{"error": "<code>"}`:

| Status | Code | Tablet behaviour |
|---|---|---|
| 400 | `bad_request`, `bad_signature` | bug: log, retry later |
| 401 | `unauthorized` | unknown device key (e.g. license re-activated elsewhere): keep the last state, retry later |
| 403 | `invalid_code` | activation: wrong or used code |
| 403 | `revoked` | activation refused |
| 409 | `stale_seq` (+ `last`) | set the counter to `last` and retry |
| 413 | `too_large` | body over 64 KiB |
| 429 | `throttled` | too many failures from this address or license; wait |

The tablet keeps its last accepted state through any error or network failure: an
activated tablet stays activated offline.
