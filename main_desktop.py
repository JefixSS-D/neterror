"""Packaging entrypoint for net_error_bot.exe.

PyInstaller/PyArmor must start from the repository ROOT (not from inside
client/) so that the absolute imports ``client.*`` and ``core.*`` resolve
and get bundled. Starting the build at client/desktop.py produced an exe
that crashed on launch with: ModuleNotFoundError: No module named 'client'.
"""
from __future__ import annotations

import os
import sys

if not getattr(sys, "frozen", False):
    _ROOT = os.path.dirname(os.path.abspath(__file__))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

from client.desktop import App  # noqa: E402

if __name__ == "__main__":
    App().mainloop()
