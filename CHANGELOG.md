# Changelog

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
