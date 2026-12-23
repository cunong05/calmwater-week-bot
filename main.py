"""Sandbox entrypoint for Calmwater (predicted-stocks-week-01).

The make.fun grader runs this file offline, twice, and expects a
byte-identical /output/PREDICTED.json each time. So this program does
exactly one deterministic thing: copy the bind receipt that ships in
the repository to the output directory. The live week-long trading
bot is bot.py; it runs on the entrant's own machine and never runs
in the sandbox.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def receipt_path() -> Path:
    """Locate PREDICTED.json in the sandbox mount or beside main.py."""
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    candidates = []
    if bot_dir:
        candidates.append(Path(bot_dir) / "PREDICTED.json")
    candidates.append(Path("/bot/PREDICTED.json"))
    candidates.append(Path(__file__).resolve().parent / "PREDICTED.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


def main() -> int:
    src = receipt_path()
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    dst = out_dir / "PREDICTED.json"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        dst.write_bytes(data)
        os.chmod(dst, 0o644)
    except OSError as exc:
        print(f"calmwater: cannot copy {src} to {dst}: {exc}", file=sys.stderr)
        return 1
    if dst.read_bytes() != data:
        print("calmwater: copied receipt differs from source", file=sys.stderr)
        return 1
    print(f"calmwater: wrote {dst} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
