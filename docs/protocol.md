# Device protocol v1

How LVS Sentinel and LVS Citadel talk. HTTPS + JSON under `/api/v1/`. The tablet always
initiates; nothing listens on it. Status: implemented in Citadel 0.2 (activation,
check-in, signed state, commands).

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
Images built by Citadel 0.5 or later add `"image": {"id": <build number>, "release": "<release>"}`;
Sentinel 0.11 reports `image.id` as `image_build` in its status, so the panel shows exactly
which image each tablet runs (before that, it infers it from the release in `build`).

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
            "device_owner": true, "setup_complete": true, "state_seq": 1,
            "maintenance_until": 0, "maintenance_id": 0, "pin_set": true}}
```

Optional fields: `image_build` (the build number from `lvs.json`), and the ones listed in
`STATUS_FIELDS` in `citadel/web/routes_api.py`. Unknown fields and wrong types are dropped. `200` → `{"state": <envelope>}` with payload
`{"t": "state", "license", "instance", "state": "active" | "revoked", "seq", "req",
"interval", "commands": [], "issued"}`.

The tablet accepts the state only if `license` and `instance` match its own, `req` equals
the counter it sent and `seq` is not lower than the last state it accepted. `interval` is
the delay before the next check-in, in seconds.

### Revocation and offline unlock

Revoking or unlocking a license raises its state `seq`. A tablet that receives `"state":
"revoked"` locks itself until it receives an `"active"` state with a higher `seq`. That state
comes with a check-in, or offline in one of two ways:
- **Unlock QR code**: `LVSU1:<p>.<s>`, an envelope with payload `{"t": "unlock", "license",
  "instance", "state": "active", "seq", "issued"}`. It is accepted only if `seq` is higher than
  the tablet's last state.
- **Unlock code**: 12 characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`, the top 60 bits of
  `HMAC-SHA256(unlock_secret, "LVS-unlock:<license>:<seq>")`, 5 bits per character. The
  tablet tries the next 50 `seq` values, and after 5 wrong codes waits from 30 s to 1 h.

Both work once: the tablet's `seq` moves on, and the next revocation raises it again.

### Technician PIN and maintenance (in activation and state payloads)

Both payloads may carry:
- `"pin": {"salt", "hash", "iter"}` (base64url): PBKDF2-HMAC-SHA256 of the technician PIN
  (6–12 digits), 32 bytes. Citadel and the tablet keep only this hash. Without `pin` the
  tablet has no PIN, and maintenance can only start from Citadel.
- `"maintenance": {"id", "minutes", "adb"}`: the last maintenance request. The tablet acts on
  each `id` once. `minutes` > 0 starts maintenance for that long from receipt, -1 without a
  limit, and 0 ends it. `adb` also switches on USB debugging. At activation the tablet only
  records the `id`, so requests made for an earlier activation are not replayed.

The tablet reports `maintenance_until` (seconds since the epoch, -1 without a limit, 0 off),
the last `maintenance_id` it acted on and `pin_set`. After a change it checks in again
within seconds.

### Commands (in every state payload)

`"commands": [{"id", "type", "args"}]`: the commands the tablet has not reported on yet,
oldest first. Ids grow; the tablet runs each id once, in order, and sends the results with
its next check-in, next to `status`: `"results": [{"id", "ok", "error"?}]`. A command is
sent until its result arrives, and expires after 7 days. After a Wi-Fi command has run,
Citadel keeps no password.

