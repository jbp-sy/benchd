"""Saleae Logic2 automation runtime helpers."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
import os
import re
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True, frozen=True)
class SaleaeConnection:
    manager: Any
    auto_started: bool
    launch_command: str | None


def make_timed_capture_mode(automation: Any, *, duration_seconds: float) -> Any:
    """Create a timed capture mode across logic2-automation API variants."""
    duration = float(duration_seconds)
    try:
        return automation.TimedCaptureMode(duration_seconds=duration)
    except TypeError:
        pass
    try:
        return automation.TimedCaptureMode(capture_seconds=duration)
    except TypeError:
        pass
    # Final fallback for positional-only constructors.
    return automation.TimedCaptureMode(duration)


def parse_allowed_analog_sample_rates(error_message: str) -> list[int]:
    """Extract allowed analog sample rates from Logic2 error text."""
    text = str(error_message or "")
    values = [int(raw) for raw in re.findall(r'"analog"\s*:\s*(\d+)', text)]
    if not values:
        values = [int(raw) for raw in re.findall(r"'analog'\s*:\s*(\d+)", text)]
    if not values:
        return []
    return sorted(set(values))


def negotiate_analog_sample_rate(*, requested_hz: int, error: Exception) -> int | None:
    """Choose closest allowed analog sample rate from a Logic2 invalid-rate error."""
    allowed = parse_allowed_analog_sample_rates(str(error))
    if not allowed:
        return None
    requested = int(requested_hz)
    # Prefer nearest value; on tie prefer lower bandwidth.
    return min(
        allowed,
        key=lambda rate: (abs(rate - requested), 0 if rate <= requested else 1, rate),
    )


def _import_saleae_automation() -> Any:
    try:
        from saleae import automation  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "Saleae Logic2 automation package is not installed. "
            "Install `logic2-automation` and uninstall legacy `saleae` if present."
        ) from exc
    return automation


def _logic2_launch_commands(*, port: int) -> list[list[str]]:
    commands: list[list[str]] = []
    automation_args = ["--automation", "--automationPort", str(int(port))]
    if sys.platform == "darwin":
        commands.extend(
            [
                ["open", "-a", "Saleae Logic", "--args", *automation_args],
                ["open", "-a", "Logic 2", "--args", *automation_args],
                ["open", "-a", "Logic", "--args", *automation_args],
            ]
        )
        app_binary = "/Applications/Saleae Logic.app/Contents/MacOS/Logic"
        if os.path.exists(app_binary):
            commands.append([app_binary, *automation_args])

    for binary in ("Logic", "logic2", "logic"):
        path = shutil.which(binary)
        if path:
            commands.append([path, *automation_args])

    deduped: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for command in commands:
        key = tuple(command)
        if key in seen:
            continue
        deduped.append(command)
        seen.add(key)
    return deduped


def _launch_logic2_application(*, port: int) -> str:
    last_exc: Exception | None = None
    for command in _logic2_launch_commands(port=port):
        try:
            proc = subprocess.Popen(  # noqa: S603
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            # `open -a ...` returns quickly; ensure failures are not treated as success.
            # For direct binaries, process may keep running and this remains None.
            time.sleep(0.2)
            rc = proc.poll()
            if rc is not None and rc != 0:
                raise RuntimeError(f"launch command exited with code {rc}")
            return " ".join(command)
        except Exception as exc:  # pragma: no cover
            last_exc = exc
            continue
    if last_exc is not None:
        raise RuntimeError(f"failed to launch Logic2 application: {last_exc}") from last_exc
    raise RuntimeError(
        "Logic2 application not found. Install Saleae Logic 2 desktop app."
    )


def connect_saleae_manager(
    *,
    host: str = "127.0.0.1",
    port: int = 10430,
    auto_start_application: bool = True,
    startup_timeout_s: float = 20.0,
    poll_interval_s: float = 0.5,
) -> SaleaeConnection:
    automation = _import_saleae_automation()
    launch_command: str | None = None
    auto_started = False
    deadline = time.monotonic() + max(float(startup_timeout_s), 0.0)
    last_exc: Exception | None = None

    while True:
        try:
            manager = automation.Manager.connect(address=str(host), port=int(port))
            return SaleaeConnection(
                manager=manager,
                auto_started=auto_started,
                launch_command=launch_command,
            )
        except Exception as exc:
            last_exc = exc
            if not auto_start_application:
                break
            if not auto_started:
                launch_command = _launch_logic2_application(port=int(port))
                auto_started = True
            if time.monotonic() >= deadline:
                break
            time.sleep(max(float(poll_interval_s), 0.1))

    host_port = f"{host}:{int(port)}"
    launch_suffix = f" Last launch command: {launch_command}." if launch_command else ""
    if auto_start_application:
        raise RuntimeError(
            "Saleae Logic2 automation endpoint is unreachable on "
            f"{host_port} after auto-start attempt. "
            "Open Logic2 and enable Automation Server in settings."
            f"{launch_suffix}"
        ) from last_exc
    raise RuntimeError(
        f"Saleae Logic2 automation endpoint is unreachable on {host_port}. "
        "Open Logic2 and enable Automation Server in settings."
        f"{launch_suffix}"
    ) from last_exc
