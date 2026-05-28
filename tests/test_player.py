import asyncio

import pytest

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


@pytest.mark.asyncio
async def test_reassign_pcm_restarts_active_player(monkeypatch):
    created = []

    async def fake_create_subprocess_exec(*args, **kwargs):
        proc = FakeProcess()
        created.append((args, kwargs, proc))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    manager = A2dpPlayerManager()
    manager.default_pcm = "plughw:C20,0"

    await manager.activate("AA:BB:CC:DD:EE:FF")
    assert manager.is_running("AA:BB:CC:DD:EE:FF")

    await manager.reassign_pcm("AA:BB:CC:DD:EE:FF", "plughw:Headphones,0")

    assert len(created) == 2
    assert created[0][2].returncode == 0
    assert manager.is_running("AA:BB:CC:DD:EE:FF")
    assert manager.snapshot()[0]["pcm"] == "plughw:Headphones,0"

    await manager.stop_all()


@pytest.mark.asyncio
async def test_reassign_pcm_to_default_restarts_active_player(monkeypatch):
    created = []

    async def fake_create_subprocess_exec(*args, **kwargs):
        proc = FakeProcess()
        created.append((args, kwargs, proc))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    manager = A2dpPlayerManager()
    manager.default_pcm = "plughw:C20,0"
    manager.set_device_pcm("AA:BB:CC:DD:EE:FF", "plughw:Headphones,0")

    await manager.activate("AA:BB:CC:DD:EE:FF")
    assert created[0][0][0:2] == ("bluealsa-aplay", "--pcm=plughw:Headphones,0")

    await manager.reassign_pcm("AA:BB:CC:DD:EE:FF", "")

    assert len(created) == 2
    assert created[0][2].returncode == 0
    assert created[1][0][0:2] == ("bluealsa-aplay", "--pcm=plughw:C20,0")
    assert manager.snapshot()[0]["pcm"] == "plughw:C20,0"
    assert manager.snapshot()[0]["override_pcm"] is None

    await manager.stop_all()


@pytest.mark.asyncio
async def test_reassign_default_pcm_restarts_only_default_players(monkeypatch):
    created = []

    async def fake_create_subprocess_exec(*args, **kwargs):
        proc = FakeProcess()
        created.append((args, kwargs, proc))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    manager = A2dpPlayerManager()
    default_addr = "AA:BB:CC:DD:EE:FF"
    override_addr = "11:22:33:44:55:66"
    manager.default_pcm = "plughw:C20,0"
    manager.set_device_pcm(override_addr, "plughw:Headphones,0")

    await manager.activate(default_addr)
    await manager.activate(override_addr)
    assert created[0][0][0:2] == ("bluealsa-aplay", "--pcm=plughw:C20,0")
    assert created[1][0][0:2] == ("bluealsa-aplay", "--pcm=plughw:Headphones,0")

    await manager.reassign_default_pcm("plughw:USB,0")

    assert len(created) == 3
    assert created[0][2].returncode == 0
    assert created[1][2].returncode is None
    assert created[2][0][0:2] == ("bluealsa-aplay", "--pcm=plughw:USB,0")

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
    async def fake_create_subprocess_exec(*args, **kwargs):
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    manager = A2dpPlayerManager()
    manager.default_pcm = "plughw:C20,0"

    await manager.activate("AA:BB:CC:DD:EE:FF")
    assert manager.snapshot()

    await manager.deactivate("AA:BB:CC:DD:EE:FF")

    assert manager.snapshot() == []
