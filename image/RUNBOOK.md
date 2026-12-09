# PiLNK sterile image: build, check, test

Follow top to bottom. Every block says which machine to type it on.
Nothing here holds a password or key. Use a spare card for the build, never the Pi4's own card.

## 1. Flash the build card

You need Raspberry Pi OS Lite (64-bit), **Trixie**, as the `.img.xz` from raspberrypi.com
(Software, operating system images). Keep it as `.img.xz`; Inkpot writes it as it is.

**Laptop**: open Inkpot 0.8 (or newer) and set up the card in **Inscribe**:

- **Settings:** pick the **Build card** setup. The first time, use **Edit setups…**: Inkpot offers a ready-made
  Build card (host name `pilnk-build`, user `pilnk`, SSH on, Ethernet only). Type a temporary password twice
  (you will never reuse it), then **Save setup**.
- Network: **Ethernet only. Do not set Wi-Fi in the setup.**
  The build card must never join your Wi-Fi: NetworkManager would record your access point
  (`seen-bssids`), and sterilise can only delete what it knows to look for.
- Choose the Trixie `.img.xz`. The line under **Settings:** should say **Settings can be added.**
- Tick the card and Inscribe. The confirm dialog shows the card with `→ pilnk-build`.

Expect: the card's row reads **✓ written, verified, settings added (pilnk-build)**. Inkpot reads the settings
back from the card before it says so. It keeps only the password's hash, in `user-data`; sterilise deletes
`user-data` and the cloud-init state later.

If the row says **settings NOT added**, the card is written but has no settings: open **Card settings**, pick
**Build card**, tick the card and **Apply settings**. Expect **✓ settings added (pilnk-build)**.
Eject the card.

Put the card in the Pi4, plug in the network cable, and power on.

Expect: `ssh pilnk@pilnk-build.local` asks for the temporary password and logs in.

If ssh stops with `REMOTE HOST IDENTIFICATION HAS CHANGED`, that is this new card's new keys under the old
name, not an attack. **Laptop**: forget the old keys, then ssh again and answer `yes`:

```
ssh-keygen -f ~/.ssh/known_hosts -R pilnk-build.local
```

## 2. Clone PiLNK

The image is built from `main`, the same code every node runs. (Until release 1.6.24 the image work
lived on a branch and came as patches. It is all on `main` now, so there is nothing to apply.)

**Pi4 (build card)**: bring Pi OS up to date first, then reboot (a new kernel needs it):

```
sudo apt update && sudo apt full-upgrade -y
sudo reboot
```

Expect: the SSH session drops. Wait a minute, then `ssh pilnk@pilnk-build.local` again.

**Pi4 (build card)**:

```
sudo apt install -y git
git clone https://github.com/slingb1ade/PiLNK.git ~/pilnk
git -C ~/pilnk log --oneline -1
cat ~/pilnk/VERSION
```

Expect: the newest release commit (`Release v1.6.24 ...` or later) and its version number.
Note both down: that is the release this image carries.

Three things matter here:

- **Build only from a signed release.** This clone (`~/pilnk`) is the build card's tool. The build
  installs PiLNK for the `pilnk-svc` account in `/home/pilnk-svc/pilnk`, and root's own signed copy in
  `/var/lib/pilnk`, both from the newest signed release. It refuses unless this clone is at exactly that
  release's commit. If `main` has moved on since the last release, the build prints the commit to use:
  `git -C ~/pilnk checkout --detach <commit>`, then run the build again.
- **The app stays on `main`.** First boot then runs the normal self-update, and on a test card the log
  (`/var/log/pilnk-firstboot.log`) reads `update: ok`.
- **Never run `git config user.name` or `user.email` in the clone.** Nothing is committed on the Pi, so no
  identity is needed, and a stored one would sit in `.git/config` on every card.
  (Sterilise also removes any `[user]` section and its check fails if one is left, as a second guard.)

## 3. Build

**Pi4 (build card)**: unplug every SDR dongle (RTL-SDR and Airspy) first. Then:

```
sudo apt install -y cloud-guest-utils dnsmasq-base
bash ~/pilnk/image/pilnk-image-build.sh
```

It refuses, and says why, if: the user is not `pilnk`, the OS is not Trixie, it is not 64-bit,
a dongle is plugged in, the card has a Wi-Fi network saved or has ever joined one (write the card
again with the Build card setup on Ethernet only), `growpart` or `dnsmasq-base` (the Wi-Fi setup
hotspot needs it) is missing, or it is not run from `~/pilnk`.
It creates the `pilnk-svc` account and installs PiLNK for it without starting it. Root's signed copy is
filled and switched from birth, but **held** (`/var/lib/pilnk/state/image-hold`): nothing of root's runs on
the build card, and first boot lifts the hold. The ATC audio engine is built by root from that copy.
The first-boot and Wi-Fi setup units are installed **disabled**, from root's signed copy.
After the install it also refuses, and changes nothing more, if root's copy did not switch (the card could
not reach pilnk.io and GitHub), or the release is not this clone's commit (see section 2).
The login user `pilnk` is unchanged; it keeps its sudo. PiLNK itself runs as `pilnk-svc`, which has none.

