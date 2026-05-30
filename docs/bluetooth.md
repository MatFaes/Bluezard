# Bluetooth Setup & Pairing Guide

See also: [Setup](setup.md) · [Documentation index](README.md) · [Troubleshooting](troubleshooting.md)

## Architecture Overview

```
Phone / Tablet
      │  Bluetooth A2DP (audio source)
      ▼
BlueZ (bluetooth.service)
      │  D-Bus
      ├──► Bluezard (management UI)
      │
      ▼
bluealsa (bluealsa.service)
      │  BlueZ-ALSA bridge
      ▼
bluealsa-aplay (per-device process managed by Bluezard)
      │  ALSA PCM stream
      ▼
USB DAC (plughw:N,0)
      │
      ▼
Speakers / Amplifier
```

Bluezard manages pairing and connections.  
BlueALSA handles the actual audio routing — Bluezard does not touch audio.

## Pairing a New Device

<p align="center">
  <img src="screenshots/devices.png" alt="Devices view with Pair new device" width="720">
</p>

1. Open the Bluezard web UI
2. On **Dashboard**, click **+ Add device** — or use **Pair new device** on **Devices**
3. The Bluetooth adapter stays visible for 3 minutes
4. On your phone/tablet: open Bluetooth settings and select the Pi's name
5. Confirm the pairing if prompted
6. Bluezard opens **Devices** so you can connect the new device

Bluezard **automatically trusts** the device after pairing so it can reconnect
without any further action.

## Auto-reconnect

Once paired and trusted, the device reconnects automatically when it enters
range and initiates a connection. No interaction needed.

To manually trust an already-paired device (e.g. paired before this version):
```bash
bluetoothctl trust AA:BB:CC:DD:EE:FF
```

## Now Playing (AVRCP)

When a device is connected and streaming, the **Dashboard → Now Playing** card
displays the current track title, artist, album, playback status, volume, and
album artwork when available. This uses the AVRCP (Audio/Video Remote Control
Profile) metadata exposed by BlueZ via `org.bluez.MediaPlayer1`.

<p align="center">
  <img src="screenshots/dashboard.png" alt="Now Playing with stream metrics" width="720">
</p>

Updates are real-time — track changes appear immediately via WebSocket.

Most music apps send AVRCP metadata (Spotify, Apple Music, YouTube Music, etc.).
Some apps expose only partial metadata or no album artwork.

### Stream metrics

While audio is streaming, Bluezard reads BlueALSA PCM properties over D-Bus and
shows:

| Metric | Source | Notes |
|---|---|---|
| Sample rate | BlueALSA `Sampling` | Negotiated A2DP rate (e.g. 44.1 kHz) |
| Jitter buffer | BlueALSA `Delay` | PCM buffer delay in milliseconds |
| Throughput | Estimated from SBC config | Shown for SBC; other codecs may display `—` |

These appear under Now Playing. The **Audio Pipeline** card on the right shows
active players, connected sources, and the default ALSA output.

Query the same data via REST:

```bash
curl http://localhost:8088/api/stream/metrics
curl 'http://localhost:8088/api/stream/metrics?address=AA:BB:CC:DD:EE:FF'
```

## BlueZ Agent

Bluezard registers a `NoInputNoOutput` BlueZ agent at startup. Trusted devices
are authorized automatically. New devices are accepted only while the guided
pairing window is active from **Dashboard → + Add device**.

## A2DP Profile — Why It Matters

| Profile | Purpose | Quality |
|---|---|---|
| A2DP | Music streaming | High (SBC, AAC, aptX, LDAC) |
| HSP | Headset — voice calls | Low (8 kHz mono) |
| HFP | Hands-free — voice | Low (8 kHz or 16 kHz mono) |

Bluezard starts `bluealsa-aplay --profile-a2dp` per trusted A2DP device to ensure **only
A2DP streams are routed to the DAC**, preventing low-quality headset audio
from accidentally reaching the speakers.

## Multiple Devices

BlueALSA supports receiving audio from multiple connected A2DP devices
simultaneously. Bluezard can keep one `bluealsa-aplay` process per trusted device,
or disconnect other devices when exclusive sink mode is enabled.

## Codec Negotiation

BlueZ and the remote device negotiate the best available codec:

- **SBC** — baseline, always available
- **AAC** — Apple devices prefer this; requires `bluez-alsa` compiled with AAC support
- **aptX / aptX HD** — Android devices; requires proprietary codec support
- **LDAC** — Sony high-quality; not enabled by Bluezard's helper script

Debian Bookworm's `bluez-alsa-utils` includes SBC. Bluezard's helper script can
compile bluez-alsa with AAC, aptX, and aptX-HD support. LDAC sink support requires
additional LDAC decoder support that is not available from Debian's standard
repositories.

## Bluetooth Adapter

Check adapter status:
```bash
bluetoothctl show
```

Key fields:
- `Powered: yes` — adapter is on
- `Discoverable: yes` — visible to scanning devices (active during "Add device")
- `Pairable: yes` — accepting new pairings (active during "Add device")

Reset adapter if unresponsive:
```bash
sudo rfkill unblock bluetooth
sudo systemctl restart bluetooth
```

## D-Bus Access for the Service User

Bluezard's `bluezard` user must be in the `bluetooth` and `audio` groups to access
BlueZ and BlueALSA over D-Bus. The install script handles this automatically.

```bash
groups bluezard   # should include: bluetooth audio
```

## Known Interference Issues

- **USB 3.0**: emits RF noise at 2.4 GHz. Use a USB extension cable to move the
  Bluetooth adapter away from USB 3.0 ports.
- **Wi-Fi coexistence**: 2.4 GHz Wi-Fi and Bluetooth share spectrum.
  Use 5 GHz Wi-Fi when possible.
- **Built-in Raspberry Pi Bluetooth**: adequate for most use cases on supported
  boards. For better range, or to avoid board/USB interference, use a USB
  Bluetooth adapter on a short extension cable.
