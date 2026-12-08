<div align="center">

# LVS Citadel

**Self-hosted control panel for LVS tablets.**
Issue licenses, build a ready-to-flash OS image for every device, and manage the whole fleet remotely.

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![CI](https://github.com/ImJstNickDev/lvs-citadel/actions/workflows/ci.yml/badge.svg)](https://github.com/ImJstNickDev/lvs-citadel/actions/workflows/ci.yml)
[![Status: alpha](https://img.shields.io/badge/status-alpha-orange.svg)](#status)
[![Container: ghcr.io](https://img.shields.io/badge/container-ghcr.io-2496ED.svg?logo=docker&logoColor=white)](https://github.com/ImJstNickDev/lvs-citadel/pkgs/container/lvs-citadel)

[Design](docs/design.md) · [Protocol](docs/protocol.md) · [Deploy](#deploy) · [Device agent: LVS Sentinel](https://github.com/ImJstNickDev/lvs-sentinel)

</div>

> [!WARNING]
> **Alpha.** Release 0.2 issues licenses and activates tablets: printable license QR codes,
> signed activation and check-ins from [LVS Sentinel](https://github.com/ImJstNickDev/lvs-sentinel),
> live device status. Image builds, revocation and remote commands arrive in the next
> milestones — see [Status](#status) and [docs/design.md](docs/design.md).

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
  debugging on demand), app install/update, screenshots, logs and remote shell —
  without a heavy resident agent: devices poll adaptively, nothing listens on the tablet.
- **Signed everything.** Every command and license state is signed by the instance key
  with a monotonic sequence number. A hijacked domain cannot command your devices.

## Architecture

```mermaid
flowchart LR
    subgraph host[Docker host]
        RP[Reverse proxy<br/>TLS] --> WEB[citadel web<br/>FastAPI + htmx]
        WEB --- DB[(SQLite)]
        WEB --- W[citadel worker<br/>image builds]
        W --- FS[(./data bind mounts)]
    end
    T1[Tablet + LVS Sentinel] -- HTTPS polling --> RP
    PC[PC + lvs-installer] -- download .lvsimg --> RP
    PC -- USB / fastboot --> T1
```

| Component | Role |
|---|---|
| `web` | Admin UI and device API. The only service reachable from outside the project network. |
| `worker` | Builds per-license images (`debugfs`, `e2fsck`, sparse deltas). Internal network only. |
| `installer/` | `lvs-installer`, the Go flashing tool. |

## Status

| Milestone | Content | State |
|---|---|---|
| M0 | Prototypes on the device (device owner, setup wizard step, delta images) | done |
| M1 | Skeleton: Docker image, first-run wizard, Owner/Admin, TOTP, passkeys, audit log | 0.1 |
| M2 | Licenses and QR codes, signed protocol ([docs/protocol.md](docs/protocol.md)), Sentinel activation and check-in, device status | **0.2** |
| M3 | Per-license image builds, `.lvsimg`, `lvs-installer`; end-to-end on a fresh tablet | next |
| M4–M8 | Revocation and unlock, kiosk and maintenance, apps, diagnostics, shell | planned |

## Deploy

Citadel ships as a container image on GitHub Container Registry — no source build needed.
It expects an existing reverse proxy (e.g. Nginx Proxy Manager) for TLS. Copy
[`compose.example.yaml`](compose.example.yaml) and [`.env.example`](.env.example):

```yaml
services:
  web:
    image: ghcr.io/imjstnickdev/lvs-citadel:0.2   # pin a release tag
    command: ["web"]
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data:/data
    networks: [internal, proxy]
    read_only: true
    tmpfs: [/tmp]
    security_opt: [no-new-privileges:true]

  worker:
    image: ghcr.io/imjstnickdev/lvs-citadel:0.2
    command: ["worker"]
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data:/data
    networks: [internal]
    read_only: true
    tmpfs: [/tmp]
    security_opt: [no-new-privileges:true]
    healthcheck:
      disable: true

networks:
  internal: {}
  proxy:
    name: prod-frontend     # your reverse proxy's network
    external: true
```

In the reverse proxy, point your domain at `http://web:8000` (WebSockets not needed).

Data lives in **bind mounts** under `./data/` (database, instance keys, OS base images,
app catalog, builds). The container starts as root only to fix the ownership of `./data`,
then drops to an unprivileged user (`PUID`/`PGID`, default `10001`). Back up that folder
and you have backed up the instance — `data/keys/` above all: tablets trust only that key.

### First run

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

Upgrading from 0.1: the instance key changes from Ed25519 to ECDSA P-256 (Android 14
cannot verify Ed25519). The new key is created at the first start of 0.2; no devices
existed before, so nothing needs to be redone.

## Roles

| Role | Can do |
|---|---|
| **Owner** | Everything, including users and instance settings |
| **Admin** | Everything except instance administration |

Passwords are hashed with Argon2id. TOTP and passkeys are available to every user.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
CITADEL_DATA=./data .venv/bin/citadel web     # http://localhost:8000
docker build -t lvs-citadel:dev .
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
