"""BlueALSA PCM stream metrics for the dashboard."""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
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


def estimate_aac_bitrate_kbps(config: bytes) -> int | None:
    """Estimate AAC max bitrate from A2DP MPEG-2,4 AAC config blob (6 bytes).

    Bytes 3-5: bit 23 = VBR flag, bits 22-0 = max bitrate in bits/s.
    A value of 0 means no constraint — return None in that case.
    """
    if len(config) < 6:
        return None
    bitrate_bps = ((config[3] & 0x7F) << 16) | (config[4] << 8) | config[5]
    return max(1, bitrate_bps // 1000) if bitrate_bps else None


def estimate_aptx_bitrate_kbps(sample_rate: int) -> int | None:
    """Estimate aptX bitrate: 16-bit stereo at 4:1 compression ratio."""
    if not sample_rate:
        return None
    return sample_rate * 16 * 2 // 4 // 1000


def estimate_aptxhd_bitrate_kbps() -> int:
    """aptX-HD fixed bitrate: 24-bit stereo at ~4:1, standardised at 576 kbps."""
    return 576


BLUEALSA_DAEMON      = "/usr/local/bin/bluealsad"
BLUEALSA_CODECS_ENV  = "/var/lib/bluezard/bluealsa-codecs.env"
_BLUEALSA_DAEMON_CANDIDATES = [BLUEALSA_DAEMON, "/usr/bin/bluealsad", "bluealsad"]
_SINK_CODECS_ORDER   = ["SBC", "AAC", "aptX", "aptX-HD"]
_CODEC_ALIASES = {
    "sbc": "SBC",
    "aac": "AAC",
    "mpeg-2,4 aac": "AAC",
    "mpeg-2, 4 aac": "AAC",
    "aptx": "aptX",
    "aptx-hd": "aptX-HD",
    "aptx hd": "aptX-HD",
}


def get_supported_codecs() -> list[str]:
    """Return A2DP sink codecs compiled into the bluealsad binary."""
    for daemon in _BLUEALSA_DAEMON_CANDIDATES:
        try:
            result = subprocess.run(
                [daemon, "--help"], capture_output=True, text=True, timeout=5
            )
        except FileNotFoundError:
            continue
        except Exception as exc:
            logger.debug("Could not inspect BlueALSA codecs from %s: %s", daemon, exc)
            continue

        out = f"{result.stdout}\n{result.stderr}"
        m = re.search(r"a2dp-sink:\s*(.+)", out)
        if not m:
            continue
        codecs = _known_codecs_from_help(m.group(1))
        if "SBC" not in codecs:
            codecs.insert(0, "SBC")
        return codecs

    return ["SBC"]


def _canonical_codec(raw: str) -> str | None:
    return _CODEC_ALIASES.get(str(raw).strip().lower())


def _known_codecs_from_help(text: str) -> list[str]:
    """Extract the codecs Bluezard can manage from a BlueALSA help line."""
    codecs = []
    checks = {
        "SBC": r"\bSBC\b",
        "AAC": r"\bAAC\b",
        "aptX": r"\baptX\b(?!-?HD)",
        "aptX-HD": r"\baptX-?HD\b",
    }
    for codec in _SINK_CODECS_ORDER:
        if re.search(checks[codec], text, flags=re.IGNORECASE):
            codecs.append(codec)
    return codecs


def _normalize_codecs(codecs: list[str], supported: list[str] | None) -> list[str]:
    """Return canonical, de-duplicated codec names with SBC first."""
    supported_set = set(supported) if supported is not None else set(_SINK_CODECS_ORDER)
    normalized = ["SBC"]
    for raw in codecs:
        codec = _canonical_codec(raw)
        if codec is None:
            raise ValueError(f"Unsupported codec: {raw}")
        if codec not in supported_set:
            raise ValueError(f"Codec not supported by BlueALSA: {codec}")
        if codec not in normalized:
            normalized.append(codec)
    return normalized


def get_configured_codecs() -> list[str]:
    """Return the codec list stored in /var/lib/bluezard/bluealsa-codecs.env."""
    try:
        text = Path(BLUEALSA_CODECS_ENV).read_text()
        m = re.search(r"BLUEALSA_CODECS=(.+)", text)
        if m:
            return _normalize_codecs(re.findall(r"-c\s+(\S+)", m.group(1)), supported=None)
    except Exception:
        pass
    return ["SBC"]


async def set_system_codecs(codecs: list[str]) -> list[str]:
    """Write codec prefs to /var/lib/bluezard/ and restart bluealsa via D-Bus systemd.

    Uses polkit to authorize the restart without NoNewPrivileges bypass.
    """
    codecs = _normalize_codecs(codecs, supported=get_supported_codecs())
    flags = " ".join(f"-c {c}" for c in codecs)
    path = Path(BLUEALSA_CODECS_ENV)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"BLUEALSA_CODECS={flags}\n")

    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect("org.freedesktop.systemd1", "/org/freedesktop/systemd1")
        systemd = bus.get_proxy_object("org.freedesktop.systemd1", "/org/freedesktop/systemd1", intro)
        manager = systemd.get_interface("org.freedesktop.systemd1.Manager")
        await manager.call_restart_unit("bluealsa.service", "replace")
    finally:
        if bus is not None:
            bus.disconnect()
    return codecs


