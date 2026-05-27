import base64

from bluezard.bluez import BluezManager, _read_artwork
from bluezard.config import settings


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
