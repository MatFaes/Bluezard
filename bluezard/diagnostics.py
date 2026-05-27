"""
System diagnostics — ALSA device enumeration, systemd service status, and logs.

All subprocess calls use hardcoded argument lists (no shell=True, no user input)
to prevent command injection.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

# Hardcoded safe commands — no user-supplied values ever interpolated here
_SAFE_COMMANDS: dict[str, list[str]] = {
    "aplay_list": ["aplay", "-l"],
    "arecord_list": ["arecord", "-l"],
    "bt_show": ["bluetoothctl", "show"],
}

_SYSTEMD_SERVICES = ["bluetooth", "bluealsa", "bluezard"]


async def _run(cmd: list[str], timeout: float = 10.0) -> str:
    """Run a command and return combined stdout+stderr as a string."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        output = (stdout + stderr).decode("utf-8", errors="replace")
        return output.strip()
    except asyncio.TimeoutError:
        return f"[timeout after {timeout}s]: {' '.join(cmd)}"
    except FileNotFoundError:
        return f"[not found]: {cmd[0]}"
    except Exception as exc:
        return f"[error]: {exc}"


async def is_service_active(service: str) -> bool:
    active_output = await _run(["systemctl", "is-active", service])
    return active_output.strip() == "active"


async def get_service_status(service: str) -> str:
    return await _run(["systemctl", "status", service, "--no-pager", "-n", "40"])


async def get_service_logs(service: str, lines: int = 60) -> str:
    return await _run(
        ["journalctl", "-u", service, f"-n{lines}", "--no-pager", "--output=short-precise"]
    )


async def get_alsa_devices() -> str:
    return await _run(["aplay", "-l"])


async def get_alsa_pcm_list() -> str:
    return await _run(["cat", "/proc/asound/pcm"])


async def get_alsa_cards() -> list[dict]:
    """Return a list of ALSA playback cards as {name, id, description}."""
    import re
    out = await _run(["aplay", "-l"])
    cards = []
    seen = set()
    for line in out.splitlines():
        # e.g. "card 1: C20 [CA DacMagicXS 2.0], device 0: ..."
        m = re.match(r"card\s+(\d+):\s+(\S+)\s+\[([^\]]+)\]", line)
        if m:
            card_id = m.group(2)
            if card_id not in seen:
                seen.add(card_id)
                cards.append({
                    "id": card_id,
                    "number": int(m.group(1)),
                    "description": m.group(3),
                    "pcm": f"plughw:{card_id},0",
                })
    return cards


async def _bluealsa_control_name(address: str) -> str | None:
    """Find the BlueALSA mixer control name for a device address."""
    import re
    out = await _run(["amixer", "-D", "bluealsa", "scontrols"])
    # e.g. "Simple mixer control 'motorola edge 50 fusi - A2DP',0"
    for line in out.splitlines():
        m = re.search(r"'([^']+)'", line)
        if m:
            return m.group(1)
    return None


async def get_device_volume(address: str) -> int | None:
    """Get BlueALSA volume for a specific connected device (0–100)."""
    import re
    dev_str = f"bluealsa:DEV={address.upper()}" if address else "bluealsa"
    out = await _run(["amixer", "-D", dev_str, "scontrols"])
    for line in out.splitlines():
        m = re.search(r"'([^']+)'", line)
        if m:
            out2 = await _run(["amixer", "-D", dev_str, "sget", m.group(1)])
            m2 = re.search(r'\[(\d+)%\]', out2)
            if m2:
                return int(m2.group(1))
    return None


async def set_device_volume(address: str, volume: int) -> None:
    """Set BlueALSA volume for a specific connected device (0–100)."""
    import re
    pct = f"{max(0, min(100, volume))}%"
    if address:
        dev_str = f"bluealsa:DEV={address.upper()}"
        out = await _run(["amixer", "-D", dev_str, "scontrols"])
        for line in out.splitlines():
            m = re.search(r"'([^']+)'", line)
            if m:
                await _run(["amixer", "-D", dev_str, "sset", m.group(1), pct])
    else:
        # No specific device — set all BlueALSA controls + hardware fallback
        out = await _run(["amixer", "-D", "bluealsa", "scontrols"])
        for line in out.splitlines():
            m = re.search(r"'([^']+)'", line)
            if m:
                await _run(["amixer", "-D", "bluealsa", "sset", m.group(1), pct])
        out2 = await _run(["amixer", "scontrols"])
        for line in out2.splitlines():
            m = re.search(r"'([^']+)'", line)
            if m:
                await _run(["amixer", "sset", m.group(1), pct])


async def get_volume() -> int | None:
    """Get volume — tries BlueALSA first, then hardware controls."""
    import re
    out = await _run(["amixer", "-D", "bluealsa", "scontrols"])
    for line in out.splitlines():
        m = re.search(r"'([^']+)'", line)
        if m:
            out2 = await _run(["amixer", "-D", "bluealsa", "sget", m.group(1)])
            m2 = re.search(r'\[(\d+)%\]', out2)
            if m2:
                return int(m2.group(1))
    # Fallback: hardware mixer
    for ctrl in ["Master", "PCM"]:
        out = await _run(["amixer", "sget", ctrl])
        m = re.search(r'\[(\d+)%\]', out)
        if m:
            return int(m.group(1))
    return None


async def set_volume(volume: int) -> None:
    """Set volume — tries BlueALSA first, then hardware controls."""
    await set_device_volume("", volume)


async def get_full_diagnostics() -> dict[str, Any]:
    """Gather all diagnostics in parallel."""
    (
        alsa_devices,
        alsa_pcm,
        bt_status,
        bluealsa_status,
        bt_active,
        bluealsa_active,
        bluealsa_logs,
        bt_logs,
    ) = await asyncio.gather(
        get_alsa_devices(),
        get_alsa_pcm_list(),
        get_service_status("bluetooth"),
        get_service_status("bluealsa"),
        is_service_active("bluetooth"),
        is_service_active("bluealsa"),
        get_service_logs("bluealsa", lines=40),
        get_service_logs("bluetooth", lines=40),
        return_exceptions=True,
    )

    def _safe_str(v: Any) -> str:
        return str(v) if not isinstance(v, Exception) else f"[error: {v}]"

    def _safe_bool(v: Any) -> bool:
        return bool(v) if not isinstance(v, Exception) else False

    return {
        "alsa": {
            "devices": _safe_str(alsa_devices),
            "pcm": _safe_str(alsa_pcm),
        },
        "services": {
            "bluetooth": {
                "active": _safe_bool(bt_active),
                "status": _safe_str(bt_status),
                "logs": _safe_str(bt_logs),
            },
            "bluealsa": {
                "active": _safe_bool(bluealsa_active),
                "status": _safe_str(bluealsa_status),
                "logs": _safe_str(bluealsa_logs),
            },
        },
    }
