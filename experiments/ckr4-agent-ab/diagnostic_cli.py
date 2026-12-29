"""Parse strictly required CKR4 diagnostic CLI options with unchanged types."""
from __future__ import annotations

import argparse
from pathlib import Path


def required_options(*, paths=(), integers=(), texts=()):
    parser = argparse.ArgumentParser()
    for name, kind in (
        *((name, Path) for name in paths),
        *((name, int) for name in integers),
        *((name, str) for name in texts),
    ):
        parser.add_argument("--" + name, type=kind, required=True)
    return parser.parse_args()


def required_paths(*names):
    return required_options(paths=names)