Expect: ends with "Build done from signed release X.Y.Z (<commit>)", "Root's copy is held until first boot"
and "Next step:  sudo bash image/pilnk-sterilise.sh". PiLNK is not running.

## 4. Denylist (private strings only)

**Laptop**: make a plain text file, one string per line, `#` lines are comments:

```
mkdir -p ~/.config/pilnk
nano ~/.config/pilnk/denylist
```

Put in strings that are private to you: your home Wi-Fi name, your street, your personal email,
your tailnet name. Do **not** put public project names (PiLNK, your GitHub handle): they are in
the public code and in `.git/config` on purpose. No passwords. This file stays on the laptop, never on the Pi, never committed.

Expect: `wc -l ~/.config/pilnk/denylist` shows a few lines.

## 5. Sterilise

**Pi4 (build card)**: from the SSH session:

```
cd ~/pilnk
sudo bash image/pilnk-sterilise.sh
```

Pi OS gives the first user passwordless sudo, so no password prompt. What happens:

- It runs a pre-check first. If that fails, your **session stays open** and it prints where the log is
  (`/run/pilnk-sterilise.log`). Read it, fix, run again.
- If the pre-check passes, it moves itself out of your session. Your SSH session **closes** within a
  minute or two. Then it stops the network, wipes the traces, and **zero-fills the free space**
  (it writes zeros until the card is full, then deletes them). That is the slow part. Then it runs the
  check again and **powers the Pi off**.

How long the zero-fill takes depends on the card size and speed (about 10–20 MB/s on a Pi4):

| Card  | Zero-fill, roughly |
|-------|--------------------|
| 16 GB | 10–20 minutes      |
| 32 GB | 25–45 minutes      |
| 64 GB | 60–100 minutes     |

Use a 16 or 32 GB card for the build if you can; Inkpot shrinks the image anyway.

How to tell it is still working: the Pi's **green activity LED flickers** (or stays mostly on) the whole
time it writes. When it is done, the Pi powers off and the green LED goes dark (the red power LED may stay on).

A dark green LED does not prove it finished: a Pi 4 that is on but stuck looks the same (run 4, 13 Nov: the
card stopped taking writes part way through the zero-fill and the LED simply went dark). Wait at least the
time in the table, then pull the power. The proof comes on the laptop: only a finished run writes
`pilnk-sterile.ok` to the boot partition, and the verifier (section 7) fails with `sterilise-unfinished`
when it is missing.

Expect: the session drops, the green LED flickers for a while, then goes dark.

**If the Pi is still on after 2 hours** and the green LED has stopped flickering for 10 minutes or more,
the final check failed (nobody can log in any more, so it never powers off). If a screen is plugged into
the Pi's HDMI port, the console shows the failed check ids. Pull the power and put the card in the laptop.
**Never boot it again.** On the laptop, read `pilnk-sterilise-failed.txt` on the boot partition (ids and
paths only), and run the verifier (section 7) on the card. Do not pull the power while the LED is still
flickering: that stops the zero-fill half way and the card has to be built again.

Expect: either the Pi is off, or you have `pilnk-sterilise-failed.txt` telling you which check failed.

## 6. Save the image

**Laptop**: put the card in the laptop, open Inkpot 0.8, choose "Save to image", pick the card,
leave Shrink and Compress on, save it as `~/Downloads/pilnk-images/pilnk-sterile.img` (make the folder first: `mkdir -p ~/Downloads/pilnk-images`;
the disk needs room for the full card size). Type the name ending in `.img`: with Compress on, Inkpot adds `.xz` itself.
In the save dialog, click through to the `Downloads/pilnk-images` folder and type only the file name: Inkpot runs as root, so a typed `~/`
may not mean your home folder. Don't keep Inkpot's default name either: it is the same as any other card saved today.

Expect: "Saved ... card -> pilnk-sterile.img.xz (...), sha256 saved". A `.sha256` file sits next to it.

## 7. Verify

**Laptop**: decompress (keep the `.xz`):

```
cd ~/Downloads/pilnk-images
xz -dk pilnk-sterile.img.xz
```

Expect: `pilnk-sterile.img` appears next to it.

The verifier runs from a clone of `main` on the laptop. **Laptop**: make it, or bring it up to date:

