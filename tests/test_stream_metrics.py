import subprocess

import pytest

from bluezard.stream_metrics import (
    _normalize_codecs,
    estimate_sbc_bitrate_kbps,
    get_configured_codecs,
    get_supported_codecs,
    pcm_device_address,
    volume_bluealsa_to_pct,
    volume_pct_to_bluealsa,
)


def test_volume_pct_round_trip():
    assert volume_pct_to_bluealsa(0) == 0
    assert volume_pct_to_bluealsa(100) == 127
    assert volume_bluealsa_to_pct(127) == 100
    assert volume_bluealsa_to_pct(0) == 0
    assert volume_bluealsa_to_pct(102) == 80
    assert volume_pct_to_bluealsa(80) == 102


def test_pcm_device_address_from_bluez_object_path():
    addr = pcm_device_address("/org/bluez/hci0/dev_F8_EF_5D_AA_28_7B")
    assert addr == "F8:EF:5D:AA:28:7B"


def test_pcm_device_address_from_mac():
    assert pcm_device_address("f8:ef:5d:aa:28:7b") == "F8:EF:5D:AA:28:7B"


def test_pcm_device_address_invalid():
    assert pcm_device_address("") is None
    assert pcm_device_address("/org/bluez/hci0/weird") is None


def test_estimate_sbc_bitrate_kbps_returns_positive_value():
    # 48 kHz, stereo, 16 blocks, 8 subbands, max bitpool 53 — typical A2DP SBC
    config = bytes([0x21, 0x15, 0x02, 0x35])
    kbps = estimate_sbc_bitrate_kbps(config, 48000)
    assert kbps is not None
    assert kbps > 100


def test_supported_codecs_falls_back_to_sbc(monkeypatch):
    def fake_run(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert get_supported_codecs() == ["SBC"]


def test_supported_codecs_parses_known_bluealsa_codecs(monkeypatch):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args[0],
            0,
            stdout="",
            stderr="Available BT audio codecs:\n  a2dp-sink: SBC, MPEG-2,4 AAC, aptX, aptX-HD\n",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert get_supported_codecs() == ["SBC", "AAC", "aptX", "aptX-HD"]


def test_normalize_codecs_rejects_unknown_codec():
    with pytest.raises(ValueError):
        _normalize_codecs(["SBC", "LDAC"], supported=["SBC", "AAC"])


def test_normalize_codecs_rejects_unsupported_codec():
    with pytest.raises(ValueError):
        _normalize_codecs(["AAC"], supported=["SBC"])


def test_configured_codecs_are_sanitized(tmp_path, monkeypatch):
    config = tmp_path / "bluealsa-codecs.env"
    config.write_text("BLUEALSA_CODECS=-c AAC -c aptX -c AAC\n", encoding="utf-8")
    monkeypatch.setattr("bluezard.stream_metrics.BLUEALSA_CODECS_ENV", str(config))

    assert get_configured_codecs() == ["SBC", "AAC", "aptX"]
