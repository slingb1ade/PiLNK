"""Is the radio's own RTL-SDR stick actually plugged in?

The radio engine (pilnkradio) is pinned to one stick serial in
/etc/pilnkradio/config.json. When that stick is missing the engine exits and
retries every 5 s, so :5656 never answers and the ping used to say
'not_listening' - which reads like something broke. On a node with one stick
(the one tracking planes) nothing is broken: there is no radio stick.

Read-only, fast, never raises. sysfs and the engine config are both
world-readable; nothing here needs root.
"""
import json
import os
import re
import stat

ENGINE_CFG = '/etc/pilnkradio/config.json'
USB_SYSFS = '/sys/bus/usb/devices'
RTL_IDS = {('0bda', '2832'), ('0bda', '2838')}   # RTL2832U, as the engine opens it
_SERIAL_RE = re.compile(r'[0-9A-Za-z]{1,16}')


def _read_small(path, limit=256):
    try:
        with open(path, 'r', errors='replace') as f:
            return f.read(limit).strip()
    except OSError:
        return None


def rtl_serials(sysfs=USB_SYSFS):
    """Serial of every RTL2832U on the bus ('' if it has none).

    Duplicates are kept: two sticks sharing a serial is exactly the case the
    caller needs to see. None when sysfs can't be listed."""
    try:
        names = sorted(os.listdir(sysfs))
    except OSError:
        return None
    out = []
    for name in names:
        d = os.path.join(sysfs, name)
        vid = _read_small(os.path.join(d, 'idVendor'))
        pid = _read_small(os.path.join(d, 'idProduct'))
        if ((vid or '').lower(), (pid or '').lower()) in RTL_IDS:
            out.append(_read_small(os.path.join(d, 'serial')) or '')
    return out


def configured_serial(path=ENGINE_CFG):
    """The serial the engine waits for, or '' when it can't be read safely.

    Same rules as pilnkradio-install.sh reading config.json: a regular file,
    not a symlink, 64 KB at most, serial-shaped value only."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ''
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return ''
        v = json.loads(os.read(fd, 65537).decode('utf-8')).get('serial', '')
    except Exception:
        return ''
    finally:
        os.close(fd)
    return v if isinstance(v, str) and _SERIAL_RE.fullmatch(v) else ''


def stick_state(cfg_path=ENGINE_CFG, sysfs=USB_SYSFS):
    """present | no_stick | stick_unmatched | unknown"""
    want = configured_serial(cfg_path)
    have = rtl_serials(sysfs)
    if not want or have is None:
        return 'unknown'
    if want in have:
        return 'present'
    # The radio's stick is not on the bus. With at most one RTL stick, that one
    # is the plane tracker's (or there are none): there is no radio stick.
    # With two or more, a stick IS there but not under the serial the radio
    # waits for - usually a new stick still on its factory serial.
    return 'stick_unmatched' if len(have) >= 2 else 'no_stick'


def down_feature(state):
    """sdr_audio value when the engine is not answering on :5656."""
    return state if state in ('no_stick', 'stick_unmatched') else 'not_listening'


def down_message(state):
    """Remote Assist error text when the engine is not answering."""
    if state == 'no_stick':
        return ('no radio stick found - ATC audio needs its own RTL-SDR stick '
                'as well as the one tracking planes')
    if state == 'stick_unmatched':
        return ('a second stick is plugged in, but its serial is not the one '
                'the radio is set to use')
    return ('radio engine not answering on :5656 — no radio dongle, or the '
            'pilnkradio service is stopped')
