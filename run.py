#!/usr/bin/env python3
"""Entrypoint for SSH Tunnel Manager."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ssh_tunnel_manager.ui import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
