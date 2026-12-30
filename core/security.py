"""Hardware-only HWID, password hashing and HMAC license tokens.

No secret values are stored in the source code. LICENSE_SECRET is loaded from
the environment or from a server-local file (outside git).
"""
from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from core.paths import DATA_DIR, SECRET_FILE

PBKDF2_ITERATIONS = 210_000
TOKEN_TTL = 60 * 60 * 24 * 30  # 30 days — "remember me" resume window
_DB = re.compile(r"[^a-f0-9]", re.I)


# ---------------------------------------------------------------------------
# HWID — strictly hardware identifiers (CPU / board / disk), no Telegram ID
# ---------------------------------------------------------------------------
def _run(cmd: list[str]) -> str:
    try:
        out = subprocess.check_output(
            cmd, stderr=subprocess.DEVNULL, timeout=4, shell=False
        )
        return out.decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


def raw_hardware_fingerprint() -> str:
    """Collect hardware serials for the current OS."""
    parts: list[str] = [platform.system(), platform.machine()]

    if sys.platform == "win32":
        ps = (
            "(Get-CimInstance Win32_ComputerSystemProduct).UUID; "
            "(Get-CimInstance Win32_BaseBoard).SerialNumber; "
            "(Get-CimInstance Win32_Processor).ProcessorId; "
            "(Get-CimInstance Win32_PhysicalMedia | Select-Object -First 1).SerialNumber"
        )
        parts.append(_run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]))
        parts.append(_run(["wmic", "csproduct", "get", "uuid"]))
    elif sys.platform == "darwin":
        parts.append(_run(["system_profiler", "SPHardwareDataType"]))
        parts.append(_run(["ioreg", "-l"])[:4096])
    else:
        for p in (
            "/sys/class/dmi/id/product_uuid",
            "/sys/class/dmi/id/board_serial",
            "/sys/class/dmi/id/sys_vendor",
            "/etc/machine-id",
            "/var/lib/dbus/machine-id",
        ):
            parts.append(_read(p))
        cpuinfo = _read("/proc/cpuinfo")
        m = re.search(r"^serial\s*:\s*(\S+)", cpuinfo, re.M)
        if m:
            parts.append(m.group(1))

    return "|".join(p for p in parts if p)


@functools.lru_cache(maxsize=1)
def get_hwid() -> str:
    """Stable hardware ID: HWID-<32 hex chars>.

    Computed once, then persisted to DATA_DIR/hwid.txt and reused on every
    run — hardware probing (PowerShell/CIM) can transiently fail or vary,
    and a changing HWID would lock the user out of their own bound account.
    """
    cache_path = DATA_DIR / "hwid.txt"
    try:
        cached = normalize_hwid(cache_path.read_text(encoding="utf-8").strip())
        if cached:
            return cached
    except Exception:
        pass
    raw = raw_hardware_fingerprint()
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    hwid = f"HWID-{digest.upper()}"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(hwid, encoding="utf-8")
    except Exception:
        pass
    return hwid


def normalize_hwid(value: str) -> str:
    value = (value or "").strip().upper()
    cleaned = _DB.sub("", value.replace("HWID-", ""))
    return f"HWID-{cleaned[:32]}" if cleaned else ""


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters)
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Signing secret & license tokens
# ---------------------------------------------------------------------------
def get_license_secret() -> bytes:
    env = os.environ.get("LICENSE_SECRET")
    if env:
        return env.encode("utf-8")
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not SECRET_FILE.exists():
        SECRET_FILE.write_text(secrets.token_hex(32), encoding="utf-8")
        try:
            os.chmod(SECRET_FILE, 0o600)
        except Exception:
            pass
    return SECRET_FILE.read_text(encoding="utf-8").strip().encode("utf-8")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def make_token(user_id: int, hwid: str, ttl: int = TOKEN_TTL) -> str:
    payload = {
        "uid": int(user_id),
        "hwid": normalize_hwid(hwid),
        "exp": int(time.time()) + ttl,
        "nonce": secrets.token_hex(8),
    }
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = _b64(hmac.new(get_license_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token: str) -> dict | None:
    try:
        body, sig = (token or "").split(".", 1)
        expected = _b64(hmac.new(get_license_secret(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_unb64(body).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None
