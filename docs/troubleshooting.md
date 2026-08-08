# Bluezard Troubleshooting

See also: [Setup](setup.md) · [Bluetooth](bluetooth.md) · [Documentation index](README.md)

## Diagnostic Commands

Run these as the first step when investigating any issue:

```bash
# ALSA — list playback devices
aplay -l

# ALSA — list PCM interfaces
cat /proc/asound/pcm

# Bluetooth adapter status
bluetoothctl show

# BlueALSA service
systemctl status bluealsa
journalctl -u bluealsa -n 60 --no-pager

# Bluetooth service
systemctl status bluetooth
journalctl -u bluetooth -n 60 --no-pager

# Bluezard
systemctl status bluezard
journalctl -u bluezard -n 60 --no-pager

# Bluezard-managed bluealsa-aplay processes
ps -eo pid,user,cmd | grep '[b]luealsa-aplay'

# Runtime state
sudo cat /var/lib/bluezard/state.json
```

## Bluezard Won't Start

**Symptom**: `systemctl status bluezard` shows `failed`

1. Check Python venv path in `/etc/systemd/system/bluezard.service`
2. Verify the venv exists: `ls /opt/bluezard/venv/bin/bluezard`
3. Verify D-Bus access: `groups bluezard` should include `bluetooth`
4. Run manually as the service user to see raw errors:
   ```bash
   cd /opt/bluezard
   sudo -u bluezard /opt/bluezard/venv/bin/bluezard
   ```

## BlueZ Unavailable

**Symptom**: Bluezard logs `Cannot introspect org.bluez`

```bash
systemctl status bluetooth
# If inactive:
sudo systemctl start bluetooth
sudo systemctl enable bluetooth
```

If Bluetooth is blocked by rfkill:
```bash
rfkill list
sudo rfkill unblock bluetooth
```

## No Audio from BlueALSA

**Symptom**: Device shows as connected in Bluezard but no sound from DAC.

1. **Check Bluezard-managed bluealsa-aplay processes are running**:
   ```bash
   ps -eo pid,user,cmd | grep '[b]luealsa-aplay'
   ```

2. **Verify the PCM device is correct**:
   ```bash
   aplay -l
   # Note the card name (e.g. C20) of your DAC
   ```
   Set `BLUEZARD_DEFAULT_PCM=plughw:CARDNAME,0` in `/opt/bluezard/.env`
   using the stable card name, not the number (card numbers can change on reboot),
   then restart `bluezard`. Per-device overrides changed from the UI are stored
   in `/var/lib/bluezard/state.json`.

3. **Test ALSA output directly**:
   ```bash
   # Play a test tone to card 1
   speaker-test -c2 -t sine -D plughw:1,0
   ```

4. **Check device connected with A2DP** (not headset profile):
   ```bash
   bluetoothctl info AA:BB:CC:DD:EE:FF
   # Look for: Connected: yes
   ```

5. **Check BlueALSA PCM list**:
   ```bash
   bluealsa-aplay --list-devices 2>/dev/null || \
   aplay -L | grep bluealsa
   ```

6. **Volume**: BlueALSA uses software volume by default. Check mixer:
   ```bash
   amixer -D bluealsa scontrols
   ```

## Pairing Fails

**Symptom**: Pair button in Bluezard returns an error, or device shows "pairing failed" on phone.

1. Ensure adapter is **Discoverable** and **Pairable** (both enabled in Bluezard)
2. Check if another BlueZ agent is intercepting the pairing request.
3. Try from the command line to see the raw error:
   ```bash
   bluetoothctl
   > scan on
   > pair AA:BB:CC:DD:EE:FF
   ```
4. Pair while the **Dashboard → + Add device** window is active. For devices that require PIN
   `0000`, the default NoInputNoOutput agent handles this. If not, register an
   agent:
   ```bash
   bluetoothctl
   > agent on
   > default-agent
   > pair AA:BB:CC:DD:EE:FF
   ```

## Device Disconnects Randomly

1. **Signal strength**: check RSSI in Bluezard — values below -80 dBm indicate poor signal.
2. **USB 3.0 interference**: see [bluetooth.md](bluetooth.md).
3. **Power management**: disable BT adapter power saving:
   ```bash
   echo 'options btusb enable_autosuspend=n' | sudo tee /etc/modprobe.d/btusb-nosuspend.conf
   sudo modprobe -r btusb && sudo modprobe btusb
   ```
4. **BlueALSA timeout**: if no audio data is sent for a while, some devices disconnect.
   This is normal A2DP behaviour.

## DAC Not Found / Wrong Sample Rate

**Symptom**: No audio or distorted audio, `aplay -l` doesn't show the DAC.

1. **USB cable**: try a different cable or port.
2. **Power**: USB DACs need clean power — use a powered hub if running multiple USB devices.
3. **ALSA card order**: USB DACs may change card index after reboot. Use card name:
   ```
   --pcm=plughw:CARD=DacMagicXS,DEV=0
   ```
   Find the exact name with `aplay -l`.
