# What PiLNK needs without sudo (Part B, phase 2, Task 11)

Audit of v1.6.36 (c48971c), 29 Nov 2026. **OKd by AJ 29 Nov; `systemd-journal`: yes.** This is for **new installs only**: the app runs as a
system account `pilnk-svc` with no general sudo. Existing nodes do not change.

## How this was checked

1. **Static:** every `sudo`, `sudo -n`, `priv` and privileged path in `app.py`, `power.py`,
   `release_status.py`, `update.sh`, `bootstrap-selfheal.sh`, `install.sh`, the Remote Assist
   actions and `static/`.
2. **Dynamic:** app.py 1.6.36 run as a plain user (no sudo, no extra groups) under
   `strace -f -e trace=%file,execve`, with every GET route hit (53 routes). Result: **0 real
   permission errors**. The only EACCES/EPERM were Python trying to write `__pycache__` into
   system site-packages, which is harmless. The app's pip self-heal installed missing modules
   with `--user` into the account's own home, as designed.
3. **Limit:** the dynamic run was not on a Pi. It had no `/dev/vchiq`, no SDR dongle and no
   system journal. Those rows come from reading the code and how Raspberry Pi OS sets device
   permissions. They need confirming on the first real `pilnk-svc` card (Task 14 step 2).

## Fixed sudo list (root commands)

| need | today (full or scoped node) | phase 2 (`pilnk-svc`) | reason |
|---|---|---|---|
| `systemctl restart pilnk` | sudoers | **keep** | `update.sh` after an OTA; Remote Assist `restart_pilnk` |
| `systemctl start pilnk`, `stop pilnk` | sudoers | **keep** | same unit; harmless |
| `systemctl start [--no-block] pilnk-audio-build` | sudoers | **keep** | `update.sh` starts the root audio build. It runs signed code only, so it is no longer a route to root |
| `systemctl start pilnk-rootsync` | sudoers | **keep** | lets the app ask root to sync now; runs signed code only |
| `systemctl restart pilnkradio` | sudoers | **keep** | Remote Assist `restart_audio` |
| `systemctl restart readsb`, `dump1090-fa` | sudoers | **keep** | Remote Assist `restart_decoder` (only these two names, an enum) |
| `systemctl reboot` | sudoers | **keep** | Remote Assist `reboot` (needs confirm) |
| `systemctl daemon-reload` | sudoers | **drop** | only `bootstrap-selfheal.sh` calls it, and selfheal steps aside on a switched node. A new install is switched from birth, so rootsync does every reload |
| `sudo -n -l systemctl restart pilnk`, `sudo -n true` | probes | **keep (no entry needed)** | ping fields `ota_restart` / `svc_sudo`; on `pilnk-svc` they report `scoped` |
| `sed -i` on `pilnk.service` (locale lines) | general sudo, full nodes only | **drop** | `install.sh` writes those lines into the unit from the start |
| writing units, udev rules, sudoers | general sudo, unswitched nodes only | **drop** | rootsync renders them from the signed copy |

No other root command was found. The app writes nothing under `/etc`, `/var` or `/usr`.

## Groups

| group | feature | needed? | reason |
|---|---|---|---|
| `video` | System tab vitals and Power card: `vcgencmd get_throttled`, `measure_temp`, Pi 5 `pmic_read_adc` | **yes** | `/dev/vchiq` (and `/dev/vcio` on Pi 5) are `root:video 0660` on Raspberry Pi OS. Without it the Power card falls back to hwmon `rpi_volt` (readable by all) and loses the throttle flags |
| `systemd-journal` | Remote Assist `log_tail` and unit logs (`journalctl -u pilnk`, `-u <unit>`) | **yes (AJ, 29 Nov)** | `pilnk-svc` is a system account (UID < 1000), so its logs go to the system journal, which only root and this group can read. Without it Remote Assist can't read logs. Cost: PiLNK could read every system log on the box (read only) |
| `plugdev` | datalink (VDL2 decoder opens its own dongle) | **no** | the app never opens a dongle (`pilnkradio` runs as root, `readsb` as its own user), and `datalink-install.sh` runs `pilnk-datalink.service` as the owner who installs it, not as `pilnk-svc` (checked in Task 12) |
| `adm`, `dialout`, `gpio`, `i2c`, `sudo` | none | **no** | nothing in the code needs them |

`dmesg` (Remote Assist `dmesg_usb`) is readable without root on Raspberry Pi OS kernels. Where
`kernel.dmesg_restrict=1` (for example Debian x86 kernels), the action already prints "dmesg not
readable without root" instead of failing. `systemd-journal` would let it use `journalctl -k`
later if wanted.

## Reads the app does as data (all world-readable, no change)

`/etc/pilnkradio/config.json` and `/etc/pilnk-datalink/config.json` (written 0644 by their
installers), `/etc/piaware.conf`, `/etc/default/dump1090-fa`, `/etc/os-release`,
`/etc/modprobe.d/blacklist-rtlsdr.conf`, `/run/dump1090-fa/aircraft.json`,
`/run/pilnk-datalink/status.json`, `/var/lib/pilnk/state/*.json`, `/sys/class/thermal`,
`/sys/class/hwmon`, `lsusb`, `timedatectl`.

## Owner-facing effects to check (spec 6.5)

- **Dashboard reboot / restart buttons and Remote Assist `ota_apply`, `set_radio`:** work with
  the list above (`set_radio` talks to the engine on 127.0.0.1:5656, no sudo).
- **Decoder settings under `/etc`:** the app writes none, so nothing to move.
- **PiLNK OS first-boot Wi-Fi and hostname:** run by root at first boot, not by the app. No
  change.
- **The owner's own login keeps its sudo.** Editing `~pilnk-svc/pilnk/config.json` by hand now
  needs `sudo -u pilnk-svc` or the dashboard. FAQ line for Task 14.

## Proposed `pilnk-svc` sudoers (for Task 12)

```
pilnk-svc ALL=(root) NOPASSWD: SYSTEMCTL restart pilnk, SYSTEMCTL start pilnk, SYSTEMCTL stop pilnk, SYSTEMCTL start pilnk-audio-build, SYSTEMCTL start --no-block pilnk-audio-build, SYSTEMCTL start pilnk-rootsync, SYSTEMCTL restart pilnkradio, SYSTEMCTL restart readsb, SYSTEMCTL restart dump1090-fa, SYSTEMCTL reboot
```

That is today's `rootside/sudoers.template` without `daemon-reload`. There is one template: switched
existing nodes get it too and lose `daemon-reload`, which is harmless (self-heal steps aside on a
switched node and rootsync does every reload). Unswitched existing nodes keep the sudoers their
own install wrote, with `daemon-reload`.

## Account

`useradd --system --home-dir /home/pilnk-svc --create-home --shell /usr/sbin/nologin pilnk-svc`,
then `usermod -aG video,systemd-journal pilnk-svc`. Table OKd by AJ 29 Nov.
