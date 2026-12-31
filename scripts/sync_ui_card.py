#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Pin and package the unchanged MCP Apps card. No network or UI build."""
import argparse
import gzip
import hashlib
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = "92f46b2f1e1afaf130266f97f0532bffb891fe6a72536e47e1480e0b880b0da1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    source = (ROOT / "jubarte-python/python/jubarte/ui/document.html").read_bytes()
    if hashlib.sha256(source).hexdigest() != PIN:
        parser.error("card source differs from the pinned SHA-256; refusing to package")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", filename="", mtime=0, compresslevel=9) as stream:
        stream.write(source)
    packed = buffer.getvalue()
    if len(packed) > 2_097_152:
        parser.error("compressed card exceeds 2 MiB")
    target = ROOT / "crates/jubarte-mcp/assets/document.html.gz"
    if args.check:
        if not target.is_file() or target.read_bytes() != packed:
            parser.error("packaged card is missing or stale; run scripts/sync_ui_card.py")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(packed)
    print(f"card verified: {len(source)} raw bytes, {len(packed)} gzip bytes, sha256:{PIN}")


if __name__ == "__main__":
    main()
