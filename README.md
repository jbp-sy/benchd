# benchd

Dedicated repository for bench instrument capability service packaging and deployment.

`benchd` is instrument-only:
- Detect instruments and expose capability status.
- Execute instrument-level actions.
- Stream telemetry events over gRPC and MQTT.

It does not own scenario execution or study/analysis pipelines.

## Commands

- `benchd`: HTTP + telemetry daemon
- `benchd-mcp`: MCP adapter over the HTTP API

## HTTP API (v2)

- `GET /health`
- `GET /v1/instruments`
- `POST /v1/instruments/refresh`
- `POST /v1/actions/{action}`

## Notes

- Default bind is local-only (`127.0.0.1`).
- Daemon lifecycle is built in (`--daemon`, `--status`, `--stop`).
- Deployment assets are provided under `deploy/benchd/` for `systemd` and Docker.
- Current runtime reuses `hardware-tools` instrument interface modules for ESP32/PPK2/Saleae integration.
