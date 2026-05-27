# Bluezard documentation

| Guide | Contents |
|---|---|
| [Setup](setup.md) | Install, configure, access the web UI, deploy, firewall |
| [Bluetooth](bluetooth.md) | Pairing, AVRCP, stream metrics, codecs, adapter |
| [Troubleshooting](troubleshooting.md) | Diagnostics, audio issues, auth, common errors |
| [Screenshots](screenshots/README.md) | UI screenshot assets |

## Web interface

Bluezard is a single-page app with sidebar navigation:

| View | Role |
|---|---|
| **Dashboard** | Now Playing, stream metrics, Audio Pipeline, pairing |
| **Devices** | Connect / forget devices, pairing, device details |
| **Settings** | Output routing, exclusive sink, advanced diagnostics |

### Dashboard

Now Playing with AVRCP metadata, BlueALSA stream metrics, and the Audio Pipeline summary.

![Dashboard](screenshots/dashboard.png)

### Devices

Device list, **Pair new device**, and the detail panel (output routing in advanced mode).

![Devices](screenshots/devices.png)

### Settings

Default output selection and optional advanced sections (adapter, players, live events).

![Settings](screenshots/settings.png)

### Mobile

Compact header, collapsible stream info, and the bottom player bar.

![Mobile dashboard](screenshots/mobile-dashboard.png)
