#!/usr/bin/env python3
"""Restore binary assets stored as base64 text in the repository."""
import base64
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "assets"

def main() -> None:
    for encoded in sorted(ASSETS.glob("*.b64")):
        target = ASSETS / encoded.name.removesuffix(".b64")
        target.write_bytes(base64.b64decode(encoded.read_text(encoding="utf-8")))
        print(f"restored {target.name} ({target.stat().st_size} bytes)")

if __name__ == "__main__":
    main()
