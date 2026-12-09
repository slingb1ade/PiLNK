#!/usr/bin/env python3
"""Build Raspberry Pi Imager's OS list for a PiLNK OS release (#816).

    python3 make-imager-list.py pilnk-os.json PiLNK-OS-<version>.img.xz os_list.json
    python3 make-imager-list.py --local pilnk-sterile.img.xz pilnk-test.rpi-imager-manifest

pilnk-os.json is the file published at https://pilnk.io/pilnk-os.json for this release.
The .img.xz must be the very file on the GitHub Release (its size and sha256 are checked
against pilnk-os.json). The image is decompressed once, streaming, to get the size and
sha256 Imager checks after writing. Nothing is written unless every check passes.

--local makes a test list for an image that is not released yet: the image stays on this
computer (a file:// address). Open it in Imager 2.0 or newer: App Options, Content Repository,
Edit, Use custom file. Never publish it.
"""
import datetime
import hashlib
import json
import lzma
import os
import pathlib
import sys

BOARD_TAGS = {"Raspberry Pi 4": "pi4-64bit", "Raspberry Pi 5": "pi5-64bit"}
# A custom list replaces Imager's own, and Imager fills its Device page from the list's
# imager.devices. These two are copied from Imager's own list
# (downloads.raspberrypi.com/os_list_imagingutility_v4.json, 9 Dec 2026).
IMAGER_DEVICES = {
    "Raspberry Pi 4": {
        "name": "Raspberry Pi 4",
        "tags": ["pi4-64bit", "pi4-32bit"],
        "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_4.png",
        "description": "Raspberry Pi 4 Model B, 400, and Compute Module 4 / 4S",
        "matching_type": "inclusive",
        "capabilities": [],
    },
    "Raspberry Pi 5": {
        "name": "Raspberry Pi 5",
        "tags": ["pi5-64bit", "pi5-32bit"],
        "icon": "https://downloads.raspberrypi.com/imager/icons/RPi_5.png",
        "description": "Raspberry Pi 5, 500 / 500+, and Compute Module 5",
        "matching_type": "exclusive",
        "capabilities": [],
    },
}
ICON = "https://pilnk.io/logo.png"
WEBSITE = "https://pilnk.io/download"
CHUNK = 1 << 20
LOCAL_EXT = ".rpi-imager-manifest"


class ListError(Exception):
    pass


def build_entry(pilnk_os, extract_size, extract_sha256):
    boards = pilnk_os.get("boards") or []
    unknown = [b for b in boards if b not in BOARD_TAGS]
    if unknown or not boards:
        raise ListError("unknown or missing board in pilnk-os.json: %s" % (unknown or "none"))
    img = pilnk_os["image"]
    return {
        "name": "PiLNK OS",
        "description": "PiLNK OS %s: an aircraft tracking and air band radio node, ready to run."
                       % pilnk_os["version"],
        "icon": ICON,
        "url": img["url"],
        "extract_size": int(extract_size),
        "extract_sha256": extract_sha256,
        "image_download_size": int(img["size_bytes"]),
        "image_download_sha256": img["sha256"],
        "release_date": pilnk_os["date"],
        "devices": [BOARD_TAGS[b] for b in boards],
        "init_format": "cloudinit-rpi",
        "capabilities": ["passwordless_sudo"],
        "architecture": "armv8",
        "website": WEBSITE,
    }


def _measure(img_xz):
    """(download size, download sha256, extracted size, extracted sha256), streaming."""
    dl = hashlib.sha256()
    ex = hashlib.sha256()
    dsize = esize = 0
    dec = lzma.LZMADecompressor()
    with open(img_xz, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            dsize += len(chunk)
            dl.update(chunk)
            while chunk:
                if dec.eof:  # next xz stream (after optional zero padding)
                    chunk = chunk.lstrip(b"\0")
                    if not chunk:
                        break
                    dec = lzma.LZMADecompressor()
                try:
                    data = dec.decompress(chunk)
                except (lzma.LZMAError, EOFError):
                    raise ListError("the .img.xz is damaged")
                esize += len(data)
                ex.update(data)
                chunk = dec.unused_data if dec.eof else b""
    if not dec.eof:
        raise ListError("the .img.xz is cut short")
    return dsize, dl.hexdigest(), esize, ex.hexdigest()


def build_list(pilnk_os, entry):
    """The whole list: Imager's device entries for the boards, then the one OS entry."""
    return {"imager": {"devices": [IMAGER_DEVICES[b] for b in pilnk_os["boards"]]},
            "os_list": [entry]}


def _write(out, data):
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, out)


def _local_os(img_xz, dsize, dsha):
    """A stand-in pilnk-os.json for an image that is only on this computer."""
    return {
        "released": True,
        "version": "test build (not a release)",
        "date": datetime.date.today().isoformat(),
        "boards": ["Raspberry Pi 4", "Raspberry Pi 5"],
        "image": {"url": pathlib.Path(os.path.abspath(img_xz)).as_uri(),
                  "size_bytes": dsize, "sha256": dsha},
    }


def main(argv):
    local = len(argv) == 3 and argv[0] == "--local"
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    try:
        if local:
            img_xz, out = argv[1], argv[2]
            if not out.endswith(LOCAL_EXT):
                raise ListError("a test list must be saved as a %s file (Imager opens those)" % LOCAL_EXT)
            dsize, dsha, esize, esha = _measure(img_xz)
            pilnk_os = _local_os(img_xz, dsize, dsha)
        else:
            pj, img_xz, out = argv
            with open(pj, encoding="utf-8") as f:
                pilnk_os = json.load(f)
            if pilnk_os.get("released") is not True:
                raise ListError("pilnk-os.json says this release is not out yet")
            dsize, dsha, esize, esha = _measure(img_xz)
            if dsize != int(pilnk_os["image"]["size_bytes"]) or dsha != pilnk_os["image"]["sha256"]:
                raise ListError("the .img.xz is not the file pilnk-os.json describes (size or sha256 differ)")
        entry = build_entry(pilnk_os, esize, esha)
        data = build_list(pilnk_os, entry)
    except (ListError, OSError, ValueError, KeyError, lzma.LZMAError) as e:
        print("REFUSED: %s. Nothing written." % (e if isinstance(e, ListError) else type(e).__name__),
              file=sys.stderr)
        return 1
    _write(out, data)
    print("wrote %s: PiLNK OS %s, %d bytes extracted, sha256 %s" % (out, pilnk_os["version"], esize, esha[:8]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
