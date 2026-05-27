"""Persistent runtime state stored outside the application install tree."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from pydantic import BaseModel, Field

from .config import settings

logger = logging.getLogger(__name__)


class RuntimeState(BaseModel):
    """Settings changed by the UI and safe to persist at runtime."""

    exclusive_sink: bool | None = None
    default_pcm: str | None = None
    device_pcm_map: dict[str, str] = Field(default_factory=dict)
    device_last_seen: dict[str, float] = Field(default_factory=dict)


class StateStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path(settings.state_dir) / "state.json"
        self._lock = asyncio.Lock()
        self._state = RuntimeState()

    @property
    def state(self) -> RuntimeState:
        return self._state

    async def load(self) -> RuntimeState:
        async with self._lock:
            try:
                raw = await asyncio.to_thread(self.path.read_text, encoding="utf-8")
                data = json.loads(raw)
                self._state = RuntimeState.model_validate(data)
            except FileNotFoundError:
                self._state = RuntimeState()
            except Exception as exc:
                logger.warning("Could not load runtime state from %s: %s", self.path, exc)
                self._state = RuntimeState()
            return self._state

    async def save(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._write_state)

    def _write_state(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        data = self._state.model_dump(mode="json")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    async def set_exclusive_sink(self, value: bool) -> None:
        self._state.exclusive_sink = value
        await self.save()

    async def set_default_pcm(self, value: str) -> None:
        self._state.default_pcm = value
        await self.save()

    async def set_device_pcm_map(self, assignments: dict[str, str]) -> None:
        self._state.device_pcm_map = {addr.upper(): pcm for addr, pcm in assignments.items() if pcm}
        await self.save()

    async def note_device_last_seen(self, address: str, ts: float | None = None) -> None:
        self._state.device_last_seen[address.upper()] = ts if ts is not None else time.time()
        await self.save()


state_store = StateStore()
