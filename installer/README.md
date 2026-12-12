# lvs-installer

Flashes an LVS OS image onto a tablet over USB, from the `.lvsimg` archives that LVS Citadel
builds (*Images* → base archive of the OS release; license page → device image). One static
binary for Linux, Windows and macOS; it drives Google's `fastboot` (Android platform-tools),
found next to the binary, in a `platform-tools/` folder beside it, on `PATH` or via `--fastboot`.

```
lvs-installer check  --base base-2026.12.1.lvsimg --device 0001-1.lvsimg
lvs-installer flash  --base base-2026.12.1.lvsimg --device 0001-1.lvsimg            # update: keeps data
lvs-installer flash  --base base-2026.12.1.lvsimg --device 0001-1.lvsimg --mode new # first install: ERASES data
lvs-installer verify --device 0001-1.lvsimg                                         # after boot, USB debugging on
```

What `flash` does:
1. checks both manifests' signatures, that they come from the same Citadel instance and that
   the device image was built on this base;
2. pre-flight on the tablet (bootloader/fastboot mode): exactly one device (or `--serial`),
   fastboot `product` equal to the image's, bootloader **unlocked**, every partition large
   enough;
3. asks for confirmation — in `--mode new` you must type `ERASE <serial>`;
4. unpacks every image (≈ 5 GB) next to the base archive, or in `--workdir`, checking its
   SHA-256 (`check` verifies without writing anything);
5. flashes the base partitions in the release's order, the device delta right after `system`;
6. `--mode new` only: `fastboot -w` (userdata, cache, metadata); then reboots.

`check` and `flash` also show the Citadel URL written into the device image (Citadel 0.5 and
later). A closed release pointing at a Citadel on `localhost` could never activate, so
`flash` refuses it unless `--allow-local-url`; development releases (open USB debugging,
`adb reverse`) may use one. The license page in Citadel shows these commands ready to copy,
with the real file names.

`--skip lk,logo` leaves partitions untouched (never `system`). The archives work fully
offline: flashing never contacts Citadel.

## adb tunnel

```
lvs-installer adb-tunnel --citadel https://citadel.example.org --token lvt_…
adb connect 127.0.0.1:15555        # in another terminal
```

adb to a tablet anywhere, through Citadel: the Owner opens a tunnel on the license page
(Assistance tab; the tablet must be in maintenance with wireless debugging) and gets the token,
shown once (also accepted from `LVS_TUNNEL_TOKEN`). The installer listens on
`127.0.0.1:15555` (`--listen` to change it; not 5555, which adb scans for emulators) and
carries each adb connection over a WebSocket to Citadel, which relays it to the tablet's
adbd. The PC needs the adb key the tablet trusts, as over USB. Ctrl+C stops it on the PC; the
tunnel ends on its own at expiry, at the end of maintenance, after 6 hours without traffic,
or with "Close" on the page.

```
lvs-installer adb-tunnel --citadel https://citadel.example.org --token lvt_… --scrcpy [--control]
```

With `--scrcpy` it also connects adb and opens the tablet's screen with
[scrcpy](https://github.com/Genymobile/scrcpy) (installed on the PC, or `--scrcpy-path`):
H.264, no audio, view only unless `--control` (then mouse and keyboard reach the tablet).
Nothing shows on the tablet. Closing the scrcpy window ends it. Without the installer, the
remote screen is also on the license page in Citadel, in the browser.

Build: `go build -trimpath -ldflags "-s -w" .` (Go ≥ 1.24, no dependencies). CI builds every
platform; tagged releases attach the binaries and their `SHA256SUMS`.
