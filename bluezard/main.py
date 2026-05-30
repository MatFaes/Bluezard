"""
Bluezard FastAPI application.

Provides:
  REST API  — adapter and device management
  WebSocket — live D-Bus event streaming to browsers
  Web UI    — single-page admin interface
"""

from __future__ import annotations

import logging
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from dbus_next.errors import DBusError
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field as PydanticField
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .auth import auth_allowed, require_auth
from .bluez import bluez_manager
from . import __version__
from .config import settings
from .player import player_manager
from .state import state_store
from .diagnostics import (
    get_alsa_cards,
    get_alsa_devices,
    get_full_diagnostics,
    get_service_logs,
    get_service_status,
    get_device_volume,
    get_volume,
    is_service_active,
    set_device_volume,
    set_volume,
)
from .models import (
    ActionResponse,
    SetDiscoverableRequest,
    SetPairableRequest,
    SetDeviceAliasRequest,
    SetPowerRequest,
    SetScanRequest,
    StatusResponse,
    TrustRequest,
    VolumeRequest,
)
from .websocket import ws_manager

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).parent

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def _setup_logging() -> None:
    level = logging.DEBUG if settings.debug else getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    # Quiet noisy libs
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("dbus_next").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# Application lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    _setup_logging()

    async def _forward_to_ws(event: dict) -> None:
        await ws_manager.broadcast(event)

    bluez_manager.on_event(_forward_to_ws)

    runtime_state = await state_store.load()

    # Initialise runtime settings from persisted UI state, falling back to .env defaults.
    if runtime_state.exclusive_sink is not None:
        bluez_manager.exclusive_sink = runtime_state.exclusive_sink

    bluez_manager.configure_state_store(state_store, runtime_state.device_last_seen)

    player_manager.default_pcm = (
        runtime_state.default_pcm
        if runtime_state.default_pcm is not None
        else settings.default_pcm or ""
    )
    for addr, pcm in runtime_state.device_pcm_map.items():
        player_manager.set_device_pcm(addr, pcm)

    try:
        await bluez_manager.start()
    except RuntimeError as exc:
        logger.error("BlueZ unavailable at startup: %s", exc)
        logger.warning("Bluezard will serve the UI but Bluetooth operations will fail until BlueZ is running.")

    # Activate players according to the configured lifecycle mode.
    for device in bluez_manager.get_devices():
        if device.a2dp and device.trusted and (
            settings.player_mode == "always_ready" or device.connected
        ):
            await player_manager.activate(device.address)

    yield

    await player_manager.stop_all()
    await bluez_manager.stop()


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Bluezard",
    description="BlueZ Audio Receiver Daemon",
    version=__version__,
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
)

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ok(message: str = "OK", data: dict | None = None) -> ActionResponse:
    return ActionResponse(success=True, message=message, data=data)


def _dbus_error_to_http(exc: DBusError) -> HTTPException:
    name = exc.type if hasattr(exc, "type") else str(exc)
    message = str(exc)
    if "NotFound" in name or "DoesNotExist" in name:
        return HTTPException(status_code=404, detail=message)
    if "NotAuthorized" in name or "NotPermitted" in name:
        return HTTPException(status_code=403, detail=message)
    if "AlreadyExists" in name or "AlreadyConnected" in name:
        return HTTPException(status_code=409, detail="Bluetooth operation is already complete")
    if "InProgress" in name:
        return HTTPException(status_code=409, detail="Bluetooth operation already in progress")
    if "NotReady" in name:
        return HTTPException(status_code=409, detail="Bluetooth adapter is not ready")
    if "AuthenticationFailed" in name or "AuthenticationRejected" in name:
        return HTTPException(status_code=403, detail="Bluetooth authentication failed")
    return HTTPException(status_code=503, detail=message)


