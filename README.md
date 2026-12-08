<div align="center">

# LVS Citadel

**Self-hosted control panel for LVS tablets.**
Issue licenses, build a ready-to-flash OS image for every device, and manage the whole fleet remotely.

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Status: design](https://img.shields.io/badge/status-design%20phase-orange.svg)](docs/design.md)
[![Container: ghcr.io](https://img.shields.io/badge/container-ghcr.io-2496ED.svg?logo=docker&logoColor=white)](https://github.com/ImJstNickDev/lvs-citadel/pkgs/container/lvs-citadel)

[Design](docs/design.md) · [Deploy](#deploy) · [Device agent: LVS Sentinel](https://github.com/ImJstNickDev/lvs-sentinel)

</div>

> [!WARNING]
> **Early design phase.** There is no runnable release yet. The architecture is
> described in [docs/design.md](docs/design.md); the first tagged image will be announced in
> [Releases](https://github.com/ImJstNickDev/lvs-citadel/releases).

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

## Deploy

Citadel ships as a container image on GitHub Container Registry — no source build needed.
It expects an existing reverse proxy (e.g. Nginx Proxy Manager) for TLS. Copy
[`compose.example.yaml`](compose.example.yaml) and [`.env.example`](.env.example):

```yaml
services:
  web:
    image: ghcr.io/imjstnickdev/lvs-citadel:0.1   # pin a release tag
    command: ["web"]
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data:/data
    networks: [internal, proxy]

  worker:
    image: ghcr.io/imjstnickdev/lvs-citadel:0.1
    command: ["worker"]
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data:/data
    networks: [internal]

networks:
  internal: {}
  proxy:
    name: prod-frontend     # your reverse proxy's network
    external: true
```

Data lives in **bind mounts** under `./data/` (database, instance keys, OS base images,
app catalog, builds). Back up that folder and you have backed up the instance.

On first start, Citadel prints a **one-time setup code** to its log
(`docker compose logs web`). Open the site, enter the code, and create the Owner account.
The setup wizard stays available until the first user exists.

## Roles

| Role | Can do |
|---|---|
| **Owner** | Everything, including users and instance settings |
| **Admin** | Everything except instance administration |

Passwords are hashed with Argon2id. TOTP and passkeys are available to every user.

## Supported hardware

Currently one device: **Lenovo Tab M8 (TB-8505F)** running a LineageOS 21 GSI. Other
devices are out of scope for now.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability and for the known limits
of license enforcement on devices with an unlocked bootloader.

## License

[GNU AGPL-3.0](LICENSE). If you run a modified Citadel as a network service, you must make
your modifications available to its users.
