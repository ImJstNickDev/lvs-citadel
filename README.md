<div align="center">

# LVS Citadel

**Self-hosted control panel for LVS tablets.**
Issue licenses, build a ready-to-flash OS image for every device, and manage the whole fleet remotely.

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![CI](https://github.com/ImJstNickDev/lvs-citadel/actions/workflows/ci.yml/badge.svg)](https://github.com/ImJstNickDev/lvs-citadel/actions/workflows/ci.yml)
[![Status: alpha](https://img.shields.io/badge/status-alpha-orange.svg)](#status)
[![Container: ghcr.io](https://img.shields.io/badge/container-ghcr.io-2496ED.svg?logo=docker&logoColor=white)](https://github.com/ImJstNickDev/lvs-citadel/pkgs/container/lvs-citadel)

[Guide](docs/guide.md) · [Guida](docs/guida.md) · [Deploy](#deploy) · [Design](docs/design.md) · [Protocol](docs/protocol.md) · [Device agent: LVS Sentinel](https://github.com/ImJstNickDev/lvs-sentinel)

</div>

> [!WARNING]
> **Alpha.** Release 0.4 covers milestones M1–M8: licenses and per-tablet OS images,
> activation, revocation and unlock, kiosk and maintenance, remote commands and apps,
> diagnostics, remote screen, files and shell, backups. It is tested on one reference
> tablet model (Lenovo TB-8505F) — see [Status](#status).

## What it does

LVS Citadel is the server half of the LVS platform. Each tablet runs
[**LVS Sentinel**](https://github.com/ImJstNickDev/lvs-sentinel), a lightweight Android
device-owner agent that checks in with Citadel.

- **Licenses.** One license per device. Print its QR code, scan it during Android's
  first-run setup, and the tablet is activated. Revoke it and the tablet locks until
  you unlock it — online, or offline with a signed QR or one-time code.
- **Per-device OS images.** Citadel builds and verifies a complete system image for every
  license (device-ID wallpaper, LVS Sentinel, your choice of preinstalled apps), but only
  ships a few-MB *delta* on top of a shared base image.
- **Cross-platform installer.** A single Go binary for Linux, Windows and macOS flashes the
  image over USB, online or fully offline from `.lvsimg` archives.
- **Remote management.** Device status, settings, kiosk mode, maintenance mode (USB
  debugging on demand), app install/update, screenshots, logs, stackshots (measurements
  every 500 ms with screenshots and logs, analysed into a short list of findings), remote screen in the browser
  (H.264, view only until control is turned on, nothing shown on the tablet), a file manager
  for the tablet's storage (drag and drop of files and folders, previews, downloads as zip) and remote shell —
  without a heavy resident agent: devices poll adaptively, nothing listens on the tablet.
- **Labels and actions on many tablets.** Coloured labels group tablets; filter by them,
  select several and send the same action to all (message, restart, brightness, volume,
  Wi-Fi, time zone, app install or removal, kiosk, maintenance). One confirmation shows how
  many tablets it reaches; a page follows it tablet by tablet, and offline ones get it when
  they reconnect.
- **Accounts and navigation.** Passkeys and TOTP, active sessions per user (browser,
  address, how they signed in) that can be ended one by one or all at once — open terminals
  and remote screens close with them — global search with Ctrl+K, and a first-steps
  checklist on the dashboard for a new instance.
- **Signed everything.** Every command and license state is signed by the instance key
  with a monotonic sequence number. A hijacked domain cannot command your devices.

## Architecture

```mermaid
flowchart LR
    subgraph host[Docker host]
        RP[Reverse proxy<br/>TLS] --> WEB[citadel web<br/>UI + API + jobs]
        WEB --- DB[(SQLite)]
        WEB --- FS[(./data bind mounts)]
    end
    T1[Tablet + LVS Sentinel] -- HTTPS polling --> RP
    PC[PC + lvs-installer] -- download .lvsimg --> RP
    PC -- USB / fastboot --> T1
```

| Component | Role |
|---|---|
| `web` | One process: admin UI, device API and, in a background thread, the jobs — per-license image builds (`debugfs`, `e2fsck`, sparse deltas) and the nightly backup. |
| `installer/` | `lvs-installer`, the Go flashing tool. |

## Status

| Milestone | Content | State |
|---|---|---|
| M0 | Prototypes on the device (device owner, setup wizard step, delta images) | done |
| M1 | Skeleton: Docker image, first-run wizard, Owner/Admin, TOTP, passkeys, audit log | 0.1 |
| M2 | Licenses and QR codes, signed protocol ([docs/protocol.md](docs/protocol.md)), Sentinel activation and check-in, device status | **0.2** |
| M3 | Per-license image builds, `.lvsimg`, `lvs-installer`, device profile; end-to-end on a fresh tablet | **0.4** |
| M4 | Revocation lock and unlock: online, signed QR code, one-time code | **0.4** |
| M5 | Kiosk, maintenance with the technician PIN, system commands | **0.4** |
| M6 | Apps from the catalogue, Sentinel self-update | **0.4** |
| M7 | Live channel, diagnostics, logs, screenshots, remote shell, adb tunnel | **0.4** |
| — | Backup and restore, single process and `/healthz`, stackshot, remote screen, file manager, labels and actions on many tablets, sessions, search, first steps, browser tests | **0.4** |
| M8 | Polish, administrator's guide ([EN](docs/guide.md), [IT](docs/guida.md)), release 0.4 | **0.4** |
| — | Instance-ready card, build progress, OS releases and wallpapers from the panel, which image each tablet runs and cleanup, app versions per tablet, licenses in bulk with a printable QR sheet, ntfy alerts, common problems in the guide | **0.5** |
| — | Graphical lvs-installer (Windows, macOS, Linux) and terminal installer; installer sign-in with a code at `/connect`, image download and cache, activation QR at the end; `lvs-installer doctor` | **0.6** |
| — | Image builds faster (base about 4×, license image about 2×: parallel compression, one-pass delta); the installer waits for the tablet to use its license; installer `--scale` for HiDPI screens | **0.6.1** |
| — | License images without copying the 4 GB system (identical result), base archives 3× faster still (ISA-L, parallel checksums); optional `CITADEL_EMBEDDED_NATIVE_LIBS` | **0.6.2** |

## Deploy

Citadel ships as a container image on GitHub Container Registry — no source build needed.
It expects an existing reverse proxy (e.g. Nginx Proxy Manager) for TLS. Copy
[`compose.example.yaml`](compose.example.yaml) and [`.env.example`](.env.example):

```yaml
services:
  web:
    image: ghcr.io/imjstnickdev/lvs-citadel:0.6   # pin a release tag
    command: ["web"]
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data:/data
    networks: [proxy]
    read_only: true
    tmpfs: [/tmp]
    security_opt: [no-new-privileges:true]

networks:
  proxy:
    name: prod-frontend     # your reverse proxy's network
    external: true
```

In the reverse proxy, point your domain at `http://web:8000` and **turn on WebSocket
support** (in Nginx Proxy Manager: *Websockets Support*). Tablets keep a live channel open
(`/api/v1/live`), and the remote screen, file manager, terminal and adb tunnel are
WebSockets too; without it tablets fall back to check-ins every 5 minutes and those pages
do not connect. Keep the proxy's read timeout above 60 s. Run one replica only: live channels, terminals and
tunnels live in the memory of the single `web` process.

Data lives in **bind mounts** under `./data/`: `db/` (database), `keys/` (instance key), `os/`
(OS releases), `apps/` (APK catalogue), `branding/` (wallpaper templates), `builds/`
(`.lvsimg` archives), `backups/`. The container starts as root only to fix the ownership of
`./data`, then drops to an unprivileged user (`PUID`/`PGID`, default `10001`).

**Health.** `GET /healthz` answers `200` with `{"status": "ok", "checks": {...}}` when the
database, the instance key, the background jobs and the free disk space are fine (`"low"`:
under 5 GB free, still `200`), `503` when one of them fails. The image's Docker healthcheck
uses it; point an outside monitor (Uptime Kuma, …) at it too. *Administration → Instance*
shows the same checks with details.

### Backups

*Administration → Backup*: choose a passphrase (at least 12 characters, kept outside Citadel:
it cannot be recovered) and Citadel makes an encrypted backup (AES-256-GCM, scrypt) every
night around 03:00 server time into `data/backups/`, keeping the last 7 (3–30, or off). Each
one is read back and checked after it is written; copy that folder off the server with your
own tools. A backup holds the database, the instance key, the app catalogue, branding and
screenshots; OS releases and built images are left out (re-import and rebuild them).

Restore on a new server: start a fresh Citadel and choose *From a backup* in the first-run
setup, or, with Citadel stopped, `docker compose run --rm web restore /data/backups/<file>`.
The same instance key comes back, so tablets keep trusting the server with no action on
them; they catch up at their next check-in. `citadel backup [--verify FILE]` works from the
command line too (passphrase from `CITADEL_BACKUP_PASSPHRASE` or asked).

### First run

The [administrator's guide](docs/guide.md) ([italiano](docs/guida.md)) covers everyday use:
installing a tablet, the fleet, assistance, maintenance, revocation, users and backups.


1. `docker compose up -d`, then `docker compose logs web`: Citadel prints a **one-time
   setup code** (a new one at every start until the Owner exists).
2. Open the public URL, enter the code, name the instance, confirm its public URL and
   create the **Owner** account. The instance signing key is generated at this point.
3. Optional, from *Your account*: an authenticator app (TOTP) and passkeys.

Passkeys are bound to the public URL's host name: changing the URL later invalidates them.

### Licenses

*Licenses → New license* creates license `0001`, `0002`, …: the number is the device ID.
Its page shows the single-use activation QR code (and a printable sheet). Scan it on the
tablet in the "LVS license" step of Android's setup; the tablet then checks in every
5 minutes and appears under *Devices* with battery, storage, network and versions. To
activate a license again (after a reset or on a replacement tablet), issue a new code.

### Images and apps

1. **OS release.** A release is a folder of partition images + `release.json` (see
   [docs/protocol.md](docs/protocol.md#image-archives-lvsimg) and
   [docs/design.md](docs/design.md#9-images-and-installer)). Zip it with
   `citadel pack-release <folder>` and add it under *Images → OS releases → Add an OS release*
   (Owner): dropped in the page, uploaded in resumable pieces of up to 16 MB (fine behind proxies with a
   request size limit), or downloaded by Citadel from an HTTPS URL, with an optional SHA-256.
   Citadel checks every partition's hash while it extracts it and never replaces an existing
   release. Copying the folder into `data/os/<release>/` still works. *Build base archive*
   makes `base-<release>.lvsimg`, the same for every tablet.
2. **Apps.** Upload APKs under *Apps*: LVS Sentinel (required) and any app to preinstall. The
   newest version of each package is used.
3. **Wallpapers** (optional). Under *Images → Wallpapers* (Owner): a Home and a lock-screen
   picture, an optional font, and the text with the license number placed on a live
   preview. Stored in `data/branding/` (`branding.json`, format in
   `citadel/imaging/wallpaper.py`; editing the files by hand still works).
4. **Device image.** On the license page choose the release and the apps, then *Build image*
   (seconds). Download the `.lvsimg` and flash it with
   [`lvs-installer`](installer/) together with the base archive.

At the first boot Android's setup asks for the license QR code; when setup ends, Sentinel
applies the release's device profile (settings, Home, wallpapers, apps, disabled packages).

Upgrading to 0.6 (from 0.5): change the image tag to `:0.6` and `docker compose pull && docker compose up -d`;
the migration adds the table of connected installers. Nothing else changes.

Upgrading to 0.5 (from 0.4): change the image tag to `:0.5` and `docker compose pull && docker compose up -d`.
Database migrations run by themselves at start; nothing else changes in `compose.yaml` or `.env`.
A new `data/staging/` folder holds OS release packages while they upload. Images built
before 0.5 do not carry their build number, so the tablets running them show the probable
image (matched by release) until they get a new one; for an exact match they also need
LVS Sentinel 0.11.

Upgrading to 0.4 (from 0.2, or from builds of main): database migrations run by themselves at
start. Sessions opened before the update show "Unknown browser" until they are renewed.
The reverse proxy now needs WebSocket support (see [Deploy](#deploy)). The `worker` service is gone — image builds and backups run inside
`web`. Remove `worker` (and the `internal` network) from your `compose.yaml`; if you leave it,
it only logs that it is no longer needed and idles.

Upgrading from 0.1: the instance key changes from Ed25519 to ECDSA P-256 (Android 14
cannot verify Ed25519). The new key is created at the first start of 0.2; no devices
existed before, so nothing needs to be redone.

## Roles

| Role | Can do |
|---|---|
| **Owner** | Everything, including users, instance settings, backups, the terminal and adb tunnels |
| **Admin** | Everything else: licenses, images, apps, commands, remote screen, files, stackshots |

Passwords are hashed with Argon2id. TOTP and passkeys are available to every user. Every
user sees their active sessions (*Your account*) and can end them; the Owner can sign an
Admin out everywhere. Every action goes in the audit log, every line typed in a terminal
included.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
CITADEL_DATA=./data .venv/bin/citadel web     # http://localhost:8000
docker build -t lvs-citadel:dev .
```

Browser tests (`e2e/`) start a real Citadel on a free port and drive it with Playwright in
Chromium and Firefox: every page, wide and narrow, global search, dialogs, labels and actions
on a selection, sessions. A console error, an exception or a CSP violation fails the test;
screenshots of failures go to `e2e-artifacts/`. They run in CI on every push.

```sh
.venv/bin/pip install -e '.[test,e2e]' && .venv/bin/python -m playwright install chromium firefox
.venv/bin/python -m pytest e2e                # E2E_BROWSERS=chromium for one browser
```

Release: push a `vX.Y.Z` tag; GitHub Actions runs the tests and publishes
`ghcr.io/imjstnickdev/lvs-citadel:X.Y.Z` and `:X.Y` for amd64 and arm64.

## Supported hardware

Currently one device: **Lenovo Tab M8 (TB-8505F)** running a LineageOS 21 GSI. Other
devices are out of scope for now.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability and for the known limits
of license enforcement on devices with an unlocked bootloader.

## License

[GNU AGPL-3.0](LICENSE). If you run a modified Citadel as a network service, you must make
your modifications available to its users.