def _validate_pcm(pcm: str) -> str:
    pcm = pcm.strip()
    if not pcm:
        return ""
    if len(pcm) > 128 or not re.fullmatch(r"[A-Za-z0-9_.:,=/+-]+", pcm):
        raise HTTPException(status_code=400, detail="Invalid PCM value")
    return pcm


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok"}


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    """Serve service worker from root scope so it can control the whole origin."""
    return FileResponse(
        str(BASE_DIR / "static" / "sw.js"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


@app.head("/favicon.ico", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(str(BASE_DIR / "static" / "favicon.ico"), media_type="image/x-icon")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "version": __version__,
            "host": request.base_url.hostname,
        },
    )


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

@app.get("/api/status", response_model=StatusResponse, dependencies=[Depends(require_auth)])
async def get_status():
    """Full status snapshot: adapters, devices, service health."""
    bt_active, bluealsa_active = await _service_health()
    return StatusResponse(
        adapters=bluez_manager.get_adapters(),
        devices=bluez_manager.get_devices(),
        bluetooth_active=bt_active,
        bluealsa_active=bluealsa_active,
    )


async def _service_health() -> tuple[bool, bool]:
    import asyncio
    bt, bla = await asyncio.gather(
        is_service_active("bluetooth"),
        is_service_active("bluealsa"),
        return_exceptions=True,
    )
    return (
        bool(bt) if not isinstance(bt, Exception) else False,
        bool(bla) if not isinstance(bla, Exception) else False,
    )


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

@app.get("/api/adapters", dependencies=[Depends(require_auth)])
async def list_adapters():
    return {"adapters": [a.model_dump() for a in bluez_manager.get_adapters()]}


@app.get("/api/adapters/{hci}", dependencies=[Depends(require_auth)])
async def get_adapter(hci: str):
    adapter = bluez_manager.get_adapter(hci)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"Adapter {hci} not found")
    return adapter.model_dump()


