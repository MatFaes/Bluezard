"""
BlueZ D-Bus manager.

Uses dbus-next (asyncio) to interact with BlueZ over the system bus.
No bluetoothctl parsing — all operations go through D-Bus directly.

Key BlueZ D-Bus interfaces used:
  org.freedesktop.DBus.ObjectManager  — enumerate adapters/devices, watch add/remove
  org.freedesktop.DBus.Properties     — get/set adapter and device properties
  org.bluez.Adapter1                  — StartDiscovery, StopDiscovery, RemoveDevice
  org.bluez.Device1                   — Connect, Disconnect, Pair
"""

from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Awaitable
from urllib.parse import unquote, urlparse

from dbus_next.aio import MessageBus
from dbus_next.constants import BusType
from dbus_next.errors import DBusError
from dbus_next import Variant
from dbus_next.service import ServiceInterface, method as dbus_method

from .config import settings
from .models import A2DP_SOURCE_UUID, A2DP_SINK_UUID, AdapterModel, DeviceModel, TrackModel
from .player import player_manager

logger = logging.getLogger(__name__)

BLUEZ_SERVICE      = "org.bluez"
ADAPTER_IFACE      = "org.bluez.Adapter1"
DEVICE_IFACE       = "org.bluez.Device1"
PROPS_IFACE        = "org.freedesktop.DBus.Properties"
OBJ_MANAGER_IFACE  = "org.freedesktop.DBus.ObjectManager"
AGENT_MANAGER_IFACE  = "org.bluez.AgentManager1"
AGENT_PATH           = "/org/bluezard/agent"
MEDIA_PLAYER_IFACE   = "org.bluez.MediaPlayer1"
MEDIA_CONTROL_IFACE  = "org.bluez.MediaControl1"

_ARTWORK_MAX_BYTES = 1_000_000
_ARTWORK_ALLOWED_ROOTS = (Path("/tmp"), Path("/var/tmp"), Path("/run/user"))
_ARTWORK_ALLOWED_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


# ---------------------------------------------------------------------------
# BlueZ Agent — auto-accepts A2DP connections (NoInputNoOutput)
# ---------------------------------------------------------------------------

