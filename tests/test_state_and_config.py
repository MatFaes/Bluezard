import pytest
from fastapi import HTTPException

from bluezard.main import _validate_pcm
from bluezard.state import StateStore


def test_pcm_validation_rejects_env_injection():
    with pytest.raises(HTTPException):
        _validate_pcm("plughw:C20,0\nBLUEZARD_TOKEN=bad")


@pytest.mark.asyncio
async def test_state_store_round_trip(tmp_path):
    store = StateStore(tmp_path / "state.json")
    await store.load()
    await store.set_exclusive_sink(False)
    await store.set_default_pcm("plughw:C20,0")
    await store.set_device_pcm_map({"aa:bb:cc:dd:ee:ff": "plughw:C20,0"})

    reloaded = StateStore(tmp_path / "state.json")
    state = await reloaded.load()
    assert state.exclusive_sink is False
    assert state.default_pcm == "plughw:C20,0"
    assert state.device_pcm_map == {"AA:BB:CC:DD:EE:FF": "plughw:C20,0"}
