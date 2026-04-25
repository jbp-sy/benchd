from __future__ import annotations

import json

import pytest

from benchd_service import cli
from benchd_service.cli import build_benchd_client_parser, build_benchd_mcp_parser, build_benchd_parser


def test_benchd_parser_defaults() -> None:
    parser = build_benchd_parser()
    args = parser.parse_args([])
    assert args.host == "127.0.0.1"
    assert args.port == 8787
    assert args.grpc_port == 8788
    assert args.mqtt_port == 1883
    assert args.disable_grpc is False
    assert args.disable_mqtt is False
    assert args.daemon is False
    assert args.stop_daemon is False
    assert args.status_daemon is False


def test_benchd_parser_overrides() -> None:
    parser = build_benchd_parser()
    args = parser.parse_args(
        [
            "--host",
            "0.0.0.0",
            "--port",
            "9999",
            "--esp32-port",
            "/dev/ttyUSB0",
            "--disable-grpc",
            "--disable-mqtt",
        ]
    )
    assert args.host == "0.0.0.0"
    assert args.port == 9999
    assert args.esp32_port == "/dev/ttyUSB0"
    assert args.disable_grpc is True
    assert args.disable_mqtt is True


def test_benchd_help_shows_grouped_functions(capsys: pytest.CaptureFixture[str]) -> None:
    parser = build_benchd_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "Function: Control Plane (HTTP)" in out
    assert "Function: Instrument Resolution (Autodetect + Overrides)" in out
    assert "Function: Service Lifecycle (Daemon)" in out
    assert "Subfunction: Telemetry (gRPC Stream)" in out
    assert "Subfunction: Telemetry (MQTT Publisher)" in out


def test_benchd_mcp_defaults() -> None:
    parser = build_benchd_mcp_parser()
    args = parser.parse_args([])
    assert args.benchd_url == "http://127.0.0.1:8787"


def test_benchd_client_parser_defaults() -> None:
    parser = build_benchd_client_parser()
    args = parser.parse_args(["capabilities"])
    assert args.benchd_url == "http://127.0.0.1:8787"
    assert args.command == "capabilities"
    assert args.refresh is False


class _FakeHttpClient:
    def __init__(self, *args, **kwargs):
        return

    def capabilities(self, *, refresh: bool = False):
        return {"kind": "capabilities", "refresh": bool(refresh)}

    def endpoints(self):
        return {"kind": "endpoints"}

    def disconnect(self, *, targets=None, force=False):
        return {"kind": "disconnect", "targets": targets, "force": bool(force)}


def test_benchd_client_disconnect_command(monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "BenchdHttpClient", _FakeHttpClient)
    exit_code = cli.main_benchd_client(["disconnect", "--target", "esp32", "--force"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["kind"] == "disconnect"
    assert payload["targets"] == ["esp32"]
    assert payload["force"] is True