class _BlueZAgent(ServiceInterface):
    """Minimal BlueZ agent that auto-accepts all service authorizations.

    Without a registered agent, BlueZ rejects A2DP connections with:
      "Authentication attempt without agent / Access denied: Rejected"
    """

    def __init__(self, is_allowed: Callable[[str, str | None], bool]) -> None:
        super().__init__("org.bluez.Agent1")
        self._is_allowed = is_allowed

    @dbus_method()
    def Release(self):
        pass

    @dbus_method()
    def RequestAuthorization(self, device: 'o'):  # noqa: F821
        if not self._is_allowed(device, None):
            logger.warning("Agent: RequestAuthorization from %s rejected", device)
            raise DBusError("org.bluez.Error.Rejected", "Pairing window is not active")
        logger.debug("Agent: RequestAuthorization from %s accepted", device)

    @dbus_method()
    def RequestConfirmation(self, device: 'o', passkey: 'u'):  # noqa: F821
        # iOS devices call this even for NoInputNoOutput agents (SSP numeric comparison).
        # Auto-accept during the active pairing window; the user already initiated pairing.
        if not self._is_allowed(device, None):
            logger.warning("Agent: RequestConfirmation from %s passkey=%d rejected", device, passkey)
            raise DBusError("org.bluez.Error.Rejected", "Pairing window is not active")
        logger.info("Agent: RequestConfirmation from %s passkey=%06d accepted", device, passkey)

    @dbus_method()
    def AuthorizeService(self, device: 'o', uuid: 's'):  # noqa: F821
        if not self._is_allowed(device, uuid):
            logger.warning("Agent: AuthorizeService %s for %s rejected", uuid, device)
            raise DBusError("org.bluez.Error.Rejected", "Pairing window is not active")
        logger.debug("Agent: AuthorizeService %s for %s accepted", uuid, device)

    @dbus_method()
    def Cancel(self):
        pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _unpack(value: Any) -> Any:
    """Recursively unwrap dbus-next Variant wrappers to plain Python values."""
    if isinstance(value, Variant):
        return _unpack(value.value)
    if isinstance(value, dict):
        return {k: _unpack(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unpack(i) for i in value]
    return value


def _read_artwork(image_path: str | None) -> str | None:
    """Read an artwork file from disk and return a base64 data URL, or None."""
    if not image_path:
        return None
    try:
        parsed = urlparse(image_path)
        if parsed.scheme and parsed.scheme != "file":
            return None
        raw_path = unquote(parsed.path) if parsed.scheme == "file" else image_path
        p = Path(raw_path).resolve(strict=True)
        if not any(p.is_relative_to(root) for root in _ARTWORK_ALLOWED_ROOTS):
            return None
        if not p.is_file():
            return None
        stat = p.stat()
        if stat.st_size <= 0 or stat.st_size > _ARTWORK_MAX_BYTES:
            return None
        mime = mimetypes.guess_type(str(p))[0]
        if mime not in _ARTWORK_ALLOWED_MIMES:
            return None
        raw = p.read_bytes()
        if not _looks_like_raster_image(raw, mime):
            return None
        data = base64.b64encode(raw).decode("ascii")
        return f"data:{mime};base64,{data}"
    except Exception:
        return None


def _looks_like_raster_image(raw: bytes, mime: str) -> bool:
    if mime == "image/jpeg":
        return raw.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/gif":
        return raw.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def _hci_from_path(path: str) -> str:
    """'/org/bluez/hci0'  →  'hci0'"""
    return PurePosixPath(path).name


def _addr_from_path(path: str) -> str:
    """'/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF'  →  'AA:BB:CC:DD:EE:FF'"""
    return PurePosixPath(path).name[4:].replace("_", ":")


def _is_adapter_path(path: str) -> bool:
    parts = path.split("/")
    # e.g. ['', 'org', 'bluez', 'hci0']
    return len(parts) == 4 and parts[-1].startswith("hci")


def _is_device_path(path: str) -> bool:
    parts = path.split("/")
    # e.g. ['', 'org', 'bluez', 'hci0', 'dev_AA_BB_...']
    return len(parts) == 5 and parts[-1].startswith("dev_")


def _device_path_from_player(player_path: str) -> str:
    """/org/bluez/hci0/dev_AA_BB/.../player0  →  /org/bluez/hci0/dev_AA_BB_..."""
    return str(PurePosixPath(player_path).parent)


# ---------------------------------------------------------------------------
# BluezManager
# ---------------------------------------------------------------------------

class BluezManager:
    """
    Maintains a live mirror of BlueZ adapter and device state.

    Subscribes to D-Bus signals:
      • InterfacesAdded / InterfacesRemoved — objects appear/disappear
      • PropertiesChanged                  — per-object property updates
    """

    def __init__(self) -> None:
        self._bus: MessageBus | None = None
        # D-Bus path → unpacked property dict
        self._adapters: dict[str, dict[str, Any]] = {}
        self._devices: dict[str, dict[str, Any]] = {}
        self._media_players: dict[str, dict[str, Any]] = {}  # player_path → props
        self._last_seen: dict[str, float] = {}  # address → unix timestamp of last connection
        self._state_store = None
        self._event_callbacks: list[EventCallback] = []
        self._running = False
        self.exclusive_sink: bool = settings.exclusive_sink

    def configure_state_store(self, store: Any, initial_last_seen: dict[str, float] | None = None) -> None:
        self._state_store = store
        if initial_last_seen:
            self._last_seen = {addr.upper(): ts for addr, ts in initial_last_seen.items()}

    def _note_last_seen(self, address: str, when: float | None = None) -> None:
        ts = when if when is not None else time.time()
        addr = address.upper()
        self._last_seen[addr] = ts
        if self._state_store is not None:
            asyncio.ensure_future(self._state_store.note_device_last_seen(addr, ts))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Connect to system bus, load initial state, subscribe to signals."""
        self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        logger.info("Connected to system D-Bus")

        try:
            introspection = await self._bus.introspect(BLUEZ_SERVICE, "/")
        except DBusError as exc:
            raise RuntimeError(
                f"Cannot introspect org.bluez — is bluetooth.service running? ({exc})"
            ) from exc

        root = self._bus.get_proxy_object(BLUEZ_SERVICE, "/", introspection)
        om = root.get_interface(OBJ_MANAGER_IFACE)

        # Subscribe to add/remove before reading initial state to avoid races
        om.on_interfaces_added(self._on_interfaces_added_sync)
        om.on_interfaces_removed(self._on_interfaces_removed_sync)

        objects = _unpack(await om.call_get_managed_objects())
        for path, ifaces in objects.items():
            await self._register_object(path, ifaces)

        await self._register_agent()

        self._running = True
        logger.info(
            "BluezManager ready — %d adapter(s), %d device(s)",
            len(self._adapters),
            len(self._devices),
        )

    async def _register_agent(self) -> None:
        """Register a NoInputNoOutput agent so BlueZ can authorize A2DP connections."""
        try:
            self._bus.export(AGENT_PATH, _BlueZAgent(self._agent_authorization_allowed))
            am_intro = await self._bus.introspect(BLUEZ_SERVICE, "/org/bluez")
            am_obj = self._bus.get_proxy_object(BLUEZ_SERVICE, "/org/bluez", am_intro)
            am = am_obj.get_interface(AGENT_MANAGER_IFACE)
            await am.call_register_agent(AGENT_PATH, "NoInputNoOutput")
            await am.call_request_default_agent(AGENT_PATH)
            logger.info("BlueZ agent registered at %s", AGENT_PATH)
        except DBusError as exc:
            logger.warning("Could not register BlueZ agent: %s", exc)

    def _agent_authorization_allowed(self, device_path: str, uuid: str | None) -> bool:
        """Allow known/trusted devices always, and new devices only during pairing mode."""
        props = self._devices.get(device_path)
        if props and props.get("Trusted"):
            return True
        return any(
            bool(adapter.get("Pairable") or adapter.get("Discoverable"))
            for adapter in self._adapters.values()
        )

    async def stop(self) -> None:
        self._running = False
        if self._bus:
            self._bus.disconnect()
            logger.info("D-Bus connection closed")

    # ------------------------------------------------------------------
    # Event subscription
    # ------------------------------------------------------------------

    def on_event(self, callback: EventCallback) -> None:
        self._event_callbacks.append(callback)

    async def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"type": event_type, "data": data, "timestamp": time.time()}
        for cb in self._event_callbacks:
            try:
                await cb(payload)
            except Exception as exc:
                logger.error("Event callback error: %s", exc)

    # ------------------------------------------------------------------
    # Object registration and per-object signal subscription
    # ------------------------------------------------------------------

    async def _register_object(self, path: str, ifaces: dict[str, Any]) -> None:
        if ADAPTER_IFACE in ifaces:
            if not self._adapter_is_managed(path):
                logger.debug("Ignoring adapter outside configured scope: %s", path)
                return
            self._adapters[path] = dict(ifaces[ADAPTER_IFACE])
            await self._subscribe_props(path)
            logger.debug("Adapter registered: %s", path)

        if DEVICE_IFACE in ifaces:
            if not self._device_is_managed(path, ifaces[DEVICE_IFACE]):
                logger.debug("Ignoring device outside configured adapter: %s", path)
                return
            self._devices[path] = dict(ifaces[DEVICE_IFACE])
            addr = ifaces[DEVICE_IFACE].get("Address", _addr_from_path(path))
            if ifaces[DEVICE_IFACE].get("Connected"):
                self._note_last_seen(addr)
            await self._subscribe_props(path)
            logger.debug("Device registered: %s — %s",
                         ifaces[DEVICE_IFACE].get("Address", "?"),
                         ifaces[DEVICE_IFACE].get("Alias") or ifaces[DEVICE_IFACE].get("Name", ""))

        if MEDIA_PLAYER_IFACE in ifaces:
            if not self._media_player_is_managed(path):
                logger.debug("Ignoring media player outside configured adapter: %s", path)
                return
            self._media_players[path] = dict(ifaces[MEDIA_PLAYER_IFACE])
            await self._subscribe_props(path)
            logger.debug("MediaPlayer registered: %s", path)

    def _adapter_is_managed(self, path: str) -> bool:
        return not settings.bluez_adapter or _hci_from_path(path) == settings.bluez_adapter

    def _device_is_managed(self, path: str, props: dict[str, Any]) -> bool:
        if not settings.bluez_adapter:
            return True
        adapter_path = props.get("Adapter")
        if adapter_path:
            return _hci_from_path(adapter_path) == settings.bluez_adapter
        parent_hci = PurePosixPath(path).parent.name
        return parent_hci == settings.bluez_adapter

    def _media_player_is_managed(self, path: str) -> bool:
        if not settings.bluez_adapter:
            return True
        dev_path = PurePosixPath(_device_path_from_player(path))
        return dev_path.parent.name == settings.bluez_adapter

    def _make_props_handler(self, path: str):
        """Return a 3-parameter callback for on_properties_changed (dbus-next requirement)."""
        def handler(iface: str, changed: dict, invalid: list) -> None:
            asyncio.ensure_future(
                self._on_properties_changed(path, iface, _unpack(changed))
            )
        return handler

    async def _subscribe_props(self, path: str) -> None:
        """Subscribe to PropertiesChanged on a specific object path."""
        try:
            introspection = await self._bus.introspect(BLUEZ_SERVICE, path)
            obj = self._bus.get_proxy_object(BLUEZ_SERVICE, path, introspection)
            props = obj.get_interface(PROPS_IFACE)
            props.on_properties_changed(self._make_props_handler(path))
        except DBusError as exc:
            logger.warning("Could not subscribe to properties on %s: %s", path, exc)

    # ------------------------------------------------------------------
    # D-Bus signal handlers
    # ------------------------------------------------------------------

    def _on_interfaces_added_sync(self, path: str, ifaces: dict) -> None:
        asyncio.ensure_future(self._handle_interfaces_added(path, _unpack(ifaces)))

    def _on_interfaces_removed_sync(self, path: str, ifaces: list) -> None:
        asyncio.ensure_future(self._handle_interfaces_removed(path, ifaces))

    async def _handle_interfaces_added(self, path: str, ifaces: dict) -> None:
        await self._register_object(path, ifaces)
        if DEVICE_IFACE in ifaces:
            if path not in self._devices:
                return
            device = self._build_device(path, self._devices[path])
            await self._emit("device_added", device.model_dump())
            await self._sync_player_for_device(path)
        elif ADAPTER_IFACE in ifaces:
            if path not in self._adapters:
                return
            adapter = self._build_adapter(path, self._adapters[path])
            await self._emit("adapter_changed", adapter.model_dump())
        elif MEDIA_PLAYER_IFACE in ifaces:
            if path not in self._media_players:
                return
            if self.exclusive_sink:
                await self._disconnect_other_players(path)
            await self._emit_device_changed_for_player(path)

    async def _handle_interfaces_removed(self, path: str, ifaces: list) -> None:
        if DEVICE_IFACE in ifaces and path in self._devices:
            addr = self._devices[path].get("Address", _addr_from_path(path))
            del self._devices[path]
            await self._emit("device_removed", {"address": addr, "path": path})
            await player_manager.deactivate(addr)
            logger.debug("Device removed: %s", addr)

        if ADAPTER_IFACE in ifaces and path in self._adapters:
            del self._adapters[path]
            await self._emit("adapter_changed", {"path": path, "removed": True})
            logger.debug("Adapter removed: %s", path)

        if MEDIA_PLAYER_IFACE in ifaces and path in self._media_players:
            del self._media_players[path]
            await self._emit_device_changed_for_player(path)
            logger.debug("MediaPlayer removed: %s", path)

    async def _emit_device_changed_for_player(self, player_path: str) -> None:
        """Re-emit device_changed for the device owning this media player."""
        dev_path = _device_path_from_player(player_path)
        if dev_path in self._devices:
            device = self._build_device(dev_path, self._devices[dev_path])
            await self._emit("device_changed", device.model_dump())

    async def _on_properties_changed(
        self, path: str, iface_name: str, changed: dict[str, Any]
    ) -> None:
        if iface_name == ADAPTER_IFACE and path in self._adapters:
            self._adapters[path].update(changed)
            adapter = self._build_adapter(path, self._adapters[path])
            await self._emit("adapter_changed", adapter.model_dump())
            logger.debug("Adapter %s changed: %s", _hci_from_path(path), list(changed))

        elif iface_name == DEVICE_IFACE and path in self._devices:
            self._devices[path].update(changed)
            addr = self._devices[path].get("Address", _addr_from_path(path))
            if "Connected" in changed:
                self._note_last_seen(addr)
            elif changed.get("Paired") is True:
                self._note_last_seen(addr)
            if {"Connected", "Trusted", "UUIDs"} & set(changed):
                await self._sync_player_for_device(path)
            device = self._build_device(path, self._devices[path])
            await self._emit("device_changed", device.model_dump())
            logger.debug("Device %s changed: %s",
                         self._devices[path].get("Address", "?"), list(changed))
            # Auto-trust on first pairing so the device can reconnect automatically
            if changed.get("Paired") is True and not self._devices[path].get("Trusted"):
                try:
                    await self.trust_device(device.address)
                    logger.info("Auto-trusted %s", device.address)
                except DBusError as exc:
                    logger.warning("Auto-trust failed for %s: %s", device.address, exc)

        elif iface_name == MEDIA_PLAYER_IFACE and path in self._media_players:
            self._media_players[path].update(changed)
            logger.debug("MediaPlayer %s changed: %s", path, list(changed))
            await self._emit_device_changed_for_player(path)

    # ------------------------------------------------------------------
    # Model builders
    # ------------------------------------------------------------------

    def _build_adapter(self, path: str, props: dict) -> AdapterModel:
        return AdapterModel(
            hci=_hci_from_path(path),
            path=path,
            address=props.get("Address", ""),
            name=props.get("Name", ""),
            alias=props.get("Alias", ""),
            powered=props.get("Powered", False),
            discoverable=props.get("Discoverable", False),
            discoverable_timeout=props.get("DiscoverableTimeout", 180),
            pairable=props.get("Pairable", False),
            pairable_timeout=props.get("PairableTimeout", 180),
            discovering=props.get("Discovering", False),
        )

    def _build_device(self, path: str, props: dict) -> DeviceModel:
        adapter_path = props.get("Adapter", "")

        # Find AVRCP metadata from any MediaPlayer1 child of this device
        track: TrackModel | None = None
        player_status: str | None = None
        for player_path, player_props in self._media_players.items():
            if _device_path_from_player(player_path) == path:
                player_status = player_props.get("Status")
                raw_track = player_props.get("Track") or {}
                _EMPTY = {"Not Provided", "Unknown", ""}

                def _field(v: str | None) -> str | None:
                    return None if (v is None or v in _EMPTY) else v

                title = _field(raw_track.get("Title"))
                artist = _field(raw_track.get("Artist"))
                if title or artist:
                    track = TrackModel(
                        title=title,
                        artist=artist,
                        album=_field(raw_track.get("Album")),
                        duration=raw_track.get("Duration"),
                        artwork=_read_artwork(raw_track.get("Image")),
                    )
                break

        address = props.get("Address", _addr_from_path(path))
        return DeviceModel(
            address=address,
            path=path,
            name=props.get("Name"),
            alias=props.get("Alias"),
            paired=props.get("Paired", False),
            trusted=props.get("Trusted", False),
            connected=props.get("Connected", False),
            blocked=props.get("Blocked", False),
            rssi=props.get("RSSI"),
            uuids=props.get("UUIDs", []),
            icon=props.get("Icon"),
            adapter=_hci_from_path(adapter_path) if adapter_path else "",
            track=track,
            player_status=player_status,
            last_seen=self._last_seen.get(address.upper()),
        )

    # ------------------------------------------------------------------
    # Read-only state accessors
    # ------------------------------------------------------------------

    def get_adapters(self) -> list[AdapterModel]:
        return [self._build_adapter(p, props) for p, props in self._adapters.items()]

    def get_devices(self) -> list[DeviceModel]:
        return [self._build_device(p, props) for p, props in self._devices.items()]

    def get_device(self, address: str) -> DeviceModel | None:
        for path, props in self._devices.items():
            if props.get("Address", "").upper() == address.upper():
                return self._build_device(path, props)
        return None

    def get_adapter(self, hci: str) -> AdapterModel | None:
        for path, props in self._adapters.items():
            if _hci_from_path(path) == hci:
                return self._build_adapter(path, props)
        return None

    # ------------------------------------------------------------------
    # Internal path lookups
    # ------------------------------------------------------------------

    def _device_path(self, address: str) -> str:
        for path, props in self._devices.items():
            if props.get("Address", "").upper() == address.upper():
                return path
        raise KeyError(f"Device not found: {address}")

    def _adapter_path(self, hci: str) -> str:
        for path in self._adapters:
            if _hci_from_path(path) == hci:
                return path
        raise KeyError(f"Adapter not found: {hci}")

    # ------------------------------------------------------------------
    # Low-level D-Bus helpers
    # ------------------------------------------------------------------

    async def _get_iface(self, path: str, iface_name: str):
        introspection = await self._bus.introspect(BLUEZ_SERVICE, path)
        obj = self._bus.get_proxy_object(BLUEZ_SERVICE, path, introspection)
        return obj.get_interface(iface_name)

    async def _set_property(
        self, path: str, iface_name: str, prop: str, sig: str, value: Any
    ) -> None:
        props = await self._get_iface(path, PROPS_IFACE)
        await props.call_set(iface_name, prop, Variant(sig, value))

    # ------------------------------------------------------------------
    # Adapter operations
    # ------------------------------------------------------------------

    async def set_adapter_power(self, hci: str, powered: bool) -> None:
        path = self._adapter_path(hci)
        await self._set_property(path, ADAPTER_IFACE, "Powered", "b", powered)

    async def set_discoverable(self, hci: str, enabled: bool, timeout: int = 180) -> None:
        path = self._adapter_path(hci)
        await self._set_property(path, ADAPTER_IFACE, "DiscoverableTimeout", "u", timeout)
        await self._set_property(path, ADAPTER_IFACE, "Discoverable", "b", enabled)

    async def set_pairable(self, hci: str, enabled: bool, timeout: int = 180) -> None:
        path = self._adapter_path(hci)
        await self._set_property(path, ADAPTER_IFACE, "PairableTimeout", "u", timeout)
        await self._set_property(path, ADAPTER_IFACE, "Pairable", "b", enabled)

    async def start_discovery(self, hci: str) -> None:
        iface = await self._get_iface(self._adapter_path(hci), ADAPTER_IFACE)
        await iface.call_start_discovery()

    async def stop_discovery(self, hci: str) -> None:
        iface = await self._get_iface(self._adapter_path(hci), ADAPTER_IFACE)
        await iface.call_stop_discovery()

    # ------------------------------------------------------------------
    # Device operations
    # ------------------------------------------------------------------

    async def pair_device(self, address: str) -> None:
        iface = await self._get_iface(self._device_path(address), DEVICE_IFACE)
        await iface.call_pair()

    async def connect_device(self, address: str) -> None:
        iface = await self._get_iface(self._device_path(address), DEVICE_IFACE)
        await iface.call_connect()

    async def disconnect_device(self, address: str) -> None:
        iface = await self._get_iface(self._device_path(address), DEVICE_IFACE)
        await iface.call_disconnect()

    async def trust_device(self, address: str, trusted: bool = True) -> None:
        path = self._device_path(address)
        await self._set_property(path, DEVICE_IFACE, "Trusted", "b", trusted)

    async def set_device_alias(self, address: str, alias: str) -> None:
        alias = alias.strip()
        if not alias:
            raise ValueError("alias cannot be empty")
        await self._set_property(
            self._device_path(address), DEVICE_IFACE, "Alias", "s", alias
        )

    async def media_control(self, address: str, action: str) -> None:
        """Send a media control command via org.bluez.MediaControl1.

        Supported actions: play, pause, stop, next, previous, fast_forward, rewind
        """
        valid = {"play", "pause", "stop", "next", "previous", "fast_forward", "rewind"}
        if action not in valid:
            raise ValueError(f"Invalid action '{action}'. Valid: {sorted(valid)}")
        path = self._device_path(address)
        iface = await self._get_iface(path, MEDIA_CONTROL_IFACE)
        method = "call_" + action
        await getattr(iface, method)()

    def _is_a2dp_trusted(self, props: dict) -> bool:
        uuids = [u.lower() for u in props.get("UUIDs", [])]
        return (
            props.get("Trusted", False)
            and (A2DP_SOURCE_UUID in uuids or A2DP_SINK_UUID in uuids)
        )

    def _should_run_player(self, props: dict) -> bool:
        if not self._is_a2dp_trusted(props):
            return False
        if settings.player_mode == "always_ready":
            return True
        return bool(props.get("Connected"))

    async def _sync_player_for_device(self, path: str) -> None:
        """Start or stop the per-device player according to current device state."""
        props = self._devices.get(path)
        if not props:
            return
        addr = props.get("Address", _addr_from_path(path))
        if self._should_run_player(props):
            await player_manager.activate(addr)
        else:
            await player_manager.deactivate(addr)

    async def _disconnect_other_players(self, new_player_path: str) -> None:
        """Disconnect all other connected A2DP devices (exclusive sink mode)."""
        new_dev_path = _device_path_from_player(new_player_path)
        for player_path in list(self._media_players):
            if player_path == new_player_path:
                continue
            dev_path = _device_path_from_player(player_path)
            if dev_path == new_dev_path or dev_path not in self._devices:
                continue
            address = self._devices[dev_path].get("Address")
            if not address:
                continue
            try:
                await self.disconnect_device(address)
                logger.info("Exclusive sink: disconnected %s", address)
            except Exception as exc:
                logger.debug("Could not disconnect %s: %s", address, exc)

    async def remove_device(self, address: str) -> None:
        dev_path = self._device_path(address)
        props = self._devices[dev_path]
        adapter_path = props.get("Adapter", "")
        if not adapter_path:
            raise KeyError(f"Cannot determine adapter for {address}")
        # BlueZ refuses RemoveDevice on a connected device
        if props.get("Connected"):
            try:
                dev_iface = await self._get_iface(dev_path, DEVICE_IFACE)
                await dev_iface.call_disconnect()
            except DBusError:
                pass
        adapter_iface = await self._get_iface(adapter_path, ADAPTER_IFACE)
        await adapter_iface.call_remove_device(dev_path)


# Singleton used by the FastAPI app
bluez_manager = BluezManager()
