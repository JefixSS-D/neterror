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
    "core.ai_handoff",
    "core.monitor", "core.proxies", "core.translit",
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
    # CArchiveReader.toc is a dict: name -> (offset, length, uncompressed, compressed, typecode)
    entry_names = list(pkg.toc.keys())
    pyz_name = next(
        (n for n, entry in pkg.toc.items() if entry[-1] == "z" or n.endswith(".pyz")),
        None,
    )
    if pyz_name is None:
        print(f"FAIL: no PYZ archive inside {exe}; entries={entry_names[:10]}")
        return 1

    try:
        pyz = pkg.open_embedded_archive(pyz_name)
    except Exception:
        entry_offset = pkg.toc[pyz_name][0]
        start = getattr(pkg, "_start_offset", 0)
        pyz = ZlibArchiveReader(exe, start_offset=start + entry_offset)
    modules = set(pyz.toc.keys())

    missing = [m for m in REQUIRED if m not in modules]
    print("entry scripts:", [n for n in entry_names if "main" in n or "desktop" in n])
    print(f"PYZ modules bundled: {len(modules)}")
    print("checking modules:", ", ".join(REQUIRED))
    if missing:
        print(f"FAIL: missing bundled modules: {missing}")
        return 1
    if not any(n.startswith("main_desktop") for n in entry_names):
        print("FAIL: main_desktop entry script not found in exe (wrong entrypoint used?)")
        return 1
    if not any("customtkinter" in n.replace("\\", "/") for n in entry_names):
        print("FAIL: customtkinter data/assets not found in exe (GUI would render broken)")
        return 1
    print("OK: client.* and core.* are bundled in the exe, customtkinter assets present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
