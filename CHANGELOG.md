# Changelog

## 0.2.1 - 2026-08-08

### Fixed
- Fix volume so the UI slider changes loudness while phone Absolute Volume / AVRCP stays in sync (`SoftVolume` off + ALSA softvol via `bluealsa-aplay --volume=mixer`).
- Accept iOS SSP `RequestConfirmation` during an active pairing window.

### Changed
- Drive BlueALSA volume over D-Bus Absolute Volume instead of `amixer`.
- Poll device volume more frequently so the UI tracks phone volume changes sooner.
- Update volume troubleshooting for Absolute Volume and the `Bluezard` softvol control.

## 0.2.0 - 2026-05-30

### Added
- Add BlueALSA AAC, aptX, and aptX-HD build support with `scripts/bluealsa-install.sh`.
- Add stream codec visibility and UI-managed codec preferences.
- Add connected-only player lifecycle by default, with `BLUEZARD_PLAYER_MODE=always_ready` as the opt-in pre-start mode.

### Changed
- Advertise the Bluetooth adapter as a HiFi Audio Device during installation.
- Bump the service worker cache so existing PWA clients refresh the updated UI.

### Fixed
- Apply codec settings through a BlueALSA wrapper instead of a fixed systemd command.
- Validate codec settings against a strict allowlist and the installed BlueALSA binary.
- Fall back to SBC-only codec support when BlueALSA codec detection is unavailable.
- Install the BlueALSA codec build helper with the runtime scripts.
- Ignore placeholder AVRCP track metadata such as `Unknown` and `Not Provided`.

## 0.1.1 - 2026-05-28

### Changed
- Run `bluealsa-aplay` players only while trusted A2DP devices are connected by default.
- Add `BLUEZARD_PLAYER_MODE=always_ready` to restore the previous pre-started player behavior.
- Hide stopped historical players from `/api/players`; output overrides remain visible through `/api/outputs`.
- Refine the device list header layout in the web UI.
- Bump the service worker cache to refresh static assets for existing PWA clients.

### Fixed
- Keep ignored D-Bus objects outside the configured adapter from emitting incomplete events.
- Align package metadata license with the repository license (`Apache-2.0`).

### Tests
- Add coverage for connected-only player lifecycle, `always_ready` mode, ignored adapter events, and player snapshots after deactivation.

## 0.1.0 - 2026-05-27

### Added
- Initial public release of Bluezard.
- FastAPI backend for BlueZ D-Bus device management, BlueALSA playback routing, diagnostics, token auth, and WebSocket events.
- Vanilla JavaScript PWA UI with dashboard, device management, settings, stream metrics, playback controls, volume, and diagnostics.
- Install, update, uninstall, QR-code, and development deploy scripts for Debian/Raspberry Pi OS targets.
