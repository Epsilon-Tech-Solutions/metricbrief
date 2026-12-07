"""CLI utilities for initializing and resetting the MetricBrief database."""

from __future__ import annotations

import sys

from app.config import load_config
from app.crypto import load_or_create_master_key
from app.seed import seed_database


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "init"
    config = load_config()
    master_key = load_or_create_master_key(config.key_path)

    if cmd == "reset":
        res = seed_database(config, master_key, force_reset=True)
        print(f"Database wiped and re-seeded: {res}")
        return 0
    if cmd == "init":
        res = seed_database(config, master_key, force_reset=False)
        print(f"Database check complete: {res}")
        return 0

    print(f"Unknown command: {cmd}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
