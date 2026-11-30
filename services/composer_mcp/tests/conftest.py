"""Seat the Composer MCP service dir on sys.path so `composer_mcp` resolves to
the package (services/composer_mcp/composer_mcp), not to the service directory,
which `services/` on PYTHONPATH would otherwise expose as a namespace package.

Insert the PACKAGE parent only, never this test dir.
"""

__import__("os").environ["COMPOSEIO_OVERLAY_ENV"] = "none"  # no test reads a developer's live host overlay ([CXC-SCL-SCRUB-OVERLAY-PARITY])

import sys
from pathlib import Path

_SERVICE_DIR = str(Path(__file__).resolve().parent.parent)
if _SERVICE_DIR not in sys.path:
    sys.path.insert(0, _SERVICE_DIR)
