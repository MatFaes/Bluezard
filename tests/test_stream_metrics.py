from bluezard.stream_metrics import estimate_sbc_bitrate_kbps, pcm_device_address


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