```
[ -d ~/pilnk-main ] || git clone https://github.com/slingb1ade/PiLNK.git ~/pilnk-main
git -C ~/pilnk-main pull --ff-only
git -C ~/pilnk-main log --oneline -1
```

Expect: the same release commit you noted on the build card in section 2.

**Laptop**: run the verifier on the raw image:

```
cd ~/pilnk-main
sudo bash image/pilnk-image-verify.sh ~/Downloads/pilnk-images/pilnk-sterile.img --denylist ~/.config/pilnk/denylist
```

Expect: it ends with `CLEAN: no rule failures, no raw-image hits`.

To check a card still in the laptop instead of an image file: first find it.

```
lsblk -o NAME,SIZE,MODEL,TRAN
```

Confirm the card's name and size (for example `sdb`, 32G, a USB reader) **before** you type any `/dev/sdX` command.
The system disk is the one holding `/`; never use it. Then use that name in place of `/dev/sdX`
(the verifier opens it read-only):

```
cd ~/pilnk-main
sudo bash image/pilnk-image-verify.sh /dev/sdX --denylist ~/.config/pilnk/denylist
```

Expect: the same `CLEAN` line.

What the lines mean:

- `CLEAN` line at the end: nothing found. The image is OK to test.
- `HIT <id> at <path>` or `at offset N (free space ...)`: a trace was found. **Do not give the image to anyone.**
  It prints where, never the secret itself. `deny#N` is line N of your denylist. Fix it on the build card
  (or note it) and rebuild.
