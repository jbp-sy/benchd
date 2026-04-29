# benchd

Dedicated repository for bench instrument capability service packaging and deployment.

Current release: `0.3.0` (2026-04-28).

`benchd` is instrument-only:
- Detect instruments and expose capability status.
- Execute instrument-level actions.
- Stream telemetry events over gRPC and MQTT.

It does not own scenario execution or study/analysis pipelines.

## Commands

- `benchd`: HTTP + telemetry daemon
- `benchd-mcp`: MCP adapter over the HTTP API
- `benchd-client`: HTTP client for capability/endpoint introspection and scoped disconnect

## HTTP API (v2)

- `GET /health`
- `GET /v1/instruments`
- `POST /v1/instruments/refresh`
- `GET /v1/capabilities`
- `GET /v1/endpoints`
- `POST /v1/disconnect`
- `POST /v1/actions/{action}`

Compatibility note: legacy instrument routes are retained (`/v1/instruments`, `/v1/instruments/refresh`) and remain supported.

## Behavior Notes

- Action endpoints keep lazy-connect behavior: benchd only connects to ESP32/PPK2 when an action requires it.
- If cached detection says a required ESP32/PPK2 capability is unavailable, benchd forces a fresh detect pass before connect attempt.
- Metadata endpoints (`/v1/capabilities`, `/v1/endpoints`) are read-only and do not trigger auto-connect.
- Disconnect is manual only in this release (no idle auto-disconnect policy).
- ESP32 detection now prefers protocol-confirmed devices (via upstream `list_devices(probe=True)`) before falling back to descriptor-only candidates.

## ESP32 Upstream Updates

`benchd` now tracks `esp32-mcp-io-extender` at commit `5f5e02fbc739b89b86bccbde315b4f2f1e277ee6` and picks up:
- Protocol-aware serial discovery improvements used by benchd detection paths.
- Improved reconnect/probe behavior in the bridge transport layer.
- New host UART PTY lifecycle tooling in upstream CLI (`esp32mcpio uart pty start|status|stop`) for UART bridging workflows outside the benchd API.

## Examples

Inspect capabilities:

```bash
curl -s http://127.0.0.1:8787/v1/capabilities | jq .
benchd-client capabilities
```

List endpoint/action catalog:

```bash
curl -s http://127.0.0.1:8787/v1/endpoints | jq .
benchd-client endpoints
```

Disconnect only ESP32 and PPK2 handles:

```bash
curl -s -X POST http://127.0.0.1:8787/v1/disconnect \
  -H 'content-type: application/json' \
  -d '{"targets":["esp32","ppk2"],"force":false}' | jq .

benchd-client disconnect --target esp32 --target ppk2
```

Force disconnect PPK2 and stop blocking captures first:

```bash
benchd-client disconnect --target ppk2 --force
```

## Notes

- Default bind is local-only (`127.0.0.1`).
- Daemon lifecycle is built in (`--daemon`, `--status`, `--stop`).
- Deployment assets are provided under `deploy/benchd/` for `systemd` and Docker.
- See `CHANGELOG.md` for versioned release history.

## PPK2 Dependency

`benchd-service` consumes PPK2 support from external `pyppk2 @ git+https://github.com/SafelyYou-Inc/pyppk2.git@v0.2.0`.
PPK2 protocol implementation is no longer owned in this repository.