@app.post("/api/adapters/{hci}/power", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def set_power(hci: str, body: SetPowerRequest):
    try:
        await bluez_manager.set_adapter_power(hci, body.powered)
        return _ok(f"Adapter {hci} powered {'on' if body.powered else 'off'}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Adapter {hci} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/adapters/{hci}/scan", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def set_scan(hci: str, body: SetScanRequest):
    try:
        if body.scanning:
            await bluez_manager.start_discovery(hci)
            return _ok(f"Scan started on {hci}")
        else:
            await bluez_manager.stop_discovery(hci)
            return _ok(f"Scan stopped on {hci}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Adapter {hci} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/adapters/{hci}/discoverable", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def set_discoverable(hci: str, body: SetDiscoverableRequest):
    try:
        await bluez_manager.set_discoverable(hci, body.enabled, body.timeout)
        state = "enabled" if body.enabled else "disabled"
        return _ok(f"Discoverable {state} on {hci} (timeout {body.timeout}s)")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Adapter {hci} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/adapters/{hci}/pairable", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def set_pairable(hci: str, body: SetPairableRequest):
    try:
        await bluez_manager.set_pairable(hci, body.enabled, body.timeout)
        state = "enabled" if body.enabled else "disabled"
        return _ok(f"Pairable {state} on {hci} (timeout {body.timeout}s)")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Adapter {hci} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------

@app.get("/api/devices", dependencies=[Depends(require_auth)])
async def list_devices():
    return {"devices": [d.model_dump() for d in bluez_manager.get_devices()]}


@app.get("/api/devices/{address}", dependencies=[Depends(require_auth)])
async def get_device(address: str):
    device = bluez_manager.get_device(address)
    if not device:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    return device.model_dump()


@app.post("/api/devices/{address}/pair", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def pair_device(address: str):
    try:
        await bluez_manager.pair_device(address)
        return _ok(f"Pairing initiated with {address}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/devices/{address}/trust", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def trust_device(address: str, body: TrustRequest):
    try:
        await bluez_manager.trust_device(address, body.trusted)
        state = "trusted" if body.trusted else "untrusted"
        return _ok(f"Device {address} {state}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/devices/{address}/alias", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def set_device_alias(address: str, body: SetDeviceAliasRequest):
    try:
        await bluez_manager.set_device_alias(address, body.alias)
        return _ok(f"Renamed {address}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/devices/{address}/connect", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def connect_device(address: str):
    try:
        await bluez_manager.connect_device(address)
        return _ok(f"Connect initiated to {address}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/devices/{address}/disconnect", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def disconnect_device(address: str):
    try:
        await bluez_manager.disconnect_device(address)
        return _ok(f"Disconnected {address}")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.delete("/api/devices/{address}", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def remove_device(address: str):
    try:
        await bluez_manager.remove_device(address)
        return _ok(f"Device {address} removed")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


@app.post("/api/devices/{address}/media/{action}", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def media_control(address: str, action: str):
    valid = {"play", "pause", "stop", "next", "previous", "fast_forward", "rewind"}
    if action not in valid:
        raise HTTPException(status_code=400, detail=f"Invalid action. Valid: {sorted(valid)}")
    try:
        await bluez_manager.media_control(address, action)
        return _ok(action.capitalize())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device {address} not found")
    except DBusError as exc:
        raise _dbus_error_to_http(exc)


# ---------------------------------------------------------------------------
# Volume
# ---------------------------------------------------------------------------

@app.get("/api/volume", dependencies=[Depends(require_auth)])
async def api_get_volume():
    vol = await get_volume()
    return {"volume": vol}


@app.post("/api/volume", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def api_set_volume(body: VolumeRequest):
    await set_volume(body.volume)
    return _ok(f"Volume set to {body.volume}%", {"volume": body.volume})


@app.get("/api/devices/{address}/volume", dependencies=[Depends(require_auth)])
async def api_get_device_volume(address: str):
    vol = await get_device_volume(address)
    return {"volume": vol}


@app.post("/api/devices/{address}/volume", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def api_set_device_volume_endpoint(address: str, body: VolumeRequest):
    await set_device_volume(address, body.volume)
    return _ok(f"Volume set to {body.volume}%", {"volume": body.volume})


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class SettingsRequest(BaseModel):
    exclusive_sink: bool | None = None
    default_pcm: str | None = None


@app.get("/api/settings", dependencies=[Depends(require_auth)])
async def api_get_settings():
    return {
        "exclusive_sink": bluez_manager.exclusive_sink,
        "default_pcm": player_manager.default_pcm,
        "configured_default_pcm": settings.default_pcm or "",
        "runtime_default_pcm": state_store.state.default_pcm,
        "state_path": str(state_store.path),
    }


@app.post("/api/settings", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def api_update_settings(body: SettingsRequest):
    messages = []

    if "exclusive_sink" in body.model_fields_set:
        if body.exclusive_sink is None:
            raise HTTPException(status_code=400, detail="exclusive_sink cannot be null")
        bluez_manager.exclusive_sink = body.exclusive_sink
        try:
            await state_store.set_exclusive_sink(body.exclusive_sink)
        except Exception as exc:
            logger.warning("Could not persist exclusive_sink to runtime state: %s", exc)
        messages.append(f"Exclusive sink {'enabled' if body.exclusive_sink else 'disabled'}")

    if "default_pcm" in body.model_fields_set:
        pcm = _validate_pcm(body.default_pcm or "")
        try:
            await state_store.set_default_pcm(pcm)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not update runtime state: {exc}")
        await player_manager.reassign_default_pcm(pcm)
        messages.append(f"Default output {'set to ' + pcm if pcm else 'cleared'}")

    if not messages:
        raise HTTPException(status_code=400, detail="No settings supplied")

    return _ok(". ".join(messages), {
        "exclusive_sink": bluez_manager.exclusive_sink,
        "default_pcm": player_manager.default_pcm,
    })


# ---------------------------------------------------------------------------
# Multi-output routing
# ---------------------------------------------------------------------------

class SetDevicePcmRequest(BaseModel):
    pcm: str = PydanticField(description="ALSA PCM device string, e.g. plughw:C20,0. Empty string to remove override.")


@app.get("/api/outputs", dependencies=[Depends(require_auth)])
async def api_list_outputs():
    """List available ALSA output cards and current per-device PCM assignments."""
    cards = await get_alsa_cards()
    return {
        "default_pcm": player_manager.default_pcm,
        "configured_default_pcm": settings.default_pcm or "",
        "runtime_default_pcm": state_store.state.default_pcm,
        "cards": cards,
        "assignments": dict(player_manager.device_pcm_map),
    }


@app.post("/api/devices/{address}/output", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def api_set_device_output(address: str, body: SetDevicePcmRequest):
    """Assign (or remove) an ALSA PCM override for a specific device.

    Changes are persisted to the runtime state file and applied immediately.
    """
    address = address.upper()
    pcm = _validate_pcm(body.pcm)
    assignments = dict(player_manager.device_pcm_map)

    if pcm:
        assignments[address] = pcm
    else:
        assignments.pop(address, None)

    try:
        await state_store.set_device_pcm_map(assignments)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not update runtime state: {exc}")

    # Update PCM and restart player immediately if active
    await player_manager.reassign_pcm(address, pcm)
    note = "Output changed — player restarted." if pcm else "Output cleared."

    action = f"set to {pcm}" if pcm else "cleared"
    return _ok(f"Output for {address} {action}. {note}", {"pcm": pcm})


@app.get("/api/players", dependencies=[Depends(require_auth)])
async def api_list_players():
    """Return current bluealsa-aplay process state."""
    return {"players": player_manager.snapshot()}


@app.get("/api/stream/metrics", dependencies=[Depends(require_auth)])
async def api_stream_metrics(address: str | None = None):
    from .stream_metrics import get_stream_metrics

    return await get_stream_metrics(address)


@app.get("/api/stream/codecs", dependencies=[Depends(require_auth)])
async def api_system_codecs():
    """Return A2DP sink codecs: supported by binary, configured, and active."""
    from .stream_metrics import get_supported_codecs, get_configured_codecs, get_system_codecs

    return {
        "supported": get_supported_codecs(),
        "configured": get_configured_codecs(),
        "active": await get_system_codecs(),
    }


class CodecsSettingsRequest(BaseModel):
    codecs: list[str]


@app.post("/api/settings/codecs", response_model=ActionResponse, dependencies=[Depends(require_auth)])
async def api_set_codecs(body: CodecsSettingsRequest):
    """Update the BlueALSA codec list, reload systemd, and restart bluealsa."""
    from .stream_metrics import set_system_codecs

    try:
        codecs = await set_system_codecs(body.codecs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _ok(f"Codecs updated: {', '.join(codecs)} — bluealsa restarted")


@app.get("/api/devices/{address}/codecs", dependencies=[Depends(require_auth)])
async def api_get_device_codecs(address: str):
    """Return available A2DP codecs for a device (requires an active PCM)."""
    from .stream_metrics import get_device_codecs

    codecs = await get_device_codecs(address)
    return {"codecs": codecs}


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

@app.get("/api/diagnostics", dependencies=[Depends(require_auth)])
async def diagnostics_full():
    data = await get_full_diagnostics()
    data["players"] = player_manager.snapshot()
    data["state"] = {"path": str(state_store.path)}
    return data


@app.get("/api/diagnostics/alsa", dependencies=[Depends(require_auth)])
async def diagnostics_alsa():
    return {"alsa_devices": await get_alsa_devices()}


@app.get("/api/diagnostics/services", dependencies=[Depends(require_auth)])
async def diagnostics_services():
    import asyncio
    services = ["bluetooth", "bluealsa"]
    results = await asyncio.gather(*[is_service_active(s) for s in services], return_exceptions=True)
    return {
        s: bool(r) if not isinstance(r, Exception) else False
        for s, r in zip(services, results)
    }


@app.get("/api/diagnostics/logs/{service}", dependencies=[Depends(require_auth)])
async def diagnostics_logs(service: str):
    allowed = {"bluetooth", "bluealsa", "bluezard"}
    if service not in allowed:
        raise HTTPException(status_code=400, detail=f"Unknown service. Allowed: {sorted(allowed)}")
    return {"service": service, "logs": await get_service_logs(service)}


@app.get("/api/diagnostics/status/{service}", dependencies=[Depends(require_auth)])
async def diagnostics_service_status(service: str):
    allowed = {"bluetooth", "bluealsa", "bluezard"}
    if service not in allowed:
        raise HTTPException(status_code=400, detail=f"Unknown service. Allowed: {sorted(allowed)}")
    return {"service": service, "status": await get_service_status(service)}


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    if not auth_allowed(ws.client.host if ws.client else "", ws.headers, ws.cookies):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    await ws_manager.connect(ws)
    # Send current state immediately on connect
    try:
        bt_active, bluealsa_active = await _service_health()
        await ws_manager.send_to(ws, {
            "type": "status",
            "data": {
                "adapters": [a.model_dump() for a in bluez_manager.get_adapters()],
                "devices": [d.model_dump() for d in bluez_manager.get_devices()],
                "bluetooth_active": bt_active,
                "bluealsa_active": bluealsa_active,
            },
            "timestamp": time.time(),
        })
        # Keep connection alive — we only write, never read (events come from D-Bus)
        while True:
            await ws.receive_text()  # absorbs ping/pong from browser, detects disconnect
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("WebSocket closed with error: %s", exc)
    finally:
        await ws_manager.disconnect(ws)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def run() -> None:
    uvicorn.run(
        "bluezard.main:app",
        host=settings.host,
        port=settings.port,
        log_level="debug" if settings.debug else "warning",
        reload=settings.debug,
    )


if __name__ == "__main__":
    run()
