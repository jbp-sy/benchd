from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .capabilities import BenchCapabilityRuntime
from .client import BenchdHttpClient
from .events import EventBus
from .grpc_telemetry import GrpcTelemetryServer
from .http_api import BenchdHttpServer
from .mcp_server import run_mcp_server
from .mqtt_telemetry import MqttTelemetryPublisher
from .service import BenchService


def _print_event(step: str, **payload: object) -> None:
    print(json.dumps({"step": step, **payload}, sort_keys=True))


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True))


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _default_daemon_pid_file() -> Path:
    return Path.home() / ".benchd" / "benchd.pid"


def _default_daemon_log_file() -> Path:
    return Path.home() / ".benchd" / "benchd.log"


def _read_pid_file(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8").strip()
        return int(raw)
    except Exception:
        return None


def _write_pid_file(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{int(pid)}\n", encoding="utf-8")


def _remove_pid_file(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass


def _build_foreground_command(args: argparse.Namespace) -> list[str]:
    command = [
        str(sys.argv[0]),
        "--host",
        str(args.host),
        "--port",
        str(int(args.port)),
        "--grpc-host",
        str(args.grpc_host),
        "--grpc-port",
        str(int(args.grpc_port)),
        "--saleae-host",
        str(args.saleae_host),
        "--saleae-port",
        str(int(args.saleae_port)),
        "--mqtt-host",
        str(args.mqtt_host),
        "--mqtt-port",
        str(int(args.mqtt_port)),
        "--mqtt-topic-prefix",
        str(args.mqtt_topic_prefix),
        "--output-dir",
        str(args.output_dir),
    ]
    if args.profile:
        command.extend(["--profile", str(args.profile)])
    if args.esp32_port:
        command.extend(["--esp32-port", str(args.esp32_port)])
    if args.ppk2_port:
        command.extend(["--ppk2-port", str(args.ppk2_port)])
    if bool(args.disable_grpc):
        command.append("--disable-grpc")
    if bool(args.disable_mqtt):
        command.append("--disable-mqtt")
    return command


def _start_detached_command(*, command: list[str], pid_file: Path, log_file: Path) -> tuple[bool, int]:
    existing_pid = _read_pid_file(pid_file)
    if existing_pid and _is_pid_running(existing_pid):
        return True, existing_pid
    if existing_pid and not _is_pid_running(existing_pid):
        _remove_pid_file(pid_file)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as handle:
        child = subprocess.Popen(  # noqa: S603
            command,
            stdout=handle,
            stderr=handle,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    _write_pid_file(pid_file, int(child.pid))
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _is_pid_running(int(child.pid)):
        time.sleep(0.1)
        if time.monotonic() >= deadline - 1.0:
            break
    if not _is_pid_running(int(child.pid)):
        _remove_pid_file(pid_file)
        return False, int(child.pid)
    return True, int(child.pid)


def _start_daemon(args: argparse.Namespace) -> int:
    pid_file = Path(args.daemon_pid_file).expanduser().resolve()
    log_file = Path(args.daemon_log_file).expanduser().resolve()
    command = _build_foreground_command(args)
    ok, pid = _start_detached_command(command=command, pid_file=pid_file, log_file=log_file)
    if not ok:
        _print_event(
            "daemon",
            ok=False,
            state="failed_to_start",
            pid=pid,
            pid_file=str(pid_file),
            log_file=str(log_file),
        )
        return 2
    _print_event(
        "daemon",
        ok=True,
        state="started" if _read_pid_file(pid_file) == pid else "already_running",
        pid=pid,
        pid_file=str(pid_file),
        log_file=str(log_file),
    )
    return 0


def _stop_daemon(args: argparse.Namespace) -> int:
    pid_file = Path(args.daemon_pid_file).expanduser().resolve()
    pid = _read_pid_file(pid_file)
    if not pid:
        _print_event("daemon", ok=True, state="not_running", pid_file=str(pid_file))
        return 0
    if not _is_pid_running(pid):
        _remove_pid_file(pid_file)
        _print_event("daemon", ok=True, state="stale_pid_removed", pid=pid, pid_file=str(pid_file))
        return 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        _print_event("daemon", ok=False, state="stop_failed", pid=pid, pid_file=str(pid_file), error=str(exc))
        return 2
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        if not _is_pid_running(pid):
            _remove_pid_file(pid_file)
            _print_event("daemon", ok=True, state="stopped", pid=pid, pid_file=str(pid_file))
            return 0
        time.sleep(0.1)
    _print_event("daemon", ok=False, state="stop_timeout", pid=pid, pid_file=str(pid_file))
    return 2


def _status_daemon(args: argparse.Namespace) -> int:
    pid_file = Path(args.daemon_pid_file).expanduser().resolve()
    pid = _read_pid_file(pid_file)
    running = bool(pid and _is_pid_running(pid))
    _print_event("daemon", ok=True, state="running" if running else "not_running", pid=pid, pid_file=str(pid_file))
    return 0


def _run_benchd(args: argparse.Namespace) -> int:
    lifecycle_flags = [bool(args.daemon), bool(args.stop_daemon), bool(args.status_daemon)]
    if sum(1 for flag in lifecycle_flags if flag) > 1:
        _print_event("error", code="invalid_lifecycle_flags", message="Use only one of --daemon, --stop, or --status")
        return 2
    if bool(args.stop_daemon):
        return _stop_daemon(args)
    if bool(args.status_daemon):
        return _status_daemon(args)
    if bool(args.daemon):
        return _start_daemon(args)

    event_bus = EventBus(max_events=2000)
    runtime = BenchCapabilityRuntime(
        profile_path=Path(args.profile).resolve() if args.profile else None,
        esp32_port=args.esp32_port,
        ppk2_port=args.ppk2_port,
        saleae_host=args.saleae_host,
        saleae_port=int(args.saleae_port),
        event_bus=event_bus,
        default_output_dir=Path(args.output_dir).resolve(),
    )
    service = BenchService(runtime=runtime)
    http_server = BenchdHttpServer((args.host, int(args.port)), service)

    grpc_server = None
    if not bool(args.disable_grpc):
        grpc_server = GrpcTelemetryServer(
            event_bus=event_bus,
            host=args.grpc_host,
            port=int(args.grpc_port),
        )
        grpc_server.start()

    mqtt_publisher = None
    if not bool(args.disable_mqtt):
        mqtt_publisher = MqttTelemetryPublisher(
            event_bus=event_bus,
            host=args.mqtt_host,
            port=int(args.mqtt_port),
            topic_prefix=args.mqtt_topic_prefix,
        )

    instruments = service.get_instruments(refresh=True)

    _print_event(
        "startup",
        ok=True,
        http_url=f"http://{args.host}:{int(args.port)}",
        grpc_bind=grpc_server.bind_address if grpc_server is not None else None,
        mqtt_enabled=mqtt_publisher is not None,
        instruments=instruments,
    )
    event_bus.publish(
        "benchd.started",
        {
            "http_url": f"http://{args.host}:{int(args.port)}",
            "grpc_bind": grpc_server.bind_address if grpc_server is not None else None,
            "mqtt_enabled": mqtt_publisher is not None,
        },
    )

    try:
        http_server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        _print_event("shutdown", reason="keyboard_interrupt")
    finally:
        try:
            http_server.shutdown()
        except Exception:
            pass
        try:
            http_server.server_close()
        except Exception:
            pass
        if mqtt_publisher is not None:
            try:
                mqtt_publisher.stop()
            except Exception:
                pass
        if grpc_server is not None:
            try:
                grpc_server.stop(grace_s=1.0)
            except Exception:
                pass
        service.close()

    return 0


def _run_benchd_mcp(args: argparse.Namespace) -> int:
    run_mcp_server(benchd_url=args.benchd_url)
    return 0


def _run_benchd_client(args: argparse.Namespace) -> int:
    client = BenchdHttpClient(base_url=args.benchd_url)
    try:
        if args.command == "capabilities":
            _print_json(client.capabilities(refresh=bool(args.refresh)))
            return 0
        if args.command == "endpoints":
            _print_json(client.endpoints())
            return 0
        if args.command == "disconnect":
            _print_json(client.disconnect(targets=args.target or None, force=bool(args.force)))
            return 0
    except RuntimeError as exc:
        _print_event("error", code="request_failed", message=str(exc))
        return 2

    _print_event("error", code="invalid_command", message=f"unsupported benchd-client command: {args.command}")
    return 2


def build_benchd_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchd",
        description=(
            "Run bench capability service with instrument-level actions over HTTP.\n"
            "Arguments are grouped by function/subfunction."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    control_plane = parser.add_argument_group("Function: Control Plane (HTTP)")
    control_plane.add_argument("--host", default="127.0.0.1", help="HTTP bind host")
    control_plane.add_argument("--port", type=int, default=8787, help="HTTP bind port")

    capabilities = parser.add_argument_group("Function: Instrument Resolution (Autodetect + Overrides)")
    capabilities.add_argument("--profile", default=None, help="Optional bench profile JSON path")
    capabilities.add_argument("--esp32-port", default=None, help="Explicit ESP32 serial port override")
    capabilities.add_argument("--ppk2-port", default=None, help="Explicit PPK2 serial port override")
    capabilities.add_argument("--saleae-host", default="127.0.0.1", help="Saleae RPC host")
    capabilities.add_argument("--saleae-port", type=int, default=10430, help="Saleae RPC port")

    runtime = parser.add_argument_group("Function: Capture Artifacts")
    runtime.add_argument(
        "--output-dir",
        default="./bench_artifacts",
        help="Default output directory for capture exports",
    )

    daemon_group = parser.add_argument_group("Function: Service Lifecycle (Daemon)")
    daemon_group.add_argument("--daemon", action="store_true", default=False, help="Start benchd in background")
    daemon_group.add_argument("--stop", dest="stop_daemon", action="store_true", default=False, help="Stop background benchd")
    daemon_group.add_argument("--status", dest="status_daemon", action="store_true", default=False, help="Show background benchd status")
    daemon_group.add_argument(
        "--daemon-pid-file",
        default=str(_default_daemon_pid_file()),
        help="PID file path used by daemon lifecycle operations",
    )
    daemon_group.add_argument(
        "--daemon-log-file",
        default=str(_default_daemon_log_file()),
        help="Log file path used when launching daemon mode",
    )

    grpc_telemetry = parser.add_argument_group("Subfunction: Telemetry (gRPC Stream)")
    grpc_telemetry.add_argument("--grpc-host", default="127.0.0.1", help="gRPC telemetry bind host")
    grpc_telemetry.add_argument("--grpc-port", type=int, default=8788, help="gRPC telemetry bind port")
    grpc_telemetry.add_argument("--disable-grpc", action="store_true", default=False, help="Disable gRPC telemetry stream")

    mqtt_telemetry = parser.add_argument_group("Subfunction: Telemetry (MQTT Publisher)")
    mqtt_telemetry.add_argument("--mqtt-host", default="127.0.0.1", help="MQTT broker host")
    mqtt_telemetry.add_argument("--mqtt-port", type=int, default=1883, help="MQTT broker port")
    mqtt_telemetry.add_argument("--mqtt-topic-prefix", default="benchd/events", help="MQTT topic prefix for telemetry")
    mqtt_telemetry.add_argument("--disable-mqtt", action="store_true", default=False, help="Disable MQTT telemetry publisher")
    return parser


def build_benchd_mcp_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchd-mcp",
        description="Run MCP adapter that proxies tools to a running benchd HTTP service.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--benchd-url", default="http://127.0.0.1:8787", help="Base URL for benchd HTTP API")
    return parser


def build_benchd_client_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchd-client",
        description="Call the benchd HTTP control-plane for capability and endpoint introspection.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--benchd-url", default="http://127.0.0.1:8787", help="Base URL for benchd HTTP API")

    subparsers = parser.add_subparsers(dest="command", required=True)

    capabilities_parser = subparsers.add_parser("capabilities", help="Fetch capability metadata")
    capabilities_parser.add_argument("--refresh", action="store_true", default=False, help="Force capability refresh before response")

    subparsers.add_parser("endpoints", help="Fetch endpoint catalog")

    disconnect_parser = subparsers.add_parser("disconnect", help="Disconnect instruments/capture sessions")
    disconnect_parser.add_argument(
        "--target",
        action="append",
        choices=["esp32", "ppk2", "captures"],
        default=[],
        help="Disconnect target (repeatable)",
    )
    disconnect_parser.add_argument("--force", action="store_true", default=False, help="Force stop blocking captures")

    return parser


def main_benchd(argv: list[str] | None = None) -> int:
    parser = build_benchd_parser()
    args = parser.parse_args(argv)
    return _run_benchd(args)


def main_benchd_mcp(argv: list[str] | None = None) -> int:
    parser = build_benchd_mcp_parser()
    args = parser.parse_args(argv)
    return _run_benchd_mcp(args)


def main_benchd_client(argv: list[str] | None = None) -> int:
    parser = build_benchd_client_parser()
    args = parser.parse_args(argv)
    return _run_benchd_client(args)
