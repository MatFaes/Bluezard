import asyncio

import pytest

from bluezard import player as player_mod
from bluezard.player import A2dpPlayerManager


class FakeProcess:
    next_pid = 1000

    def __init__(self):
        self.pid = FakeProcess.next_pid
        FakeProcess.next_pid += 1
        self.returncode = None
        self._done = asyncio.Event()

    def terminate(self):
        self.returncode = 0
        self._done.set()

    def kill(self):
        self.returncode = -9
        self._done.set()

    async def wait(self):
        await self._done.wait()
        return self.returncode


def _patch_player(monkeypatch, created):
    async def fake_create_subprocess_exec(*args, **kwargs):
        proc = FakeProcess()
        created.append((args, kwargs, proc))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr(player_mod, "_write_softvol_asoundrc", lambda pcm: None)


def test_alsa_card_from_pcm():
    assert player_mod._alsa_card_from_pcm("plughw:C20,0") == "C20"
    assert player_mod._alsa_card_from_pcm("hw:1,0") == "1"
    assert player_mod._alsa_card_from_pcm("plughw:CARD=Headphones,DEV=0") == "Headphones"


@pytest.mark.asyncio
async def test_reassign_pcm_restarts_active_player(monkeypatch):
    created = []
    _patch_player(monkeypatch, created)

    manager = A2dpPlayerManager()
    manager.default_pcm = "plughw:C20,0"

    await manager.activate("AA:BB:CC:DD:EE:FF")
    assert manager.is_running("AA:BB:CC:DD:EE:FF")

    await manager.reassign_pcm("AA:BB:CC:DD:EE:FF", "plughw:Headphones,0")

    assert len(created) == 2
    assert created[0][2].returncode == 0
    assert manager.is_running("AA:BB:CC:DD:EE:FF")
    assert manager.snapshot()[0]["pcm"] == "plughw:Headphones,0"
    assert "--pcm=bluezard_playback" in created[1][0]
    assert "--volume=mixer" in created[1][0]
    assert "--mixer-device=hw:Headphones" in created[1][0]

    await manager.stop_all()


@pytest.mark.asyncio
async def test_reassign_pcm_to_default_restarts_active_player(monkeypatch):
    created = []
    _patch_player(monkeypatch, created)

    manager = A2dpPlayerManager()
    manager.default_pcm = "plughw:C20,0"
    manager.set_device_pcm("AA:BB:CC:DD:EE:FF", "plughw:Headphones,0")

    await manager.activate("AA:BB:CC:DD:EE:FF")
    assert created[0][0][0] == "bluealsa-aplay"
    assert "--pcm=bluezard_playback" in created[0][0]
    assert "--mixer-device=hw:Headphones" in created[0][0]

    await manager.reassign_pcm("AA:BB:CC:DD:EE:FF", "")

    assert len(created) == 2
    assert created[0][2].returncode == 0
    assert "--mixer-device=hw:C20" in created[1][0]
    assert manager.snapshot()[0]["pcm"] == "plughw:C20,0"
    assert manager.snapshot()[0]["override_pcm"] is None

    await manager.stop_all()


@pytest.mark.asyncio
async def test_reassign_default_pcm_restarts_only_default_players(monkeypatch):
    created = []
    _patch_player(monkeypatch, created)

    manager = A2dpPlayerManager()
    default_addr = "AA:BB:CC:DD:EE:FF"
    override_addr = "11:22:33:44:55:66"
    manager.default_pcm = "plughw:C20,0"
    manager.set_device_pcm(override_addr, "plughw:Headphones,0")

    await manager.activate(default_addr)
    await manager.activate(override_addr)
    assert "--mixer-device=hw:C20" in created[0][0]
    assert "--mixer-device=hw:Headphones" in created[1][0]

    await manager.reassign_default_pcm("plughw:USB,0")

    assert len(created) == 3
    assert created[0][2].returncode == 0
    assert created[1][2].returncode is None
    assert "--mixer-device=hw:USB" in created[2][0]

    snapshot = {row["address"]: row for row in manager.snapshot()}
    assert snapshot[default_addr]["pcm"] == "plughw:USB,0"
    assert snapshot[override_addr]["pcm"] == "plughw:Headphones,0"

    await manager.stop_all()


@pytest.mark.asyncio
async def test_missing_pcm_does_not_start_process(monkeypatch):
    called = False

    async def fake_create_subprocess_exec(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    manager = A2dpPlayerManager()
    await manager.activate("AA:BB:CC:DD:EE:FF")

    assert not called
    assert not manager.is_running("AA:BB:CC:DD:EE:FF")
    await manager.stop_all()


@pytest.mark.asyncio
async def test_deactivated_player_is_not_in_snapshot(monkeypatch):
    created = []
    _patch_player(monkeypatch, created)

    manager = A2dpPlayerManager()
    manager.default_pcm = "plughw:C20,0"

    await manager.activate("AA:BB:CC:DD:EE:FF")
    assert manager.snapshot()

    await manager.deactivate("AA:BB:CC:DD:EE:FF")

    assert manager.snapshot() == []
