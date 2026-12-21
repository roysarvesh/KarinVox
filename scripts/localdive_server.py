#!/usr/bin/env python3
"""Compatibility alias for KarinVox v1.2 companion server."""

from __future__ import annotations

import pathlib
import sys

_SCRIPTS_DIR = str(pathlib.Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from karinvox_server import *  # noqa: F401,F403
from karinvox_server import main

if __name__ == "__main__":
    main()
