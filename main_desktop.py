"""Packaging entrypoint for net_error_bot.exe.

PyInstaller must start from the repository ROOT (not from inside client/)
so that the absolute imports ``client.*`` and ``core.*`` resolve and get
bundled. Starting the build at client/desktop.py produced an exe that
crashed on launch with: ModuleNotFoundError: No module named 'client'.

Any unhandled crash is also appended to
%LOCALAPPDATA%\\net_error_bot\\startup.log so a windowed build never fails
completely silently.
"""
from __future__ import annotations

import os
import sys
import traceback

if not getattr(sys, "frozen", False):
    _ROOT = os.path.dirname(os.path.abspath(__file__))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)


def _log_crash() -> None:
    try:
        from datetime import datetime

        from core.paths import DATA_DIR

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "startup.log", "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now().isoformat(timespec='seconds')}] FATAL crash:\n")
            fh.write(traceback.format_exc())
    except Exception:
        pass


def main() -> None:
    try:
        from client.desktop import App

        App().mainloop()
    except BaseException:
        _log_crash()
        raise


if __name__ == "__main__":
    main()
