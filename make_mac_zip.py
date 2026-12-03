"""Pack the macOS universal bundle (mac_bundle/) into the release zip.

Usage:
    python make_mac_zip.py                      # repo defaults
    python make_mac_zip.py --root mac_bundle --out dist/netsync-agent-macos.zip
"""
from __future__ import annotations

import argparse
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=os.path.join(HERE, "mac_bundle"))
ap.add_argument("--out", default=os.path.join(HERE, "netsync-agent-macos.zip"))
args = ap.parse_args()

# every entry gets create_system=Unix + a mode in external_attr, so macOS
# honors the executable bit on .command even though the zip is built on
# Windows (which has no chmod)
EXEC = (".command",)
with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for base, dirs, files in os.walk(args.root):
        rel_dir = os.path.relpath(base, args.root).replace("\\", "/")
        if rel_dir != ".":
            zi = zipfile.ZipInfo(rel_dir + "/")
            zi.create_system = 3  # Unix — macOS only honors exec bits then
            zi.external_attr = (0o40755 << 16) | 0x10
            z.writestr(zi, "")
        for f in files:
            p = os.path.join(base, f)
            rel = os.path.relpath(p, args.root).replace("\\", "/")
            zi = zipfile.ZipInfo(rel)
            zi.create_system = 3
            zi.external_attr = (0o100755 if f.endswith(EXEC) else 0o100644) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            with open(p, "rb") as fh:
                z.writestr(zi, fh.read())

print("wrote", args.out, os.path.getsize(args.out) / 1048576, "MB")