| `type` | `args` | On the tablet |
|---|---|---|
| `reboot`, `shutdown` | — | after the result has reached Citadel |
| `message` | `text` (≤ 500) | full screen until "OK" (also over the kiosk) |
| `brightness`, `volume` | `percent` 0–100 | manual brightness; media, ring, notification and alarm volume |
| `screen_timeout` | `seconds` (15…1800) | |
| `timezone` | `tz` (IANA) | turns automatic time zone off |
| `wifi_add` | `ssid`, `password` (empty: open, else WPA2), `hidden` | adds or updates the saved network |
| `wifi_remove` | `ssid` | removes it (WPA2, WPA3 or open), ok also if absent |
| `bt_name` | `name` | Bluetooth and device name |
| `citadel_url` | `url` (HTTPS, no path) | the next check-in goes there; kept only if Citadel answers with a valid state, otherwise the command fails |
| `shell` | `cmd` (≤ 2000 bytes), `timeout` 1–120 s | `sh -c` as Sentinel's own user (Owner only); the result adds `output` (≤ 16 KB), `truncated`, `exit` |
| `logcat` | `lines` (100, 300, 1000, 3000), `level` (`V`…`F`), `filter` (regex, optional), `full` (Owner only) | `logcat -d -t lines *:level [-e filter]`, no shell; `output` ≤ 64 KB. Without `full` Android shows Sentinel only its own lines; with `full` Sentinel asks the LVS Logs app (system user, `content://org.lvs.logs`, method `logcat`), which answers only to Sentinel's certificate |
| `screenshot` | — | the JPEG goes on the live channel (below) before the result; fails without a live connection |
| `stackshot` | `level` (`quick` 15 s, `standard` 60 s, `deep` 300 s), `full` (Owner only) | measures every 500 ms (battery, current, thermal status, CPU per core and temperatures from the HALs, memory, traffic, Wi-Fi, screen, foreground app; `/proc` through LVS Logs where SELinux allows), screenshots along the way, then the logs of the window: with `full` the system log, events, dropbox and a dumpsys allowlist through LVS Logs (`stack_sample`, `stack_dump`), otherwise Sentinel's own log. The zip goes on the live channel (below); the result comes after it. One at a time; fails without a live connection |

App commands (M6), all with `package`:

