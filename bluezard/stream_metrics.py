"""BlueALSA PCM stream metrics for the dashboard."""

from __future__ import annotations

import logging
from typing import Any

from dbus_next import Variant
from dbus_next.aio import MessageBus
from dbus_next.constants import BusType

logger = logging.getLogger(__name__)

BLUEALSA_SERVICE = "org.bluealsa"
BLUEALSA_ROOT = "/org/bluealsa"
PCM_IFACE = "org.bluealsa.PCM1"
OBJ_MANAGER_IFACE = "org.freedesktop.DBus.ObjectManager"


def _unpack(value: Any) -> Any:
    if isinstance(value, Variant):
        return _unpack(value.value)
    if isinstance(value, dict):
        return {k: _unpack(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unpack(i) for i in value]
    return value


def pcm_device_address(device: Any) -> str | None:
    """Map a BlueALSA PCM Device property to a Bluetooth MAC address."""
    if device is None:
        return None

    dev_str = str(device)
    marker = "/dev_"
    if marker in dev_str:
        mac_part = dev_str.rsplit(marker, 1)[-1]
        if len(mac_part) == 17 and mac_part.count("_") == 5:
            return mac_part.replace("_", ":").upper()

    normalized = dev_str.upper()
    if len(normalized) == 17 and normalized.count(":") == 5:
        return normalized

    return None


def estimate_sbc_bitrate_kbps(config: bytes, sample_rate: int) -> int | None:
    """Estimate SBC bitrate in kbps from an A2DP codec configuration blob."""
    if len(config) < 4:
        return None

    byte0 = config[0]
    max_bitpool = config[3]

    freq_map = {0: 16000, 1: 32000, 2: 44100, 3: 48000}
    block_map = {0: 4, 1: 8, 2: 12, 3: 16}
    subband_map = {0: 4, 1: 8}

    fs = freq_map.get((byte0 >> 6) & 0x03, sample_rate)
    blocks = block_map.get((byte0 >> 4) & 0x03, 16)
    subbands = subband_map.get((byte0 >> 2) & 0x01, 8)
    channel_mode = byte0 & 0x03

    if channel_mode in (0, 1):
        frame_len = 4 + (subbands * 1) + ((blocks * max_bitpool + 7) // 8)
    else:
        frame_len = 4 + (subbands * 2) + ((blocks * max_bitpool + 7) // 8)

    bitrate_bps = (8 * frame_len * fs) // (blocks * subbands)
    return max(1, bitrate_bps // 1000)


async def get_stream_metrics(address: str | None = None) -> dict[str, Any]:
    """Return stream metrics for a device address, or the best active PCM."""
    empty: dict[str, Any] = {
        "available": False,
        "address": address.upper() if address else None,
        "sample_rate_hz": None,
        "jitter_buffer_ms": None,
        "throughput_kbps": None,
        "codec": None,
    }

    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
        root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
        manager = root.get_interface(OBJ_MANAGER_IFACE)
        objects = _unpack(await manager.call_get_managed_objects())

        candidates: list[tuple[str, bool, dict[str, Any]]] = []
        for _path, ifaces in objects.items():
            pcm_props = ifaces.get(PCM_IFACE)
            if not pcm_props:
                continue
            props = _unpack(pcm_props)
            dev = pcm_device_address(props.get("Device"))
            if not dev:
                continue
            running = bool(props.get("Running"))
            if props.get("Running") is None and props.get("Sampling"):
                running = True
            candidates.append((dev, running, props))

        if not candidates:
            return empty

        target = address.upper() if address else None
        if target:
            matched = [c for c in candidates if c[0] == target]
        else:
            matched = candidates

        if not matched:
            return empty

        matched.sort(key=lambda item: (not item[1], item[0]))
        dev, running, props = matched[0]

        sampling = props.get("Sampling")
        delay = props.get("Delay")
        codec = props.get("Codec")
        config = props.get("CodecConfiguration") or b""

        result = {
            "available": True,
            "address": dev,
            "sample_rate_hz": int(sampling) if sampling else None,
            "jitter_buffer_ms": round(float(delay) / 10.0, 1) if delay is not None else None,
            "throughput_kbps": None,
            "codec": str(codec) if codec else None,
        }

        if result["sample_rate_hz"] and codec:
            codec_name = str(codec).upper()
            if codec_name == "SBC":
                if isinstance(config, (bytes, bytearray)) and len(config) >= 4:
                    result["throughput_kbps"] = estimate_sbc_bitrate_kbps(
                        bytes(config), result["sample_rate_hz"]
                    )
                else:
                    # Some BlueALSA builds omit CodecConfiguration while streaming.
                    result["throughput_kbps"] = estimate_sbc_bitrate_kbps(
                        bytes([0x21, 0x15, 0x02, 0x35]),
                        result["sample_rate_hz"],
                    )

        return result
    except Exception as exc:
        logger.debug("Stream metrics unavailable: %s", exc)
        return empty
    finally:
        if bus is not None:
            bus.disconnect()