4. **Sample rate**: do NOT force a fixed sample rate. `plughw` allows dynamic negotiation.
   Avoid `dmix` unless necessary, as it forces a fixed rate.

## Bluezard Web UI Blank / No Devices

1. **WebSocket blocked**: some corporate firewalls block WebSocket. Try from a different network.
2. **Check browser console** (F12 → Console) for errors.
3. **Check BlueZ state**: Bluezard relies on BlueZ being up. If BT is off, no devices appear.
4. **Reload the page** after starting bluetooth.service — Bluezard auto-detects adapters on D-Bus connect.
5. **Header badges**: BT and BlueALSA should show green when services are healthy; "Reconnecting…" means the WebSocket dropped.

## Stream Metrics Show Dashes (—)

**Symptom**: Now Playing shows track info but sample rate / jitter / throughput are empty.

1. **No active PCM stream** — metrics come from BlueALSA only while audio is streaming.
   ```bash
   curl http://localhost:8088/api/stream/metrics
   ```
   `available: false` means no PCM object is active yet.

2. **Device address mismatch** — query with the connected device's MAC:
   ```bash
   curl 'http://localhost:8088/api/stream/metrics?address=AA:BB:CC:DD:EE:FF'
   ```

3. **Throughput empty on AAC/LDAC/aptX** — only SBC bitrate is estimated today.

4. **BlueALSA D-Bus denied** — ensure `bluezard` is in the `audio` group:
   ```bash
   groups bluezard
   sudo usermod -aG audio bluezard
   sudo systemctl restart bluezard
   ```

## Audio Pipeline Shows "Active players: None"

The dashboard loads player state from `/api/players`. If it stays empty while
audio plays:

```bash
curl http://localhost:8088/api/players
ps -eo pid,user,cmd | grep '[b]luealsa-aplay'
```

If `bluealsa-aplay` is running but the API lists no players, restart Bluezard.
If no process exists, check that the device is trusted and A2DP-capable.

## Authentication Issues (403/401)

If `BLUEZARD_TOKEN` is set and you get 401:
- Pass token via header: `curl -H "X-Bluezard-Token: mytoken" http://pi:8088/api/status`
- Or set cookie: `bluezard_token=mytoken`
- Localhost connections bypass auth unless `BLUEZARD_REQUIRE_TOKEN=true`
- WebSocket connections use the same token policy as REST.

## Checking the D-Bus BlueZ Interface Directly

```bash
# List all BlueZ objects
busctl tree org.bluez

# Show adapter properties
busctl introspect org.bluez /org/bluez/hci0

# Show all managed objects (adapters + devices)
busctl call org.bluez / org.freedesktop.DBus.ObjectManager GetManagedObjects
```

## Resetting Bluetooth State

Nuclear option — remove all paired devices and reset:

```bash
sudo systemctl stop bluetooth
sudo rm -rf /var/lib/bluetooth/*
sudo systemctl start bluetooth
```

> **Warning**: this removes ALL paired devices permanently.

## Playback Controls Not Working

**Symptom**: Play/Pause/Next buttons return an error.

AVRCP media control requires the remote device to support `org.bluez.MediaControl1`.
Most phones do, but some apps disable remote control. Check:

```bash
busctl tree org.bluez | grep player
```

If no `player0` object appears under the device path, the app doesn't expose AVRCP control.

## Volume Slider Has No Effect

**Symptom**: Slider moves but volume doesn't change — or phone volume no
longer updates BlueALSA.

Bluezard keeps BlueALSA in **native Absolute Volume** mode (`SoftVolume=false`)
so phone AVRCP volume stays linked to the BlueALSA `Volume` property.
Audible attenuation is applied by `bluealsa-aplay --volume=mixer` through an
ALSA softvol control named `Bluezard` (needed when the USB DAC has only mute,
not a volume slider).

Check SoftVolume is off and Absolute Volume is linked:

```bash
busctl get-property org.bluealsa \
  /org/bluealsa/hci0/dev_XX_XX_XX_XX_XX_XX/a2dpsnk/source \
  org.bluealsa.PCM1 SoftVolume
# expect: b false
```

Confirm softvol is present while audio is playing:

```bash
amixer -c C20 scontrols
# should list 'Bluezard'
```

If volume still does not change, confirm `bluealsa-aplay` is running (Settings →
Active players) and that audio is routed to the expected ALSA output.

## Common Error Messages

| Error | Cause | Fix |
|---|---|---|
| `org.bluez.Error.NotReady` | BT adapter off | Enable power in Bluezard |
| `org.bluez.Error.AlreadyConnected` | Device already connected | Normal — dismiss |
| `org.bluez.Error.Failed` | Generic BT error | Check journalctl -u bluetooth |
| `org.bluez.Error.AuthenticationFailed` | PIN mismatch or agent issue | Try removing and re-pairing |
| `org.bluez.Error.InProgress` | Operation already running | Wait and retry |
| `ALSA: snd_pcm_open: No such file or directory` | Wrong PCM device | Check `aplay -l` and fix --pcm |
| `D-Bus connection failed` | bluetooth.service not running | `sudo systemctl start bluetooth` |