- `SKIP ... (public PiLNK file)`: a denylist string sits inside an unchanged PiLNK file that is already public. Not a failure.
- `SKIP ... (unmodified Debian package file)`: a key-shaped string or a denylist word inside a stock Debian file,
  byte for byte as the package shipped it (its md5 matches the package's list). Python's compiled `.pyc` files count
  too when their `.py` is such a file and the `.pyc` was built from it as it is now. Not a failure: it is public text,
  not something the build wrote.
- `FAIL sterilise-unfinished`: the boot partition has no `pilnk-sterile.ok`, so sterilise never reached the
  end of its final check (it stalled, lost power, or was stopped). Whatever else looks clean, **do not use the
  image**: erase the build card and build it again from section 1.
- `FAIL zero-fill-short` or `FAIL zero-fill-rm` (in the sterilise log or the failure file): the zero-fill
  stopped before the card was full, or its fill file could not be deleted. Same answer: build again.
- The last line `NOT CLEAN` means at least one HIT or FAIL.

## 8. Test matrix

Write the image to two test cards with Inkpot. Tick each box on **both a Pi 4 and a Pi 5** where it applies.

The first boot of any card bigger than the image **reboots once** by itself, a minute or so in: it grows
the root partition to fill the card, then restarts. That is expected; the second boot carries on.

**Auto-update.** A card built from `main` updates itself like any node: on its first boot, and later from
the app whenever pilnk.io lists a newer version than the card's own `VERSION` (auto-update is on by default).

**Pi4 / Pi5 (test card)**:

- [ ] Pi4, no cable, dongle in: the `PiLNK-Setup-XXXX` hotspot appears (open, no password).
- [ ] Phone joins it and the setup page opens (or browse to `http://10.42.0.1`). tar1090's web server
  (lighttpd) is stopped while the hotspot is up and started again after: once the Pi is on your Wi-Fi,
  `http://pilnk-XXXX.local/tar1090` works again.
- [ ] A wrong Wi-Fi password: the hotspot comes back with its error message. Whatever happens, read the card
  afterwards on the laptop: `sudo bash card-identity.sh /dev/sdX` ends with the Wi-Fi setup events from
  `/var/log/pilnk-wifi-setup.log` (events and counts only, never a network name or password). Wait a minute
  after the last step before pulling the power.
- [ ] The right password: the Pi joins your Wi-Fi.
- [ ] The pairing code shows.
- [ ] Claim it with a test account: aircraft come in.
- [ ] Pi5 on a cable: no hotspot, and the pairing code shows.
- [ ] Two cards, two nodes: different machine IDs and SSH host keys, and two separate pending nodes on pilnk.io.
  The hostname comes from the Pi's own serial (`pilnk-` + last 4 hex), so two cards in the **same** Pi both get
  the same hostname by design; different hostnames need two different Pis. Read each card on the laptop with
  `sudo bash card-identity.sh /dev/sdX` (prints public facts only).
- [ ] Power cut mid first boot: run `bash cut-timer.sh` on the laptop, power the Pi on, pull the power when it
  says PULL (it waits for the new hostname, then 4 s, which lands inside the receiver stage). Then boot again
  and let it finish: all six markers, `first boot: complete`, a pairing code. Check the card first: a
  `filesystem: UNCLEAN` read is expected, and the last ~30 s of writes may not show until the Pi replays the journal.
- [ ] A bigger card than the image: the first boot rebooted once, and the root partition grew to fill it.
- [ ] Wi-Fi node, whole-house power cut (Pi and router off, router back slower than the Pi): within about
  half an hour of the router coming back the Pi rejoins your Wi-Fi by itself and `PiLNK-Setup` goes away.
  If the house internet cannot go off during this run, leave the box open and do the whole-house cut
  another day on the same cards.

Expect: every box ticked on Pi4 and Pi5, or a note of what failed.

**First-real-run watch list** (things the tests could not prove; look for them on the first boot):

- [ ] Is the hotspot really **open** (no password prompt on the phone)?
- [ ] Switching from hotspot to client: how long until the Pi is on your Wi-Fi? Does a failed join rescan and bring the hotspot back in reasonable time?
- [ ] Does Android / iOS open the setup page by itself? If not, `http://10.42.0.1` still works (note which).
- [ ] Does `pilnk-XXXX.local` resolve on first boot (avahi)? Try it from the laptop.
- [ ] Did `growpart` grow `/dev/root`? `lsblk` and `df -h /` after first boot.
- [ ] Swap came back: sterilise deletes `/var/swap` (it held build-time memory), and rpi-swap makes a new one at boot.
  `swapon --show` lists `/dev/zram0`, and `ls -l /var/swap` shows a file again.
- [ ] After sterilise, are there any shell history or login records on the card? (The verifier covers this, but also look at `wtmpdb` and `last` on a booted test card.)
- [ ] Read the stage-2 log: `sudo cat /var/log/pilnk-firstboot.log` after first boot. Every stage should say done.
- [ ] Any `HIT` inside package files on a stock image (a Debian file with a key-shaped string)? Note the path so it can be added as a known stock file.

Expect: each item answered yes, or written down.

## 9. Clean up

**Laptop**: open pilnk.io and remove the test nodes and the test account claims
(Admin, Nodes, delete). Wipe or reuse the test cards.

Expect: no test nodes left in your node list.

## 10. Raspberry Pi Imager list

Owners who use Raspberry Pi Imager 2.0 or newer can write PiLNK OS from Imager and fill in its settings
(Wi-Fi, user, SSH, host name, time zone); PiLNK OS applies those settings on its first boot. Imager 1.x
does not handle these settings: it is not supported. The script is in the laptop's clone of `main`
(section 7).

**Before the release: test an Imager card.** **Laptop**, in the folder that holds the tested image:

```
python3 ~/pilnk-main/image/make-imager-list.py --local pilnk-sterile.img.xz pilnk-test.rpi-imager-manifest
```

Expect: "wrote pilnk-test.rpi-imager-manifest: PiLNK OS test build (not a release), ...". The list points
at the image on this laptop (a `file://` path), so it only works here: **never publish it**.

In Imager: **App Options** (bottom left), next to **Content Repository** select **Edit**, **Use custom file**,
pick `pilnk-test.rpi-imager-manifest`, then **Apply & Restart**. Imager goes back to the **Device** tab:
pick the Pi, then PiLNK OS, then the card, and fill in the settings: Wi-Fi, a user with a password,
SSH by password. Write the card, put it in the Pi, power on.

- [ ] The Pi joins the Wi-Fi set in Imager (no `PiLNK-Setup` hotspot).
- [ ] `ssh <user>@<host name>.local` asks for the password set in Imager and logs in.
- [ ] The host name and time zone are the ones set in Imager.
- [ ] The dashboard opens and the pairing code shows.

Afterwards, put Imager back on its own list: **App Options**, **Content Repository**, **Edit**,
**Raspberry Pi (default)**, **Apply & Restart**.

**After the release is published** (the `.img.xz` is on the GitHub Release and `https://pilnk.io/pilnk-os.json`
names it), make the public list. **Laptop**, in the folder that holds the released `.img.xz`:

```
curl -fsSLo pilnk-os.json https://pilnk.io/pilnk-os.json
python3 ~/pilnk-main/image/make-imager-list.py pilnk-os.json PiLNK-OS-<version>.img.xz os_list.json
```

Expect: "wrote os_list.json: PiLNK OS <version>, ... bytes extracted, sha256 ...". It refuses (and writes
nothing) if the `.img.xz` is not the exact file `pilnk-os.json` describes, if the release is not marked
released, or if `pilnk-os.json` lists a board it does not know.

Put `os_list.json` on pilnk.io at `public_html/imager/os_list.json` (sitegit commit), then open
`https://pilnk.io/imager/os_list.json` and check it shows the new version. Owners add that address once
in Imager (**App Options**, **Content Repository**, **Edit**, **Use custom URL**).
