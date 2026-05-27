"""Pydantic models for adapters, devices, events, and API responses."""

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

# Well-known A2DP UUIDs (short and full forms)
A2DP_SOURCE_UUID = "0000110a-0000-1000-8000-00805f9b34fb"  # phone/source role
A2DP_SINK_UUID = "0000110b-0000-1000-8000-00805f9b34fb"    # speaker/sink role


class AdapterModel(BaseModel):
    hci: str = Field(description="Adapter HCI name, e.g. hci0")
    path: str = Field(description="D-Bus object path")
    address: str = Field(description="Bluetooth MAC address")
    name: str = Field(default="", description="System hostname used as BT name")
    alias: str = Field(default="", description="Friendly adapter alias")
    powered: bool = Field(default=False)
    discoverable: bool = Field(default=False)
    discoverable_timeout: int = Field(default=180)
    pairable: bool = Field(default=False)
    pairable_timeout: int = Field(default=180)
    discovering: bool = Field(default=False)


class TrackModel(BaseModel):
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration: int | None = None  # milliseconds
    artwork: str | None = None   # data URL (base64-encoded image) or None


class DeviceModel(BaseModel):
    address: str = Field(description="Bluetooth MAC address (upper-case colon-separated)")
    path: str = Field(description="D-Bus object path")
    name: str | None = Field(default=None, description="Device name as advertised")
    alias: str | None = Field(default=None, description="User-assigned alias or name")
    paired: bool = Field(default=False)
    trusted: bool = Field(default=False)
    connected: bool = Field(default=False)
    blocked: bool = Field(default=False)
    rssi: int | None = Field(default=None, description="Signal strength (dBm), None if not scanning")
    uuids: list[str] = Field(default_factory=list)
    icon: str | None = Field(default=None, description="BlueZ device icon hint")
    adapter: str = Field(default="", description="Parent adapter HCI name")
    a2dp: bool = Field(default=False, description="Has A2DP capability")
    track: TrackModel | None = Field(default=None, description="AVRCP current track metadata")
    player_status: str | None = Field(default=None, description="AVRCP player status: playing/paused/stopped")
    last_seen: float | None = Field(default=None, description="Unix timestamp of last connection")

    @property
    def display_name(self) -> str:
        return self.alias or self.name or self.address

    def model_post_init(self, __context: Any) -> None:
        self.a2dp = A2DP_SOURCE_UUID in self.uuids or A2DP_SINK_UUID in self.uuids


class EventType(str, Enum):
    DEVICE_ADDED = "device_added"
    DEVICE_REMOVED = "device_removed"
    DEVICE_CHANGED = "device_changed"
    ADAPTER_CHANGED = "adapter_changed"
    STATUS = "status"
    ERROR = "error"
    INFO = "info"


class EventMessage(BaseModel):
    type: EventType
    data: dict[str, Any]
    timestamp: float


class StatusResponse(BaseModel):
    adapters: list[AdapterModel]
    devices: list[DeviceModel]
    bluealsa_active: bool = False
    bluetooth_active: bool = False


class ActionResponse(BaseModel):
    success: bool
    message: str
    data: dict[str, Any] | None = None


# --- Request bodies ---

class SetPowerRequest(BaseModel):
    powered: bool


class SetScanRequest(BaseModel):
    scanning: bool


class SetDiscoverableRequest(BaseModel):
    enabled: bool
    timeout: int = Field(default=180, ge=0, le=3600)


class SetPairableRequest(BaseModel):
    enabled: bool
    timeout: int = Field(default=180, ge=0, le=3600)


class TrustRequest(BaseModel):
    trusted: bool = True


class SetDeviceAliasRequest(BaseModel):
    alias: str = Field(..., min_length=1, max_length=248)


class VolumeRequest(BaseModel):
    volume: int = Field(ge=0, le=100, description="Volume level 0–100")
