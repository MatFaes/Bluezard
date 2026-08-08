"""
Per-device bluealsa-aplay process manager.

Strategy: start bluealsa-aplay when Bluezard decides a trusted A2DP device should
have an active player. By default this is only while the device is connected; an
always-ready mode can keep players waiting for all trusted A2DP devices.

bluealsa-aplay with a specific MAC address waits for that device's PCM to appear
and handles multiple connect/disconnect cycles while it stays running.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections import defaultdict
from contextlib import suppress
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_RESTART_DELAY = 2.0   # seconds between automatic restarts
_STOP_TIMEOUT  = 3.0   # seconds to wait for graceful termination
_SOFTVOL_PCM = "bluezard_playback"
_SOFTVOL_CONTROL = "Bluezard"
_STATE_DIR = Path(os.environ.get("BLUEZARD_STATE_DIR", "/var/lib/bluezard"))
_ASOUND_RC = _STATE_DIR / ".asoundrc"


def _detect_profile_flag() -> str:
    """Return the correct A2DP profile flag for the installed bluealsa-aplay.

    BlueALSA ≤ 4.0 used --profile-a2dp (boolean).
    BlueALSA ≥ 4.1 renamed it to --profile=a2dp (key=value).
    We detect by inspecting the help text so the code works across both.
    """
    import subprocess
    try:
        result = subprocess.run(
            ["bluealsa-aplay", "--help"],
            capture_output=True, text=True, timeout=5,
        )
        if "--profile=" in (result.stdout + result.stderr):
            return "--profile=a2dp"
    except Exception:
        pass
    return "--profile-a2dp"


_PROFILE_FLAG = _detect_profile_flag()


def _alsa_card_from_pcm(pcm: str) -> str | None:
    """Extract ALSA card id/number from a PCM string like plughw:C20,0."""
    m = re.search(r"(?:plug)?hw:(?:CARD=)?([^,:]+)", pcm)
    return m.group(1) if m else None


def _write_softvol_asoundrc(slave_pcm: str) -> None:
    """Write a per-process ALSA softvol wrapper around the configured output."""
    escaped = slave_pcm.replace("\\", "\\\\").replace('"', '\\"')
    card = _alsa_card_from_pcm(slave_pcm)
    control = f'        name "{_SOFTVOL_CONTROL}"\n'
    if card is not None:
        # Prefer numeric card ids in softvol config when possible.
        if card.isdigit():
            control += f"        card {card}\n"
        else:
            control += f'        card "{card}"\n'
    content = (
        f"pcm.{_SOFTVOL_PCM} {{\n"
        f"    type softvol\n"
        f'    slave.pcm "{escaped}"\n'
        f"    control {{\n"
        f"{control}"
        f"    }}\n"
        f"}}\n"
    )
    _STATE_DIR.mkdir(parents=True, exist_ok=True)
    _ASOUND_RC.write_text(content, encoding="utf-8")


class A2dpPlayerManager:

    def __init__(self) -> None:
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._active: set[str] = set()          # devices we want to keep running
        self._monitors: dict[str, asyncio.Task] = {}
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._stats: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "restart_count": 0,
                "last_exit_code": None,
                "last_started_at": None,
                "last_stopped_at": None,
            }
        )
        self.default_pcm: str = ""
        self.device_pcm_map: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_pcm(self, address: str) -> str | None:
        return self.device_pcm_map.get(address.upper()) or self.default_pcm or None

    def set_device_pcm(self, address: str, pcm: str) -> None:
        if pcm:
            self.device_pcm_map[address.upper()] = pcm
        else:
            self.device_pcm_map.pop(address.upper(), None)

    def is_running(self, address: str) -> bool:
        proc = self._procs.get(address.upper())
        return proc is not None and proc.returncode is None

    def snapshot(self) -> list[dict[str, Any]]:
        addresses = set(self._active) | set(self._procs)
        rows = []
        for addr in sorted(addresses):
            proc = self._procs.get(addr)
            running = proc is not None and proc.returncode is None
            rows.append({
                "address": addr,
                "active": addr in self._active,
                "running": running,
                "pid": proc.pid if running else None,
                "pcm": self.get_pcm(addr),
                "override_pcm": self.device_pcm_map.get(addr),
                **self._stats[addr],
            })
        return rows

    async def activate(self, address: str) -> None:
        """Mark device as active and start its player (with auto-restart)."""
        addr = address.upper()
        async with self._locks[addr]:
            if addr in self._active:
                return  # already managed
            self._active.add(addr)
            await self._start_locked(addr)
            self._monitors[addr] = asyncio.ensure_future(self._monitor(addr))
        logger.debug("Player activated for %s", addr)

    async def deactivate(self, address: str) -> None:
        """Stop the player and remove the device from managed set."""
        addr = address.upper()
        self._active.discard(addr)
        # Cancel monitor first so it won't restart the process
        task = self._monitors.pop(addr, None)
        if task and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await self._stop(addr)
        logger.debug("Player deactivated for %s", addr)

    async def reassign_pcm(self, address: str, pcm: str) -> None:
        """Change the PCM for a device and restart its player immediately."""
        self.set_device_pcm(address, pcm)
        addr = address.upper()
        should_restart = addr in self._active or addr in self._procs
        if not should_restart:
            return

        await self._restart_managed(addr)

    async def reassign_default_pcm(self, pcm: str) -> None:
        """Change the default PCM and restart managed players that use it."""
        if pcm == self.default_pcm:
            return

        self.default_pcm = pcm
        affected = {
            addr
            for addr in set(self._active) | set(self._procs)
            if addr not in self.device_pcm_map
        }
        for addr in sorted(affected):
            await self._restart_managed(addr)

    async def _restart_managed(self, addr: str) -> None:
        """Restart a player if it is managed, preserving its active state."""
        task = self._monitors.pop(addr, None)
        if task and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        async with self._locks[addr]:
            await self._kill(addr)
            if addr in self._active:
                await self._start_locked(addr)
                self._monitors[addr] = asyncio.ensure_future(self._monitor(addr))

    async def stop_all(self) -> None:
        for addr in list(self._active):
            await self.deactivate(addr)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _start(self, addr: str) -> None:
        async with self._locks[addr]:
            await self._start_locked(addr)

    async def _start_locked(self, addr: str) -> None:
        """Start the process. Caller must hold self._locks[addr]."""
        if self.is_running(addr):
            return
        self._procs.pop(addr, None)  # clear dead ref

        pcm = self.get_pcm(addr)
        if not pcm:
            logger.warning("No PCM configured for %s — player not started", addr)
            return
        try:
            _write_softvol_asoundrc(pcm)
            cmd = [
                "bluealsa-aplay",
                f"--pcm={_SOFTVOL_PCM}",
                "--volume=mixer",
                f"--mixer-control={_SOFTVOL_CONTROL}",
            ]
            card = _alsa_card_from_pcm(pcm)
            if card:
                cmd.append(f"--mixer-device=hw:{card}")
            cmd.extend([_PROFILE_FLAG, addr])
            env = os.environ.copy()
            env["HOME"] = str(_STATE_DIR)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
            self._procs[addr] = proc
            self._stats[addr]["last_started_at"] = time.time()
            logger.info(
                "Started bluealsa-aplay for %s → %s via softvol (pid %d)",
                addr, pcm, proc.pid,
            )
        except FileNotFoundError:
            logger.error("bluealsa-aplay not found in PATH")
        except Exception as exc:
            logger.error("Failed to start bluealsa-aplay for %s: %s", addr, exc)

    async def _stop(self, addr: str) -> None:
        async with self._locks[addr]:
            await self._kill(addr)

    async def _kill(self, addr: str) -> None:
        """Kill the process (must be called while holding self._locks[addr])."""
        proc = self._procs.pop(addr, None)
        if proc is None:
            return
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=_STOP_TIMEOUT)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        self._stats[addr]["last_exit_code"] = proc.returncode
        self._stats[addr]["last_stopped_at"] = time.time()
        logger.info("Stopped bluealsa-aplay for %s", addr)

    async def _monitor(self, addr: str) -> None:
        """Watch the process and restart it when it exits, as long as device is active."""
        while addr in self._active:
            proc = self._procs.get(addr)
            if proc is None:
                await asyncio.sleep(_RESTART_DELAY)
                if addr in self._active:
                    await self._start(addr)
                continue
            await proc.wait()
            if addr not in self._active:
                break
            if addr not in self._procs:
                break  # intentional stop via _kill
            rc = proc.returncode
            self._procs.pop(addr, None)
            self._stats[addr]["last_exit_code"] = rc
            self._stats[addr]["last_stopped_at"] = time.time()
            self._stats[addr]["restart_count"] += 1
            logger.info(
                "bluealsa-aplay for %s exited (rc=%d) — restarting in %.0fs",
                addr, rc, _RESTART_DELAY,
            )
            await asyncio.sleep(_RESTART_DELAY)
            if addr in self._active:
                await self._start(addr)


player_manager = A2dpPlayerManager()