async def get_system_codecs() -> list[str]:
    """Return A2DP sink codec names supported by the running BlueALSA daemon."""
    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
        root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
        props = root.get_interface("org.freedesktop.DBus.Properties")
        codecs = _unpack(await props.call_get("org.bluealsa.Manager1", "Codecs"))
        return [c.split(":", 1)[1] for c in codecs if c.startswith("A2DP-sink:")]
    except Exception as exc:
        logger.debug("get_system_codecs failed: %s", exc)
        return []
    finally:
        if bus is not None:
            bus.disconnect()


def volume_pct_to_bluealsa(pct: int) -> int:
    """Map UI volume 0–100 to BlueALSA PCM volume 0–127."""
    pct = max(0, min(100, pct))
    return round(pct * 127 / 100)


def volume_bluealsa_to_pct(level: int) -> int:
    """Map BlueALSA PCM volume 0–127 to UI volume 0–100."""
    level = max(0, min(127, level))
    return round(level * 100 / 127)


def _pcm_paths_for_address(
    objects: dict[str, Any],
    address: str | None = None,
) -> list[str]:
    """Return BlueALSA PCM object paths for A2DP sink streams."""
    target = address.upper() if address else None
    paths: list[str] = []
    for path, ifaces in objects.items():
        props = ifaces.get(PCM_IFACE)
        if not props:
            continue
        unpacked = _unpack(props)
        dev = pcm_device_address(unpacked.get("Device"))
        transport = str(unpacked.get("Transport", "")).upper()
        if not dev or "A2DP" not in transport:
            continue
        if target and dev != target:
            continue
        paths.append(path)
    return paths


async def _find_pcm_path(bus: Any, address: str) -> str | None:
    """Return the BlueALSA D-Bus object path for the A2DP sink PCM of a device."""
    intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
    root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
    manager = root.get_interface(OBJ_MANAGER_IFACE)
    objects = _unpack(await manager.call_get_managed_objects())
    paths = _pcm_paths_for_address(objects, address)
    return paths[0] if paths else None


async def _pcm_props(bus: Any, path: str) -> Any:
    intro = await bus.introspect(BLUEALSA_SERVICE, path)
    pcm = bus.get_proxy_object(BLUEALSA_SERVICE, path, intro)
    return pcm.get_interface("org.freedesktop.DBus.Properties")


async def _read_pcm_volume(bus: Any, path: str) -> int | None:
    props = await _pcm_props(bus, path)
    levels = _unpack(await props.call_get(PCM_IFACE, "Volume"))
    if not levels:
        return None
    avg = sum(int(level) for level in levels) / len(levels)
    return volume_bluealsa_to_pct(int(round(avg)))


async def _write_pcm_volume(bus: Any, path: str, volume: int) -> None:
    """Set Absolute Volume (SoftVolume off) so phone AVRCP stays linked.

    Audible attenuation is applied by bluealsa-aplay via an ALSA softvol mixer
    when SoftVolume is native/pass-through.
    """
    level = volume_pct_to_bluealsa(volume)
    props = await _pcm_props(bus, path)
    channels = int(_unpack(await props.call_get(PCM_IFACE, "Channels")) or 2)
    await props.call_set(PCM_IFACE, "SoftVolume", Variant("b", False))
    await props.call_set(
        PCM_IFACE,
        "Volume",
        Variant("ay", bytes([level] * max(1, channels))),
    )


async def get_device_volume(address: str) -> int | None:
    """Return BlueALSA Absolute Volume for a device (0–100)."""
    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
        root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
        manager = root.get_interface(OBJ_MANAGER_IFACE)
        objects = _unpack(await manager.call_get_managed_objects())
        paths = _pcm_paths_for_address(objects, address)
        if not paths:
            return None
        return await _read_pcm_volume(bus, paths[0])
    except Exception as exc:
        logger.debug("get_device_volume failed for %s: %s", address, exc)
        return None
    finally:
        if bus is not None:
            bus.disconnect()


