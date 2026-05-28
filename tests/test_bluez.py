import base64

import pytest

from bluezard.bluez import ADAPTER_IFACE, DEVICE_IFACE, BluezManager, _read_artwork
from bluezard.config import settings
from bluezard.models import A2DP_SOURCE_UUID


def test_configured_adapter_filters_dbus_objects(monkeypatch):
    monkeypatch.setattr(settings, "bluez_adapter", "hci1")
    manager = BluezManager()

    assert manager._adapter_is_managed("/org/bluez/hci1")
    assert not manager._adapter_is_managed("/org/bluez/hci0")
    assert manager._device_is_managed(
        "/org/bluez/hci1/dev_AA_BB_CC_DD_EE_FF",
        {"Adapter": "/org/bluez/hci1"},
    )
    assert not manager._device_is_managed(
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
        {"Adapter": "/org/bluez/hci0"},
    )
    assert manager._media_player_is_managed("/org/bluez/hci1/dev_AA_BB_CC_DD_EE_FF/player0")
    assert not manager._media_player_is_managed("/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF/player0")


def test_artwork_reader_accepts_bounded_temp_image(tmp_path):
    img = tmp_path / "cover.jpg"
    payload = b"\xff\xd8\xff\xe0fake-jpeg"
    img.write_bytes(payload)

    assert _read_artwork(str(img)) == "data:image/jpeg;base64," + base64.b64encode(payload).decode("ascii")


def test_artwork_reader_rejects_non_image_file(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("not artwork", encoding="utf-8")

    assert _read_artwork(str(secret)) is None


def test_artwork_reader_rejects_fake_image_extension(tmp_path):
    secret = tmp_path / "secret.jpg"
    secret.write_text("not artwork", encoding="utf-8")

    assert _read_artwork(str(secret)) is None


def test_artwork_reader_rejects_non_file_uri():
    assert _read_artwork("https://example.invalid/cover.jpg") is None


@pytest.mark.asyncio
async def test_connected_player_mode_starts_and_stops_on_connection(monkeypatch):
    monkeypatch.setattr(settings, "player_mode", "connected")
    calls = []

    class FakePlayerManager:
        async def activate(self, address):
            calls.append(("activate", address))

        async def deactivate(self, address):
            calls.append(("deactivate", address))

    monkeypatch.setattr("bluezard.bluez.player_manager", FakePlayerManager())

    manager = BluezManager()
    path = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
    manager._devices[path] = {
        "Address": "AA:BB:CC:DD:EE:FF",
        "Trusted": True,
        "UUIDs": [A2DP_SOURCE_UUID],
        "Connected": False,
    }

    await manager._sync_player_for_device(path)
    manager._devices[path]["Connected"] = True
    await manager._sync_player_for_device(path)
    manager._devices[path]["Connected"] = False
    await manager._sync_player_for_device(path)

    assert calls == [
        ("deactivate", "AA:BB:CC:DD:EE:FF"),
        ("activate", "AA:BB:CC:DD:EE:FF"),
        ("deactivate", "AA:BB:CC:DD:EE:FF"),
    ]


@pytest.mark.asyncio
async def test_always_ready_player_mode_starts_disconnected_trusted_a2dp(monkeypatch):
    monkeypatch.setattr(settings, "player_mode", "always_ready")
    calls = []

    class FakePlayerManager:
        async def activate(self, address):
            calls.append(("activate", address))

        async def deactivate(self, address):
            calls.append(("deactivate", address))

    monkeypatch.setattr("bluezard.bluez.player_manager", FakePlayerManager())

    manager = BluezManager()
    path = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
    manager._devices[path] = {
        "Address": "AA:BB:CC:DD:EE:FF",
        "Trusted": True,
        "UUIDs": [A2DP_SOURCE_UUID],
        "Connected": False,
    }

    await manager._sync_player_for_device(path)

    assert calls == [("activate", "AA:BB:CC:DD:EE:FF")]


@pytest.mark.asyncio
async def test_ignored_adapter_object_does_not_emit_or_crash(monkeypatch):
    monkeypatch.setattr(settings, "bluez_adapter", "hci1")
    manager = BluezManager()

    emitted = []

    async def fake_emit(event_type, data):
        emitted.append((event_type, data))

    monkeypatch.setattr(manager, "_emit", fake_emit)

    await manager._handle_interfaces_added(
        "/org/bluez/hci0",
        {ADAPTER_IFACE: {"Address": "00:11:22:33:44:55"}},
    )
    await manager._handle_interfaces_added(
        "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
        {
            DEVICE_IFACE: {
                "Address": "AA:BB:CC:DD:EE:FF",
                "Adapter": "/org/bluez/hci0",
            }
        },
    )

    assert emitted == []
