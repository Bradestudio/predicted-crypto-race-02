"""Sandbox entrypoint: copy the bind receipt to the output directory.

The live desk runs outside the sandbox (bot.py) against api.predicted.gg.
This program is deliberately tiny and offline: the grader sandbox has no
network and env_secrets disabled, so the only scored artifact it can
produce is PREDICTED.json, byte for byte.
"""

import os
import shutil
import sys
from pathlib import Path


def receipt_paths() -> tuple[Path, Path]:
    """Resolve source/destination, honouring the harness env overrides."""
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    return bot_dir / "PREDICTED.json", output_dir / "PREDICTED.json"


def main() -> int:
    src, dst = receipt_paths()
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"could not copy {src} -> {dst}: {exc}", file=sys.stderr)
        return 1
    print(f"copied bind receipt ({dst.stat().st_size} bytes) to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
