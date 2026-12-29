"""Parse required CKR4 diagnostic CLI arguments without changing their types."""
from __future__ import annotations

import argparse
from pathlib import Path


def required_paths(*names: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    for name in names:
        parser.add_argument("--" + name, type=Path, required=True)
    return parser.parse_args()
