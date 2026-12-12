# lvs-installer

Flashes an LVS OS image onto a tablet over USB, from the `.lvsimg` archives that LVS Citadel
builds (*Images* → base archive of the OS release; license page → device image). One static
binary for Linux, Windows and macOS; it drives Google's `fastboot` (Android platform-tools),
found via `--fastboot`, next to the binary, in a `platform-tools/` folder beside it, in the copy
`lvs-installer platform-tools` downloads, or on `PATH`. lvs-installer does not ship fastboot:
`platform-tools` fetches Google's release 37.0.1 (the one the TB-8505F was flashed with) from
dl.google.com, checks its SHA-256 and keeps fastboot and adb in the installer's data folder.

```
lvs-installer check  --base base-2026.12.1.lvsimg --device 0001-1.lvsimg
lvs-installer flash  --base base-2026.12.1.lvsimg --device 0001-1.lvsimg            # update: keeps data
lvs-installer flash  --base base-2026.12.1.lvsimg --device 0001-1.lvsimg --mode new # first install: ERASES data
lvs-installer verify --device 0001-1.lvsimg                                         # after boot, USB debugging on
```

### Graphical

`lvs-installer` with no command opens the graphical installer: sign in to Citadel or pick an
`.lvsimg` (also by dragging it onto the window), keep or erase the tablet's data, connect the
tablet, write it (each step's circle fills up as it goes), and at the end the activation QR;
when signed in, the installer then waits for the tablet and shows the moment it uses the
license (model, serial, time). *Settings* has the Citadel account, the
cache, diagnostics, the fastboot program (download Google's platform-tools with one click),
the history of installs with fastboot's output, and the language (Italian, English).

Text too small (HiDPI screens with fractional scaling, e.g. Hyprland)? Start it with
`lvs-installer --scale 1.5`, or set `LVS_INSTALLER_SCALE=1.5` (a decimal comma works too):
the window and everything in it grow by that factor. Values from 0.5 to 3 are tested; up to 5
is accepted. With a large scale the window is kept within the screen.

Release files:

| File | |
|---|---|
| `lvs-installer-windows-amd64.exe` | Windows 10/11 (WebView2, already there on current Windows) |
| `lvs-installer-darwin-arm64`, `-darwin-amd64` | macOS (Apple silicon, Intel) |
| `lvs-installer-linux-amd64`, `-linux-arm64` | Linux desktop: needs WebKitGTK 4.1 (`libwebkit2gtk-4.1`) |
| `lvs-installer-linux-amd64-cli`, `-linux-arm64-cli` | Linux without a desktop or WebKitGTK: same commands and TUI, no window |

The binaries are not signed: the first time, Windows SmartScreen asks *More info → Run
anyway*, macOS wants a right click → *Open* (or `xattr -d com.apple.quarantine` on the file).
Without a display, or as root, the graphical build starts the terminal installer instead.
The Windows build is a windowed program; started from cmd or PowerShell it prints to that
console, but the prompt comes back at once (use `start /wait lvs-installer ...` to wait).

### Checking the computer

```
lvs-installer doctor                      # fastboot, USB permissions, tablet, free space, Citadel
sudo lvs-installer doctor --install-udev  # Linux: tablets in fastboot mode usable without sudo
```

The udev rule (`/etc/udev/rules.d/51-lvs-installer.rules`) gives the logged-in user any USB
device in fastboot mode; recent systemd (258+) and the android-udev package already do. In the
graphical installer it is the *Install the rule* button in *Settings › Diagnostics*, which asks
for the administrator password.

### Interactive

`lvs-installer --tui` starts the interactive installer in the terminal (it is also what no
command starts without a display): it lists the images found here and, after signing in, the ones on Citadel; asks
whether to keep the tablet's data; waits for the tablet in fastboot mode and checks it; asks
to type `ERASE` before a new install; then shows each step with its progress and fastboot's
output. Options such as `--fastboot`, `--serial`, `--workdir` work there too. The sign-in
address is a link in terminals that support it (nothing opens by itself).

### Without file names

Run in a folder that holds the archives (or with them next to the program), the installer
finds them by itself: `lvs-installer check`, `lvs-installer flash --mode new`. With images of
several licenses in the folder, pick one with `--license 0001`.

It can also fetch them from Citadel. Sign in once with a code, like a TV app:

```
lvs-installer login citadel.example.org   # shows a code: open citadel.example.org/connect and type it
lvs-installer images                      # the newest image of every license
lvs-installer flash --license 0001 --mode new
```

`--license` uses the license's newest image on Citadel: if it is not in the folder or in the
cache it is downloaded (with the base archive of its release) into the user's cache folder
(`~/.cache/lvs-installer/<citadel>/` on Linux, `%LocalAppData%\lvs-installer\` on Windows,
`~/Library/Caches/lvs-installer/` on macOS), resuming an interrupted download and checking the
SHA-256 Citadel gives. `lvs-installer download --license 0001 [--dir D]` only downloads.

The sign-in is allowed on Citadel by a signed-in user, who sees which computer is asking. It
can only list and download images, lasts 30 days, and is listed under *Your account →
Connected installers*, where it can be ended; `lvs-installer logout` ends it from the PC. It
is kept in the user's config folder (`citadel.json`, readable by the user only).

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
