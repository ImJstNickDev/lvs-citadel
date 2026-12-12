# LVS Citadel — administrator's guide

For the people who run an LVS tablet fleet from Citadel: from the first start of a new
instance to installing a tablet, the everyday work and getting a tablet out of trouble.
Installing Citadel itself is in the [README](../README.md#deploy); how it works inside is in
[design.md](design.md). [Italiano](guida.md).

- [1. The pieces](#1-the-pieces)
- [2. A new instance](#2-a-new-instance)
- [3. Preparing images](#3-preparing-images)
- [4. Installing a tablet](#4-installing-a-tablet)
- [5. The fleet](#5-the-fleet)
- [6. One tablet](#6-one-tablet)
- [7. Assistance from a distance](#7-assistance-from-a-distance)
- [8. On site: technician PIN and maintenance](#8-on-site-technician-pin-and-maintenance)
- [9. Revoking and unlocking](#9-revoking-and-unlocking)
- [10. Users and sessions](#10-users-and-sessions)
- [11. Backups](#11-backups)
- [12. When something does not work](#12-when-something-does-not-work)

## 1. The pieces

| | What it is |
|---|---|
| **Citadel** | This panel. It issues licenses, builds each tablet's image and sends the tablets their state and commands, all signed with the **instance key**. |
| **LVS Sentinel** | The app inside every tablet. It activates the tablet, applies its settings, carries out Citadel's commands and locks the tablet if its license is revoked. |
| **License** | One per tablet: its number (`0001`, `0002`, …) *is* the tablet's ID, printed on its wallpaper. |
| **LvOS release** | The operating system, the same for every tablet (`2026.12.8`). From it Citadel makes a **base archive**, and for each license a small **tablet image** on top of it. |
| **lvs-installer** | The program for Linux, Windows and macOS that writes the two archives onto a tablet over USB. |

A tablet talks to Citadel on its own: every 5 minutes, and at once through a live channel
while it is online. Nothing needs to be opened on the tablet's network.

## 2. A new instance

1. **First start.** Citadel prints a one-time setup code in its log
   (`docker compose logs web`). Open the public address, type the code, name the instance,
   check its public URL and create the **Owner** account. To move an existing instance to a
   new server, choose *From a backup* instead (§11).
2. **Secure your account** (*Your account*): add a **passkey** (fingerprint, face, security
   key) or an **authenticator app**. Passkeys belong to the address of the instance: if the
   public URL changes later, they must be added again.
3. **Backups** (*Administration → Backup*): choose the passphrase. From then on Citadel makes
   an encrypted backup every night (§11).
4. **Admins** (*Administration → Users*): add the other people. An Admin can do everything
   except users, instance settings, backups, the terminal and adb tunnels.

The **Overview** shows a *First steps* list until everything is done: each step takes you
where it is done. Close it with ✕ when you no longer need it.

The **Instance ready?** card on the Overview checks what tablets depend on: the public URL
(HTTPS with a valid certificate, answering as Citadel: probed every 10 minutes, or with
*Check again*), an OS release and its base archive, LVS Sentinel in the catalogue, wallpapers,
backups, disk space and background jobs. Each problem says what is wrong and links to where it
is fixed; when everything passes it shrinks to one line.

## 3. Preparing images

1. **LvOS release.** You receive it as a package, `lvsos-<release>.zip` (made from the
   release folder with `citadel pack-release <folder>`). Under **Images → OS releases → Add an
   OS release** (Owner) drop it on the page, or paste the address it can be downloaded from.
   The upload goes in pieces and resumes if interrupted: choose the same file again. Citadel
   checks every partition while it extracts it, then the release appears in the list
   (copying the folder into `data/os/<release>/` on the server works too). Press
   *Build base archive*: `base-<release>.lvsimg` (about 1.6 GB) is the same for every tablet
   and is downloaded once per PC. While a build runs, its row shows the step, a bar, the percentage and
   the time left (the browser tab too); *Notify me when it is ready* asks the browser for a
   notification when it ends.
2. **Apps** (**Apps**): upload the APKs, **LVS Sentinel** first (it always goes in), then the
   apps to preinstall. The newest version of each app is the one used.
3. **Wallpapers** (optional): one template per screen plus the tablet's number, written on
   it by Citadel for every image. Under **Images → Wallpapers** (Owner) add a picture for
   the Home screen and one for the lock screen (PNG, JPEG or WebP, ideally 1280 × 800) and,
   if you like, a font. Then write the text (`{license}` becomes the number), click the
   picture where it should go and adjust size, colour, spacing and alignment: the preview
   follows at once, with the number of a real license. Nothing changes until *Save*.
   Without wallpapers the images keep Android's. Build the images again after a change.
4. **The tablet's image.** On the license's page, tab **License → Device image**: choose the
   release and the apps, then *Build image*. It takes a few seconds; the result
   (`0001-N.lvsimg`, tens of MB) appears below, ready to download, with an **Install on the
   tablet** box: the installer for your system, both archives and the commands to copy, with
   the real file names.

The image carries the instance's **public URL**: it is how the tablet finds Citadel. A
closed release (every delivered tablet: USB debugging off) needs a URL the tablet can
reach, so Citadel refuses to build one while the URL is on its own machine (`localhost`,
`127.0.0.1`); only development releases can use such a URL.

The chosen apps are part of the system: they cannot be uninstalled from the tablet, but
they can be updated (§6).

**Which image is on the tablet.** The license's image card says what the tablet runs
("On the tablet: 2026.12.8 · image #22") and the lists mark that image *on the tablet*.
Images built by Citadel 0.5 carry their number and Sentinel 0.11 reports it, so the match
is exact; before that Citadel infers it from the release the tablet reports. When a newer
image of that license is ready, the card says so.

**Space.** Every image is kept until you remove it. *Images → Recent device images → Space*
lists what can go: older images of each license (the newest and the one on the tablet are
kept), failed builds, and base archives no kept image needs (the newest release's is always
kept). *Free …* (Owner) deletes them after a confirmation; the log keeps the list.

## 4. Installing a tablet

**You need**: the tablet with its **bootloader unlocked**, a USB cable, a PC with
[`lvs-installer`](../installer/) and Google's platform-tools, the base archive and the
tablet's image, and the license's activation code (printed sheet or the license page).

1. **License.** *Licenses → New license*: a number, a name (for example the room) and notes.
   The page shows the activation **QR code** and *Print*. For several tablets choose *How
   many* (up to 100): Citadel takes the first free numbers from the one given and `{n}` in
   the name becomes 1, 2, 3… ("Room {n}"); then *Print their QR codes* opens a sheet with six
   codes per A4 page, to cut out. *Licenses → Print codes* does the same with every code not
   used yet.
The easiest way is the **graphical installer**: double click it, choose *Sign in to
Citadel* (or an `.lvsimg` already downloaded, also by dragging it onto the window) and follow
the steps; at the end it shows the activation QR and, when signed in to Citadel, waits until
the tablet uses the license. Text too small (HiDPI screens, Hyprland)? Start it with
`lvs-installer --scale 1.5` or the variable `LVS_INSTALLER_SCALE=1.5` (0.5 to 3). On Windows and macOS the first start asks
for confirmation because the program is not signed (Windows: *More info → Run anyway*;
macOS: right click → *Open*). Linux needs WebKitGTK 4.1; without it use the `-cli` file, which
has the same commands as below. If the tablet is not found open *Settings › Diagnostics* (or
`lvs-installer doctor`). The same steps from the command line:

2. **Fastboot.** Tablet off; hold **Volume down + Power**, release Power at the Lenovo logo,
   keep Volume down until the fastboot screen appears. Connect the cable.
   **The archives.** The simplest way: sign in to Citadel from the PC with a code, and the
   installer downloads the right images by itself (only the first time, then they stay in a
   cache):
   ```
   lvs-installer login citadel.example.org    # shows a code: open citadel.example.org/connect and type it
   lvs-installer flash --license 0001 --mode new
   ```
   The installer's sign-in can download images and show or renew activation codes, lasts 30
   days and is ended from *Your account → Connected installers*. Otherwise download the base archive (*Images*) and the
   tablet's image (license page) into a folder and run the installer there: it finds them
   with no file names.
3. **Check** the archives without writing anything (the box on the license page has these
   commands ready to copy). It also shows the Citadel URL the tablet will use:
   ```
   lvs-installer check --base base-2026.12.8.lvsimg --device 0001-3.lvsimg
   ```
4. **Write.** First installation, **erasing everything on the tablet** (you type
   `ERASE <serial>` to confirm):
   ```
   lvs-installer flash --base base-2026.12.8.lvsimg --device 0001-3.lvsimg --mode new
   ```
   Without `--mode new` the tablet's data is kept: that is how a tablet moves to a new
   release or a new image.
5. **First start.** The tablet restarts into the LVS setup: language, Wi-Fi, then
   **LVS license**: frame the QR code (or type the code). It needs the network to reach
   Citadel. Then date and time, and the screen lock, which the user chooses.
6. When the setup ends, Sentinel applies the profile: settings, Home, wallpapers. The
   tablet appears in **Tablets**, online.

An activation code works once. To activate the same license again (after a factory reset,
or on a replacement tablet), issue a new one: **License → Activation**.

## 5. The fleet

**Tablets** shows a card per tablet: online or not, battery, last contact, network, Sentinel.

- **Labels.** Coloured labels group tablets (floor, client, room…). *Manage labels* creates,
  renames, recolours and deletes them; the chips above the cards filter by label. A tablet
  can have several.
- **Selection.** The box at the top right of a card selects it; once something is selected,
  a click on a card selects too (Shift for a range, Esc to clear). *Select visible* takes
  every card the filter shows.
- **Actions on the selection** (*Action* in the bar at the bottom): message on screen,
  restart, power off, brightness, volume, screen timeout, time zone, Wi-Fi network, install
  or remove an app, kiosk, maintenance. The confirmation says how many tablets it reaches
  and how many are offline: they get it when they reconnect. A page follows the action
  tablet by tablet; *Recent actions* keeps the latest ones.
- **Search** (Ctrl+K, ⌘K on a Mac, or *Search* in the side bar): a tablet by number, name,
  notes, serial or label; labels, apps, users, pages, and actions such as *New license*.
  Enter opens, Ctrl+Enter opens in a new tab.

**App versions on every tablet.** *Apps → On the tablets* shows, for each catalogue app, the
version every active tablet runs (green: current, amber: older, blue: update sent, —: not
installed, ?: not reported yet). The apps with older versions are listed with their tablets:
*Update N* sends the newest version to those tablets, *Update all* does it for every app at
once. Each one is an action on several tablets, followed tablet by tablet (§5).

## 6. One tablet

The license's page has a header with the tablet's live state and **Actions** (restart,
message, screenshot…), then tabs:

| Tab | What is there |
|---|---|
| **Overview** | Device, versions, address, battery and memory history, recent activity |
| **Settings** | Brightness, volume, screen timeout, time zone, Bluetooth name, Wi-Fi networks (add, edit, remove; a change that cuts the tablet off is undone by itself after 10 minutes), Citadel address. **Control**: maintenance, kiosk, technician PIN |
| **Apps** | Every app on the tablet: install or update from the catalogue, remove, enable or disable, open, close, permissions, block uninstall |
| **Assistance** | Remote screen, files, terminal, system log, stackshot, adb tunnel, command history (§7) |
| **Log** | Everything that happened to this tablet, who did it and when |
| **License** | Name and notes, activation, the tablet's image, **Danger zone** (revoke) |

**Kiosk** (*Settings → Control → Kiosk*): off (default), *shortcut* (a web page as an app on
the Home) or *fixed* (the tablet only shows that page, also after a restart). Leaving a
fixed kiosk on site: hold **Volume up + Volume down** for 3 seconds, then the technician PIN.

## 7. Assistance from a distance

All of it under **Assistance**, with the tablet online:

- **Remote screen**: the tablet's screen in the browser. It starts *view only*; turn on
  *Control* to touch, type and use the keys. Nothing appears on the tablet.
- **Files**: the tablet's storage (Download, Pictures, …). Drag files and folders onto the
  page to upload them; download files, or several at once as a zip; rename, move, delete.
- **Terminal** (Owner): a shell on the tablet, with Sentinel's permissions. Every line typed
  goes in the log.
- **System log**: the latest lines, filtered by level or text; *Full log* reads all the apps
  and the system.
- **Stackshot**: for a problem that is hard to catch. The tablet measures itself every half
  second for 15 s, 1 min or 5 min, takes screenshots and collects logs; Citadel turns it into
  a short list of findings. *Download* keeps the whole bundle.
- **adb tunnel** (Owner, tablet in maintenance with wireless debugging): adb and scrcpy from
  a PC anywhere. *Open a tunnel* gives a token, shown once; on the PC:
  ```
  lvs-installer adb-tunnel --citadel https://citadel.example.org --token lvt_… --scrcpy
  ```
- **Screenshot** (*Actions*): a picture of the screen, kept in the tablet's history.

## 8. On site: technician PIN and maintenance

Outside maintenance the tablet is protected: no factory reset, no installs, no changes to
date, language, accounts or system settings, USB only for charging.

- **Technician PIN.** Set it in *Settings → Control → Technician PIN* (per tablet). It reaches
  the tablet only as a hash. After 5 wrong tries the tablet makes you wait before it asks again.
- **Maintenance** lifts the protections for a while: 15 minutes, 1 hour, 1 day, or until it
  is ended; optionally with USB debugging.
  - **On the tablet**: open **LVS Sentinel** (or the *LVS* quick settings tile) →
    *Start maintenance* → PIN.
  - **From Citadel**: *Settings → Control → Maintenance*.
  - It ends at the set time, with *End* in the tablet's notification, or from Citadel.

## 9. Revoking and unlocking

**Revoke** (*License → Danger zone*): at its next contact the tablet locks into a full-screen
lock showing its number, and stays locked offline and after restarts. While it is locked it
contacts Citadel every minute.

**Unlock**, in one of three ways:
- **Online**: *Unlock* on the license's page; the tablet unlocks within a minute.
- **QR code**: the license's page shows an unlock QR code; on the tablet, *Unlock with QR*.
- **Code**: the 12-character code on the same page, typed on the tablet with *Enter the code*.
  Works without network.

## 10. Users and sessions

- **Roles**: one **Owner**, any number of **Admins** (§2). *Administration → Users* adds an
  Admin with a temporary password to hand over, and can reset a password or the second
  factor, disable, delete or sign out a user.
- **Sessions** (*Your account → Active sessions*): where you are signed in, with browser,
  address, how and when. End a session you do not recognise, or *Sign out everywhere else*,
  then change your password. Ending a session also closes a terminal or remote screen it had
  open.
- **Log** (*Log*): every action, sign-ins included, by category, user and tablet, with search.
- **The Owner's password cannot be reset from outside Citadel.** Give the Owner a passkey as
  well as the password, and keep the password in a password manager.

## 11. Backups

- **Every night** around 03:00 Citadel writes an encrypted backup to `data/backups/` and
  checks it by reading it back. *Administration → Backup* sets how many to keep (default 7)
  and lets you make one now and download it. **Copy that folder off the server** with your
  own tools: a backup on the same disk does not survive the disk.
- **The passphrase** opens every backup and cannot be recovered: keep it outside Citadel,
  in a password manager.
- A backup holds licenses, users, the instance key, apps, wallpapers and screenshots. It
  does not hold LvOS releases and built images: copy the releases again, then rebuild.
- **Restore on a new server**: start an empty Citadel, choose *From a backup* in the first
  setup, upload the file and type the passphrase. The instance key comes back with it, so
  the tablets keep trusting Citadel: point the domain at the new server and they reconnect
  on their own. *Test a backup* checks that a file opens, without touching anything.

### Alerts on your phone

*Admin → Alerts* (Owner) sends a notification through [ntfy](https://ntfy.sh) when something
needs you: a tablet offline for longer than a chosen time (1 hour by default), a low
battery, a revoked tablet that is in touch again (lost or stolen?), an image or
release import that failed, a failed nightly backup, little disk space, the public address
not answering, a burst of wrong activation codes. They are **off by default**: turn them on,
paste the topic's URL (for example `https://ntfy.sh/` followed by a name hard to guess, or
your own ntfy server) and, for a protected topic, an access token or a user and password.
That is all: in the ntfy app on your phone, subscribe to the same topic and press *Send a
test*. Each problem arrives once when it starts, never repeated while it lasts; each kind
can be turned off ("back online" starts off). The page lists the last messages and any that
could not be sent.

## 12. When something does not work

On the tablet, the **LVS Sentinel** screen (LVS icon, or the "LVS" quick tile) says why it
cannot reach Citadel and what to do; in maintenance it also shows the details (image number,
address, last attempt, the tablet's date, error code). The same messages appear in the
license step when activation fails.

### Activation and connection

| What the tablet says | What to do |
|---|---|
| *Not connected to any network* | Connect it to Wi-Fi: in the license step with *Wi-Fi*, later in maintenance (§8). |
| *The tablet's date is wrong* | A tablet left flat for long can restart in 1970, and then every certificate looks invalid. Set the date and time, or let it take them from the network, and try again. |
| *Citadel's certificate is not valid* | The reverse proxy must serve a valid HTTPS certificate (e.g. Let's Encrypt) for exactly the domain written in the image; self-signed or for another name does not work. |
| *The name cannot be found* | The domain does not exist yet or this network does not resolve it (the network's DNS, Android's Private DNS). |
| *Does not answer* / *refuses the connection* | Citadel cannot be reached from that network: firewall, port forwarding, proxy down. From a phone on the same network open `https://<domain>/healthz`. |
| *The proxy cannot reach Citadel* | The proxy answers but the container does not: stopped or restarting (`docker compose ps`, `docker compose logs web`). |
| *There is no Citadel at that address* | The domain leads to another service. Fix the proxy, or change *Citadel address* in maintenance. |
| *The answer does not come from this tablet's instance* | The address leads to another Citadel (a test one, say): the tablet trusts only the instance key that built its image. |
| *The code is not valid or has already been used* | The code was reissued or already used: issue a new one (§4). After 5 failures in 10 minutes the *failed activations* alert fires too. |
| *This code belongs to license N* | You scanned another tablet's sheet: each image takes only its own license. |
| *This license has been revoked* | Reactivate it from its page, then issue a new code. |

### Installing (lvs-installer)

| What you see | What to do |
|---|---|
| *found 0 devices* / *not in fastboot mode* | Put the tablet in fastboot as in §4 and plug the cable in again (a direct USB port, not a hub). On Linux, if `fastboot devices` works only with `sudo`, a udev rule for your user is missing: *Settings › Diagnostics → Install the rule*, or `sudo lvs-installer doctor --install-udev`; Windows needs Google's USB driver. |
| *found 2 devices* | Connect one tablet at a time, or use `--serial`. |
| *the image is for …* | The image is for another tablet model. |
| *about 5 GB free needed* | Images are unpacked to a temporary folder: free some space or use `--workdir`. |
| *The tablet is in an intermediate state* | The cable came off midway: run the same command again. |
| *system partition differs* (with `verify`) | The tablet runs another image: install the right one. |
| The tablet asks for the license again after installing | Expected with `--mode new` and after a factory reset: use the license's code (§4). |

### Citadel

| What you see | What to do |
|---|---|
| Tablet offline | Check its Wi-Fi on site. It catches up by itself when it is back: commands wait. |
| Commands always take about 5 minutes while the tablet is online | The live channel is not getting through: the reverse proxy lacks WebSocket support ([README](../README.md#deploy)). |
| Remote screen, files or terminal do not connect | Same cause: WebSockets in the reverse proxy. |
| A Wi-Fi change was *rolled back* | The tablet could not reach Citadel with the new settings for 10 minutes and went back to the old ones, as designed. |
| *Images* warns that the address is local | An image built with `localhost` or a private IP will not reach Citadel outside that network: in *Administration → Instance* set the public URL to the HTTPS domain, then rebuild. |
| A build failed | The message is on the build; often the release folder is incomplete or LVS Sentinel is missing from **Apps**. |
| A release import stopped | Reload the page and pick the same file again: it resumes where it got to. |
| The disk fills up with images | *Images → Space* lists what can go (older images, failed builds, unused base archives); the ones on tablets stay. |
| *Administration → Instance* shows a red check | `/healthz` answers 503 too: database, instance key, background jobs or disk space. Under 5 GB free the disk shows as low, still working. |
| Alerts do not arrive | *Administration → Alerts → Send a test*: the error is below the button. Check that the ntfy app subscribes to the same topic. |