| `type` | other `args` | On the tablet |
|---|---|---|
| `app_install` | `version_code`, `version_name`, `sha256`, `size`, `url` | downloads `url` (relative to the tablet's Citadel address), checks size and SHA-256, installs or updates without asking; for Sentinel itself the result comes after its restart |
| `app_uninstall` | — | refused for Sentinel; fails if uninstalling is blocked |
| `app_enable`, `app_disable` | — | not for Sentinel |
| `app_open`, `app_stop` | — | opens its main screen; force-stops it (not Sentinel) |
| `app_permission` | `permission`, `state` (`grant`, `deny`, `default`) | runtime permissions; sensor permissions (location, camera, microphone) can only be denied or reset |
| `app_block_uninstall`, `app_allow_uninstall` | — | |

Installing and uninstalling lift the tablet's install restrictions only for the time of the
operation.

`GET /api/v1/apps/<license>/<package>/<version_code>.apk?t=<token>` serves a catalogue APK.
The token is `base64url(HMAC-SHA256(unlock_secret, "LVS-apk:<license>:<package>:<version_code>"))`,
so the URL works only for that license, package and version; wrong tokens count as failed
attempts (throttled like activation).

Inventory: when its app list changes, the tablet adds `"apps"` to the check-in body, next to
`status`: `[{"p": package, "v": version code, "n": version name, "l": label, "e": enabled,
"s": part of the image, "b": uninstall blocked}]` (apps with a launcher entry, every app not
in the image, and Sentinel; at most 400).

The status also carries `ip` (Wi-Fi IPv4) and, during maintenance with wireless debugging,
`adb_wifi` (`ip:port` for `adb connect`). The maintenance request carries `adb_wifi` too.

### Kiosk (in every state payload)

`"kiosk": {"mode", "url", "restart"}`:
- `mode` is `off`, `shortcut` (WebView Kiosk set up, opened from the drawer or the "LVS
  Kiosk" tile) or `fixed` (WebView Kiosk is the Home app, in lock task);
- `url` is the page;
- `restart` is a counter: each new value reopens the kiosk once.

Maintenance suspends a fixed kiosk and the revocation lock overrides it. The tablet reports
`kiosk` (`off`, `shortcut`, `fixed` or `suspended`) and the last `kiosk_restart` it acted on.

## Live channel (`/api/v1/live`, M7)

A WebSocket the tablet keeps open (Sentinel runs a foreground service for it). Everything
that changes the tablet still comes in the signed state; the channel only says *when*.

1. Citadel sends `{"t": "hello", "v": 1, "nonce": b64u(32 bytes), "heartbeat": 10}`.
2. The tablet answers `{"t": "auth", "license": "NNNN", "sig": b64u(DER ECDSA-SHA256)}` over
   `"LVS1-live\n<license>\n<b64u nonce>"` with the device key; Citadel replies `{"t": "ok"}`
   or closes (4401; failures are throttled per IP like activation).
3. Tablet → Citadel: `{"t": "hb"}` every 10 s; `{"t": "status", "status": {…}}` (same fields
   as the check-in) every few seconds in live mode or while Sentinel is in the foreground;
   `{"t": "screenshot", "id", "data": base64 JPEG}` (≤ 3 MB, only for a pending screenshot
   command of that license); `{"t": "stackshot_state", "id", "phase": "measuring"|"collecting"|"sending", "seconds"}`
   (progress, for the page); `{"t": "stackshot", "id", "n", "last", "data": base64}` (the zip in
   ≤ 512 KB chunks, in order; the last also has `size` and `sha256`; ≤ 96 MB, only for a pending
   stackshot command of that license); `shell_*` messages (below). No message for 35 s: dropped.
   `{"t": "screen_error", "sid", "msg"}` (a remote screen session could not start or ended);
   `{"t": "files_error", "sid", "msg"}` (the same for the file manager).
4. Citadel → tablet: `{"t": "sync"}` (check in now: something changed for you);
   `{"t": "screen_open", "sid", "auth", "bitrate", "max"}`, `{"t": "screen_close", "sid"}` (remote screen, below);
   `{"t": "files_open", "sid", "auth"}`, `{"t": "files_close", "sid"}` (file manager, below);
   `{"t": "live", "for": s, "every": s}` (someone is looking at your page: send `status`
   every `every` seconds for `for` seconds); `{"t": "close"}` (a newer connection replaced
   this one).

After a check-in that ran commands the tablet checks in again at once (up to 3 times), so
results reach Citadel in about a second.

### Remote screen (Owner and Admin)

The browser opens `/licenses/<n>/screen/ws` (WebSocket, same origin, session; `?q=low|mid|high`
for 1, 3 or 6 Mbit/s). One session per tablet; a second viewer is told who is watching.
Citadel sends `screen_open` on the live channel with an authorization signed by the instance
key (`{"t": "screen", "license", "instance", "sid", "exp": now + 60}`, used once). The tablet
then opens its own WebSocket, `/api/v1/screen`:

1. Citadel sends `{"t": "hello", "v": 1, "nonce"}`; the tablet answers
   `{"t": "auth", "license", "sid", "sig"}`, the signature (device key, DER ECDSA-SHA256) over
   `"LVS1-screen\n<license>\n<sid>\n<b64u nonce>"`; Citadel replies `{"t": "ok"}` or closes
   (4401 bad signature, 4404 no such session).
2. Tablet → Citadel: binary messages, passed to the browser as they are: kind (1 byte: 0 meta
   JSON `{"codec": "h264", "w", "h", "dw", "dh", "encoder"}`, sent again after a rotation;
   1 codec configuration, SPS/PPS; 2 frame), flags (1 byte, 1 = key frame), presentation time
   in µs (8 bytes, big endian), H.264 Annex B data. Constrained Baseline, hardware encoder
   (LVS Logs sets `constraint_set1` in the SPS: the MediaTek encoder leaves it off, and VA-API
   decoders such as Firefox's on Intel refuse plain Baseline).
3. Citadel → tablet: `{"t": "touch", "a": "down|move|up", "x", "y"}` (0–1 of the screen),
   `{"t": "scroll", "x", "y", "dy"}`, `{"t": "key", "code", "meta"}` (Android key codes, from a
   fixed list), `{"t": "text", "s"}` (≤ 500), `{"t": "keyframe"}`, `{"t": "bitrate", "bps"}`.

Touches, keys and text go down only after the viewer sends `{"t": "control", "on": true}`
(control starts off; turning it on and off is in the audit log, like opening and closing).
On the tablet LVS Logs (system user) mirrors the display into a virtual display and encodes
it: no MediaProjection, so nothing shows on screen. A viewer or a network that does not keep
up loses the frames waiting (on the tablet and on Citadel) and goes on from a key frame.

With the adb tunnel, `lvs-installer adb-tunnel … --scrcpy [--control]` opens the screen in
scrcpy on the PC instead (view only unless `--control`).

### File manager (Owner and Admin)

The tablet's shared storage (`/storage/emulated/0`, paths given relative to it, checked on
the tablet after resolving links), handled by LVS Logs as the system user. The browser uses
plain HTTP on the license (session; changes need the `X-CSRF-Token` header):

- `POST /licenses/<n>/files/op` with JSON `{"op": "ls"|"stat"|"mkdir"|"rename"|"move"|"delete"|"space", "path", "name", "paths", "to", "unique"}`
  → `{"ok": true, "data"}` or `{"ok": false, "error"}` (409). Entries: `n` name, `d` folder,
  `c` items in a folder, `s` size, `m` modified (ms), `h` hidden.
- `GET /licenses/<n>/files/thumb?path=&size=` → a JPEG of an image or video, or 204.
- `GET /licenses/<n>/files/get?p=…[&p=…][&zip=1][&view=1]` → the file, or a zip of several
  files and of folders (streamed, built on the tablet). `view=1` shows pictures, video, sound
  and text (as `text/plain`) in the page with `Content-Security-Policy: sandbox`; other kinds
  are refused (an HTML or SVG file could otherwise run scripts on Citadel's address).
- `PUT /licenses/<n>/files/put?path=&mode=replace|keep|fail` with the file as the body
  (`Content-Length` needed, ≤ 8 GB); folders are made as needed. The tablet writes it to a
  temporary file and renames it only when complete.

Changes, uploads and downloads go in the audit log (`license.files_*`). Citadel keeps one
connection per tablet for all of them, opened on demand like the remote screen (`files_open`
with `{"t": "files", "license", "instance", "sid", "exp"}` signed by the instance key, used
once; at most 3 sessions on the tablet) and closed after 2 minutes without requests. The
tablet opens `/api/v1/files` and signs `"LVS1-files\n<license>\n<sid>\n<b64u nonce>"` as for
the screen. Then, with `id` chosen by Citadel:

- Citadel → tablet: `{"t": "op", "id", "a": {…}}`, `{"t": "thumb", "id", "path", "size"}`,
  `{"t": "get", "id", "paths", "zip"}`, `{"t": "put", "id", "path", "size", "mode"}` followed
  by binary `[1, id (4 bytes, big endian), data]` and `{"t": "put_end", "id"}`;
  `{"t": "cancel", "id"}`.
- Tablet → Citadel: `{"t": "res", "id", "ok", "data" | "error"}`; contents as binary
  `[2, id, data]` (≤ 64 KB each) then `{"t": "end", "id"}`.

Queues are bounded on both sides: a slow browser slows the tablet down instead of filling
memory.

### Terminal (Owner only)

The browser opens `/licenses/<n>/terminal` (WebSocket, same origin, Owner session). Citadel
sends the tablet `{"t": "shell_open", "sid", "auth"}` where `auth` is a signed envelope
`{"t": "shell", "license", "instance", "sid", "exp"}` (60 s). The tablet starts `/system/bin/sh`
as Sentinel's user only if the signature, license, instance, sid and expiry match and the sid
is new; at most 2 sessions; closed after 15 min without input. Then:
- Citadel → tablet: `{"t": "shell_in", "sid", "data"}` (≤ 4 KB), `shell_restart` (Ctrl+C:
  new shell), `shell_close`;
- tablet → Citadel: `{"t": "shell_out", "sid", "data"}`, `{"t": "shell_exit", "sid", "code"}`,
  `{"t": "shell_error", "sid", "msg"}`.
Every line typed goes in the audit log (`license.terminal_input`).

### adb tunnel (Owner, maintenance with wireless debugging)

The Owner opens a tunnel on the license page: duration 10, 30 or 60 minutes or until closed;
the token (`lvt_…`) is shown once and stored hashed. `lvs-installer adb-tunnel` listens on
`127.0.0.1:15555` and opens, for each adb connection, a WebSocket to `/api/v1/tunnel` with
`Authorization: Bearer <token>` (binary frames both ways). Citadel refuses it (403 before the
upgrade) if the token is closed or expired, the tablet is not in maintenance with wireless
debugging, offline, or already has 2 tunnel connections. Then on the tablet's channel:
- Citadel → tablet: `{"t": "tun_open", "sid", "auth"}` (signed envelope `{"t": "tunnel",
  "license", "instance", "sid", "exp"}`, 60 s, once), `{"t": "tun_data", "sid", "data": b64u}`,
  `{"t": "tun_close", "sid"}`;
- tablet → Citadel: `tun_ok`, `tun_data`, `tun_close`, `{"t": "tun_error", "sid", "msg"}`.
The tablet connects to its own adbd on 127.0.0.1 only during maintenance, and closes its
tunnels when maintenance ends. Citadel closes a connection after 6 hours without traffic, at
expiry, or when the tunnel is closed on the page.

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

## Image archives (`.lvsimg`)

A zip file. `manifest.json` = `{"p": …, "s": …, "key": …}`: an envelope as above (payload
type `lvsimg`) plus the instance public key (SPKI, base64url) so that an offline installer can
check the signature and that both archives come from the same instance (`instance` = SHA-256
of the key). Every other entry is listed in the manifest with its SHA-256.

Base archive (`base-<release>.lvsimg`), one per OS release:

```json
{"t": "lvsimg", "v": 1, "kind": "base", "release": "2026.12.1", "device": "TB-8505F",
 "product": "akita_row_wifi", "instance": "<sha256 of key>", "created": 1796742317,
 "partitions": [{"name": "vbmeta", "file": "vbmeta.img", "bytes": 4096, "sha256": "…"}, …]}
```

`partitions` is in flashing order. Device archive (`<license>-<build>.lvsimg`):

```json
{"t": "lvsimg", "v": 1, "kind": "license", "license": "0001", "build": 1,
 "release": "2026.12.1", "device": "TB-8505F", "product": "akita_row_wifi",
 "base": {"partition": "system", "sha256": "<release system>", "bytes": 4085252096},
 "delta": {"file": "system.delta.simg", "bytes": 70257484, "sha256": "…", "chunks": 236},
 "system_sha256": "<system after base + delta>",
 "citadel_url": "https://citadel.example.org", "variant": "closed", "sentinel": "0.2.0 (20)",
 "apps": [{"package": "org.fdroid.fdroid", "version": "2.0.3", "code": 2000053}, …],
 "instance": "…", "created": 1796742317}
```

The delta is an Android sparse image covering the whole `system` partition: unchanged blocks
are `DONT_CARE`, so flashing the base `system` and then the delta leaves the partition equal to
`system_sha256`.

`citadel_url` (the URL in the image's `lvs.json`) and `variant` (`closed`, or `dev` for a
release with open USB debugging) are there since Citadel 0.5. Citadel does not build, and
lvs-installer does not flash without `--allow-local-url`, a closed image whose URL is on
`localhost`: such a tablet could never activate.


## lvs-installer sign-in (`/api/installer`, Citadel 0.6)

Not part of the device protocol: the installer on a PC signs in with a code, the way TV apps
do, and gets a token that can list and download images and show or renew a license's
activation code.

1. `POST /api/installer/link` `{"client": "lvs-installer 0.6.0 (linux/amd64, host)"}` →
   `{"user_code": "ABCD-EFGH", "device_code", "verification_uri": "<public URL>/connect",
   "verification_uri_complete", "expires_in": 600, "interval": 3}`. At most 5 open codes per
   address (`429 too_many`).
2. The installer shows the code and the URL. A signed-in user (Owner or Admin) opens
   `/connect`, types the code, sees the client and its address, and allows or refuses.
3. The installer polls `POST /api/installer/token` `{"device_code"}` every `interval` seconds:
   `428 pending`, `400 denied` / `400 expired`, or once `200 {"token": "lvi_…", "expires_at",
   "user", "instance"}`. The token is handed out a single time.

With `Authorization: Bearer lvi_…`:

| Call | Answer |
|---|---|
| `GET /api/installer/me` | `{"user", "instance", "expires_at"}` |
| `GET /api/installer/images` | `{"licenses": [{"license": "0001", "label", "revoked", "image": {"id", "release", "bytes", "sha256", "file", "finished_at"}, "base": {…} or null}], "bases": [{…}]}`: each license's newest finished image with the base archive of its release |
| `GET /api/installer/builds/{id}` | the archive; `Range` supported to resume |
| `GET /api/installer/licenses/{number}/activation` | `{"license", "activated", "activated_at", "device", "revoked", "code", "qr_text", "qr_svg"}`: the current activation code (`null` once used or for a revoked license) and its QR; `activated_at` (Unix seconds, `null` if never) and `device` (`model`, `serial`) of the last activation. With `?wait=S&since=T` (S ≤ 30) the answer is held until the license is activated after `T` (its `activated_at` as last seen, `0` = never) or revoked, or S seconds pass: the installer keeps one such request open to show the activation the moment it happens (0.6.1+; older Citadels answer at once) |
| `POST /api/installer/licenses/{number}/activation` | issues a new code like *License → Activation* (audited as `license.activation_code`, detail `installer`); `409 revoked` |
| `POST /api/installer/logout` | ends the token |

Tokens last 30 days, stop with their user (disabled or deleted) and are listed under *Your
account → Connected installers*, where they can be ended. Only hashes of device codes and
tokens are stored. `401 unauthorized` for a missing, ended or expired token.