async def set_device_volume(address: str, volume: int) -> None:
    """Set Absolute Volume for a device (0–100); keeps phone AVRCP linked."""
    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
        root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
        manager = root.get_interface(OBJ_MANAGER_IFACE)
        objects = _unpack(await manager.call_get_managed_objects())
        paths = _pcm_paths_for_address(objects, address)
        for path in paths:
            await _write_pcm_volume(bus, path, volume)
    except Exception as exc:
        logger.debug("set_device_volume failed for %s: %s", address, exc)
        raise
    finally:
        if bus is not None:
            bus.disconnect()


async def get_volume() -> int | None:
    """Return Absolute Volume for the first available A2DP PCM (0–100)."""
    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
        root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
        manager = root.get_interface(OBJ_MANAGER_IFACE)
        objects = _unpack(await manager.call_get_managed_objects())
        paths = _pcm_paths_for_address(objects)
        if not paths:
            return None
        return await _read_pcm_volume(bus, paths[0])
    except Exception as exc:
        logger.debug("get_volume failed: %s", exc)
        return None
    finally:
        if bus is not None:
            bus.disconnect()


async def set_volume(volume: int) -> None:
    """Set Absolute Volume on all A2DP PCM streams (0–100)."""
    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await bus.introspect(BLUEALSA_SERVICE, BLUEALSA_ROOT)
        root = bus.get_proxy_object(BLUEALSA_SERVICE, BLUEALSA_ROOT, intro)
        manager = root.get_interface(OBJ_MANAGER_IFACE)
        objects = _unpack(await manager.call_get_managed_objects())
        paths = _pcm_paths_for_address(objects)
        for path in paths:
            await _write_pcm_volume(bus, path, volume)
    except Exception as exc:
        logger.debug("set_volume failed: %s", exc)
        raise
    finally:
        if bus is not None:
            bus.disconnect()


async def get_device_codecs(address: str) -> list[str]:
    """Return available codec names for a device via BlueALSA GetCodecs."""
    bus = None
    try:
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        path = await _find_pcm_path(bus, address)
        if not path:
            return []
        intro = await bus.introspect(BLUEALSA_SERVICE, path)
        pcm = bus.get_proxy_object(BLUEALSA_SERVICE, path, intro)
        iface = pcm.get_interface(PCM_IFACE)
        result = _unpack(await iface.call_get_codecs())
        return list(result.keys()) if isinstance(result, dict) else []
    except Exception as exc:
        logger.debug("GetCodecs failed for %s: %s", address, exc)
        return []
    finally:
        if bus is not None:
            bus.disconnect()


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

        # "Rate" (v4.1+) replaces "Sampling" (v4.0)
        sampling = props.get("Rate") or props.get("Sampling")
        # Total latency = transport delay + client buffer delay (v4.2+ splits these)
        delay = props.get("Delay") or 0
        client_delay = props.get("ClientDelay") or 0
        total_delay = delay + client_delay
        codec = props.get("Codec")
        config = props.get("CodecConfiguration") or b""

        result = {
            "available": True,
            "address": dev,
            "sample_rate_hz": int(sampling) if sampling else None,
            "jitter_buffer_ms": round(float(total_delay) / 10.0, 1) if total_delay else None,
            "throughput_kbps": None,
            "codec": str(codec) if codec else None,
        }

        if result["sample_rate_hz"] and codec:
            codec_name = str(codec).upper()
            cfg = bytes(config) if isinstance(config, (bytes, bytearray)) else b""
            if codec_name == "SBC":
                if len(cfg) >= 4:
                    result["throughput_kbps"] = estimate_sbc_bitrate_kbps(
                        cfg, result["sample_rate_hz"]
                    )
                else:
                    # Some BlueALSA builds omit CodecConfiguration while streaming.
                    result["throughput_kbps"] = estimate_sbc_bitrate_kbps(
                        bytes([0x21, 0x15, 0x02, 0x35]),
                        result["sample_rate_hz"],
                    )
            elif codec_name == "AAC":
                result["throughput_kbps"] = estimate_aac_bitrate_kbps(cfg)
            elif codec_name == "APTX":
                result["throughput_kbps"] = estimate_aptx_bitrate_kbps(result["sample_rate_hz"])
            elif codec_name == "APTX-HD":
                result["throughput_kbps"] = estimate_aptxhd_bitrate_kbps()

        return result
    except Exception as exc:
        logger.debug("Stream metrics unavailable: %s", exc)
        return empty
    finally:
        if bus is not None:
            bus.disconnect()
