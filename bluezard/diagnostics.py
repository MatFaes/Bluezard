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


async def get_device_volume(address: str) -> int | None:
    """Get BlueALSA PCM volume for a connected device (0–100)."""
    from bluezard.stream_metrics import get_device_volume as _get_device_volume

    return await _get_device_volume(address)


async def set_device_volume(address: str, volume: int) -> None:
    """Set BlueALSA PCM volume for a connected device (0–100)."""
    from bluezard.stream_metrics import set_device_volume as _set_device_volume

    await _set_device_volume(address, volume)


async def get_volume() -> int | None:
    """Get BlueALSA PCM volume (0–100) for the first active stream."""
    from bluezard.stream_metrics import get_volume as _get_volume

    return await _get_volume()


async def set_volume(volume: int) -> None:
    """Set BlueALSA PCM volume (0–100) on all A2DP streams."""
    from bluezard.stream_metrics import set_volume as _set_volume

    await _set_volume(volume)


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
