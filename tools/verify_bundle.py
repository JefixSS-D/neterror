"""Fail the build if the PyInstaller exe does not bundle client.* / core.*.

Usage: python tools/verify_bundle.py dist/net_error_bot.exe
Guards against shipping an exe that crashes with "No module named 'client'".
"""
from __future__ import annotations

import sys

REQUIRED = [
    "client",
    "client.api",
    "client.desktop",
    "client.local_server",
    "client.server_url",
    "core",
    "core.api",
    "core.store",
    "core.ai_assistant",
    "core.security",
    "database",
]


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: verify_bundle.py <exe>")
        return 2
    exe = sys.argv[1]
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

    pkg = CArchiveReader(exe)
    entry_names = [e[0] for e in pkg.toc]
    pyz_entry = next((e for e in pkg.toc if e[0].endswith(".pyz")), None)
    if pyz_entry is None:
        print(f"FAIL: no PYZ archive inside {exe}")
        return 1
    pyz = ZlibArchiveReader(exe, start_offset=pyz_entry[1])
    modules = set(pyz.toc.keys())

    missing = [m for m in REQUIRED if m not in modules]
    print("entry scripts:", [n for n in entry_names if "main" in n or "desktop" in n])
    print("checking modules:", ", ".join(REQUIRED))
    if missing:
        print(f"FAIL: missing bundled modules: {missing}")
        return 1
    if not any(n.startswith("main_desktop") for n in entry_names):
        print("FAIL: main_desktop entry script not found in exe (wrong entrypoint used?)")
        return 1
    print("OK: client.* and core.* are bundled in the exe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
