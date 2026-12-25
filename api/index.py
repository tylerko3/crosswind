"""Vercel's way in. It calls `handler` for each request to /api/ and serves the
files in static/ by itself. To run Crosswind on a computer, use server.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import Handler  # noqa: E402


class handler(Handler):
    pass
