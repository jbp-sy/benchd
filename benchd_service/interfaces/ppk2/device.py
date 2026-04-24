"""Serial wrapper for the Nordic Power Profiler Kit II (PPK2).

The PPK2 exposes programmable power control and sampled digital logic inputs
over a USB CDC serial interface. Nordic's current public documentation and
support material describe the logic header as input-only, so this module does
not pretend the device can drive GPIO outputs.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import Enum, IntEnum
from typing import Any

import serial
from serial.tools import list_ports


DEFAULT_MODIFIERS = {
    "r": [1031.64, 101.65, 10.15, 0.94, 0.043],
    "gs": [1.0, 1.0, 1.0, 1.0, 1.0],
    "gi": [1.0, 1.0, 1.0, 1.0, 1.0],
    "o": [0.0, 0.0, 0.0, 0.0, 0.0],
    "s": [0.0, 0.0, 0.0, 0.0, 0.0],
    "i": [0.0, 0.0, 0.0, 0.0, 0.0],
    "ug": [1.0, 1.0, 1.0, 1.0, 1.0],
}
MEAS_ADC_MASK = (1 << 14) - 1
MEAS_RANGE_MASK = 0x7
MEAS_COUNTER_MASK = 0x3F
MEAS_LOGIC_MASK = 0xFF
ADC_MULTIPLIER = 1.8 / 163840
SAMPLE_PERIOD_US = 10
LOWEST_SOURCE_VOLTAGE_MV = 800
HIGHEST_SOURCE_VOLTAGE_MV = 5000
LOGIC_CHANNEL_COUNT = 8


class PPK2Error(RuntimeError):
    """Base error for PPK2 interaction failures."""


class UnsupportedFeatureError(PPK2Error):
    """Raised for features the PPK2 hardware does not expose."""


class PowerMode(str, Enum):
    """Supported PPK2 operating modes."""

    AMPERE = "ampere"
    SOURCE = "source"

    @classmethod
    def from_device_value(cls, value: int | None) -> "PowerMode | None":
        if value == 1:
            return cls.AMPERE
        if value == 2:
            return cls.SOURCE
        return None

    def to_device_value(self) -> int:
        return 2 if self is PowerMode.SOURCE else 1


class PPK2Command(IntEnum):
    """Documented serial command opcodes used by Nordic's Power Profiler app."""

    NO_OP = 0x00
    TRIGGER_SET = 0x01
    AVG_NUM_SET = 0x02
    TRIGGER_WINDOW_SET = 0x03
    TRIGGER_INTERVAL_SET = 0x04
    TRIGGER_SINGLE_SET = 0x05
    AVERAGE_START = 0x06
    AVERAGE_STOP = 0x07
    RANGE_SET = 0x08
    LCD_SET = 0x09
    TRIGGER_STOP = 0x0A
    DEVICE_RUNNING_SET = 0x0C
    REGULATOR_SET = 0x0D
    SWITCH_POINT_DOWN = 0x0E
    SWITCH_POINT_UP = 0x0F
    TRIGGER_EXT_TOGGLE = 0x11
    SET_POWER_MODE = 0x11
    RES_USER_SET = 0x12
    SPIKE_FILTERING_ON = 0x15
    SPIKE_FILTERING_OFF = 0x16
    GET_METADATA = 0x19
    RESET = 0x20
    SET_USER_GAINS = 0x25


@dataclass(slots=True, frozen=True)
class PPK2Port:
    """A discovered PPK2 serial endpoint."""

    path: str
    serial_number: str | None
    description: str | None
    product: str | None
    location: str | None
    interface: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PPK2Metadata:
    """Parsed metadata reported by the device."""

    raw: dict[str, Any]
    vdd_mv: int
    mode: PowerMode | None
    calibrated: str | None
    hardware_revision: str | None
    current_measurement_id: str | None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["mode"] = self.mode.value if self.mode else None
        return payload


@dataclass(slots=True, frozen=True)
class MeasurementSample:
    """A decoded current sample and its captured logic state."""

    index: int
    timestamp_us: int
    current_ua: float
    logic_bits: int
    counter: int
    missing_before: int = 0

    def logic_levels(self) -> tuple[bool, ...]:
        return tuple(bool((self.logic_bits >> bit) & 1) for bit in range(LOGIC_CHANNEL_COUNT))


@dataclass(slots=True, frozen=True)
class MeasurementSummary:
    """Aggregate statistics for a sample capture."""

    sample_count: int
    duration_s: float
    mean_current_ua: float | None
    peak_current_ua: float | None
    min_current_ua: float | None
    lost_samples: int
    last_logic_bits: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True, frozen=True)
class LogicMap:
    """Named view of the PPK2's eight sampled digital input channels."""

    channels: dict[str, int]

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, int | str]) -> "LogicMap":
        normalized = {
            name: normalize_logic_channel(channel) for name, channel in mapping.items()
        }
        return cls(channels=normalized)

    def decode_bits(self, logic_bits: int) -> dict[str, bool]:
        return {
            name: bool((logic_bits >> channel) & 1)
            for name, channel in self.channels.items()
        }


def normalize_logic_channel(channel: int | str) -> int:
    """Normalize a `D0`-style or integer channel reference into 0..7."""

    if isinstance(channel, str):
        value = channel.strip().upper()
        if value.startswith("D"):
            value = value[1:]
        channel_index = int(value)
    else:
        channel_index = int(channel)
    if channel_index < 0 or channel_index >= LOGIC_CHANNEL_COUNT:
        raise ValueError(f"Expected a logic channel in the range 0..7, got: {channel!r}")
    return channel_index


def parse_logic_assignments(assignments: Sequence[str]) -> LogicMap:
    """Parse CLI-style `name=D0` or `name=3` channel assignments."""

    mapping: dict[str, int | str] = {}
    for assignment in assignments:
        name, separator, channel = assignment.partition("=")
        if not separator or not name.strip() or not channel.strip():
            raise ValueError(f"Expected logic mapping in NAME=CHANNEL form, got: {assignment!r}")
        mapping[name.strip()] = channel.strip()
    return LogicMap.from_mapping(mapping)


class PowerProfilerKit2:
    """High-level PPK2 wrapper for bench automation and current sampling."""

    def __init__(
        self,
        port: str | None = None,
        *,
        serial_port: serial.Serial | None = None,
        timeout_s: float = 0.25,
        reset_on_close: bool = False,
    ) -> None:
        if serial_port is None and port is None:
            port = self.auto_detect_port()
        self._serial = serial_port or serial.Serial(
            port=port,
            baudrate=115200,
            timeout=timeout_s,
            write_timeout=timeout_s,
        )
        self.timeout_s = timeout_s
        self.reset_on_close = reset_on_close
        self.metadata: PPK2Metadata | None = None
        self.current_vdd_mv: int | None = None
        self.mode: PowerMode | None = None
        self._modifiers = {name: values[:] for name, values in DEFAULT_MODIFIERS.items()}
        self._rolling_avg: float | None = None
        self._rolling_avg_range4: float | None = None
        self._previous_range: int | None = None
        self._range4_consecutive_samples = 0
        self._after_spike_samples = 0
        self._measurement_remainder = bytearray()
        self._next_sample_index = 0
        self._expected_counter: int | None = None
        self.lost_samples = 0

    def __enter__(self) -> "PowerProfilerKit2":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def list_devices() -> list[PPK2Port]:
        """Enumerate serial ports that look like PPK2 endpoints."""

        devices: list[PPK2Port] = []
        for port in list_ports.comports():
            description = getattr(port, "description", None)
            product = getattr(port, "product", None)
            if not _looks_like_ppk2(description=description, product=product):
                continue
            devices.append(
                PPK2Port(
                    path=port.device,
                    serial_number=getattr(port, "serial_number", None),
                    description=description,
                    product=product,
                    location=getattr(port, "location", None),
                    interface=getattr(port, "interface", None),
                )
            )
        devices.sort(key=_port_sort_key)
        return devices

    @classmethod
    def auto_detect_port(cls) -> str:
        """Pick a likely PPK2 control endpoint from attached devices."""

        devices = cls.list_devices()
        if not devices:
            raise PPK2Error("No PPK2 serial ports were detected.")
        return devices[0].path

    def close(self) -> None:
        """Close the serial port, optionally resetting the device first."""

        try:
            if self.reset_on_close:
                self.reset()
        finally:
            if self._serial.is_open:
                self._serial.close()

    def get_metadata(self, *, refresh: bool = False) -> PPK2Metadata:
        """Fetch and cache the device metadata and calibration values."""

        if self.metadata is not None and not refresh:
            return self.metadata
        self._write_command(PPK2Command.GET_METADATA)
        raw_text = self._read_until_marker("END", timeout_s=max(self.timeout_s * 4, 1.0))
        metadata = self._parse_metadata_text(raw_text)
        self._apply_metadata(metadata)
        self.metadata = metadata
        return metadata

    def reset(self) -> None:
        """Reset the device state."""

        self._write_command(PPK2Command.RESET)

    def set_power_mode(self, mode: PowerMode | str) -> None:
        """Switch between source and ampere meter modes."""

        resolved = PowerMode(mode)
        self._write_command(PPK2Command.SET_POWER_MODE, resolved.to_device_value())
        self.mode = resolved

    def use_source_meter(self) -> None:
        """Switch the device into source-meter mode."""

        self.set_power_mode(PowerMode.SOURCE)

    def use_ampere_meter(self) -> None:
        """Switch the device into ampere-meter mode."""

        self.set_power_mode(PowerMode.AMPERE)

    def set_source_voltage(self, voltage_mv: int) -> int:
        """Set the source-meter output voltage in millivolts."""

        clamped_mv = max(LOWEST_SOURCE_VOLTAGE_MV, min(HIGHEST_SOURCE_VOLTAGE_MV, int(voltage_mv)))
        self._write_command(
            PPK2Command.REGULATOR_SET,
            (clamped_mv >> 8) & 0xFF,
            clamped_mv & 0xFF,
        )
        self.current_vdd_mv = clamped_mv
        return clamped_mv

    def set_dut_power(self, enabled: bool) -> None:
        """Enable or disable power delivery to the DUT."""

        self._write_command(PPK2Command.DEVICE_RUNNING_SET, 1 if enabled else 0)

    def power_cycle(self, *, off_time_s: float = 0.25, settle_time_s: float = 0.25) -> None:
        """Hard-reset a DUT that is powered through the PPK2."""

        self.set_dut_power(False)
        time.sleep(max(off_time_s, 0.0))
        self.set_dut_power(True)
        time.sleep(max(settle_time_s, 0.0))

    def set_logic_output(self, *_: object, **__: object) -> None:
        """Explicitly reject unsupported GPIO output control."""

        raise UnsupportedFeatureError(
            "The PPK2 logic port is supported as sampled digital inputs, not driven GPIO outputs."
        )

    def start_measuring(self) -> None:
        """Start continuous current sampling."""

        if self.current_vdd_mv is None:
            self.get_metadata()
        self._reset_measurement_state()
        self._write_command(PPK2Command.AVERAGE_START)

    def stop_measuring(self) -> None:
        """Stop continuous current sampling."""

        self._write_command(PPK2Command.AVERAGE_STOP)

    def read_raw_data(self, *, block: bool = False, block_size: int = 256) -> bytes:
        """Read raw sampling bytes from the CDC interface."""

        waiting = getattr(self._serial, "in_waiting", 0)
        if waiting:
            return self._serial.read(waiting)
        if not block:
            return b""
        return self._serial.read(block_size)

    def read_samples(self, *, block: bool = False, block_size: int = 256) -> list[MeasurementSample]:
        """Read and decode any currently buffered measurements."""

        raw = self.read_raw_data(block=block, block_size=block_size)
        if not raw:
            return []
        return self.parse_samples(raw)

    def parse_samples(self, payload: bytes) -> list[MeasurementSample]:
        """Decode measurement payload bytes into current and logic samples."""

        data = bytes(self._measurement_remainder) + payload
        sample_size = 4
        usable = len(data) - (len(data) % sample_size)
        self._measurement_remainder = bytearray(data[usable:])

        samples: list[MeasurementSample] = []
        for offset in range(0, usable, sample_size):
            word = int.from_bytes(data[offset : offset + sample_size], byteorder="little")
            samples.append(self._decode_sample_word(word))
        return samples

    def capture(
        self,
        *,
        duration_s: float | None = None,
        max_samples: int | None = None,
        block_size: int = 256,
    ) -> list[MeasurementSample]:
        """Collect samples until a time or sample-count limit is reached."""

        if duration_s is None and max_samples is None:
            raise ValueError("Pass `duration_s` and/or `max_samples` when capturing.")
        samples: list[MeasurementSample] = []
        deadline = None if duration_s is None else time.monotonic() + max(duration_s, 0.0)
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                break
            if max_samples is not None and len(samples) >= max_samples:
                break
            chunk = self.read_samples(block=True, block_size=block_size)
            if not chunk:
                if deadline is None:
                    continue
                if time.monotonic() >= deadline:
                    break
                continue
            if max_samples is not None:
                remaining = max_samples - len(samples)
                samples.extend(chunk[:remaining])
            else:
                samples.extend(chunk)
        return samples

    def wait_for_logic_state(
        self,
        expected: Mapping[str, bool],
        *,
        logic_map: LogicMap,
        timeout_s: float = 5.0,
    ) -> MeasurementSample:
        """Block until the mapped digital inputs match the requested state."""

        deadline = time.monotonic() + max(timeout_s, 0.0)
        while time.monotonic() <= deadline:
            for sample in self.read_samples(block=True):
                state = logic_map.decode_bits(sample.logic_bits)
                if all(state.get(name) is value for name, value in expected.items()):
                    return sample
        raise TimeoutError(f"Timed out waiting for logic state: {json.dumps(expected, sort_keys=True)}")

    @staticmethod
    def summarize(samples: Sequence[MeasurementSample]) -> MeasurementSummary:
        """Summarize a decoded sample collection."""

        if not samples:
            return MeasurementSummary(
                sample_count=0,
                duration_s=0.0,
                mean_current_ua=None,
                peak_current_ua=None,
                min_current_ua=None,
                lost_samples=0,
                last_logic_bits=None,
            )
        values = [sample.current_ua for sample in samples]
        lost_samples = sum(sample.missing_before for sample in samples)
        duration_s = (samples[-1].timestamp_us - samples[0].timestamp_us + SAMPLE_PERIOD_US) / 1_000_000
        return MeasurementSummary(
            sample_count=len(samples),
            duration_s=duration_s,
            mean_current_ua=sum(values) / len(values),
            peak_current_ua=max(values),
            min_current_ua=min(values),
            lost_samples=lost_samples,
            last_logic_bits=samples[-1].logic_bits,
        )

    def decode_logic_bits(self, logic_bits: int, *, logic_map: LogicMap | None = None) -> Any:
        """Decode the raw logic bitfield either positionally or by name."""

        if logic_map is None:
            return tuple(bool((logic_bits >> bit) & 1) for bit in range(LOGIC_CHANNEL_COUNT))
        return logic_map.decode_bits(logic_bits)

    def _write_command(self, *payload: int | PPK2Command) -> None:
        data = bytes(int(value) & 0xFF for value in payload)
        written = self._serial.write(data)
        if written != len(data):
            raise PPK2Error(f"Short write to PPK2 serial port: wrote {written} of {len(data)} bytes.")

    def _read_until_marker(self, marker: str, *, timeout_s: float) -> str:
        deadline = time.monotonic() + timeout_s
        chunks = bytearray()
        encoded_marker = marker.encode("utf-8")
        while time.monotonic() <= deadline:
            waiting = getattr(self._serial, "in_waiting", 0)
            chunk = self._serial.read(waiting or 256)
            if chunk:
                chunks.extend(chunk)
                if encoded_marker in chunks:
                    return chunks.decode("utf-8", errors="replace")
                continue
        raise TimeoutError(f"Timed out waiting for PPK2 metadata marker {marker!r}.")

    def _parse_metadata_text(self, metadata_text: str) -> PPK2Metadata:
        raw: dict[str, Any] = {}
        for line in metadata_text.splitlines():
            line = line.strip()
            if not line or line == "END":
                continue
            key, separator, value = line.partition(":")
            if not separator:
                continue
            raw[key.strip().lower()] = _coerce_metadata_value(value.strip())

        vdd_mv = int(raw.get("vdd", HIGHEST_SOURCE_VOLTAGE_MV))
        mode = PowerMode.from_device_value(_coerce_optional_int(raw.get("mode")))
        return PPK2Metadata(
            raw=raw,
            vdd_mv=vdd_mv,
            mode=mode,
            calibrated=_coerce_optional_str(raw.get("calibrated")),
            hardware_revision=_coerce_optional_str(raw.get("hw")),
            current_measurement_id=_coerce_optional_str(raw.get("ia")),
        )

    def _apply_metadata(self, metadata: PPK2Metadata) -> None:
        for prefix, defaults in DEFAULT_MODIFIERS.items():
            values = defaults[:]
            for index in range(len(values)):
                maybe_value = metadata.raw.get(f"{prefix}{index}")
                if isinstance(maybe_value, (int, float)):
                    values[index] = float(maybe_value)
            self._modifiers[prefix] = values
        self.current_vdd_mv = metadata.vdd_mv
        self.mode = metadata.mode

    def _reset_measurement_state(self) -> None:
        self._rolling_avg = None
        self._rolling_avg_range4 = None
        self._previous_range = None
        self._range4_consecutive_samples = 0
        self._after_spike_samples = 0
        self._measurement_remainder.clear()
        self._next_sample_index = 0
        self._expected_counter = None
        self.lost_samples = 0

    def _decode_sample_word(self, word: int) -> MeasurementSample:
        adc_value = (word & MEAS_ADC_MASK) * 4
        measurement_range = min((word >> 14) & MEAS_RANGE_MASK, len(self._modifiers["r"]) - 1)
        counter = (word >> 18) & MEAS_COUNTER_MASK
        logic_bits = (word >> 24) & MEAS_LOGIC_MASK
        current_ua = self._adc_to_current_ua(measurement_range, adc_value)

        missing_before = 0
        if self._expected_counter is not None:
            missing_before = (counter - self._expected_counter) & MEAS_COUNTER_MASK
            self.lost_samples += missing_before
        self._expected_counter = (counter + 1) & MEAS_COUNTER_MASK

        sample = MeasurementSample(
            index=self._next_sample_index,
            timestamp_us=self._next_sample_index * SAMPLE_PERIOD_US,
            current_ua=current_ua,
            logic_bits=logic_bits,
            counter=counter,
            missing_before=missing_before,
        )
        self._next_sample_index += 1
        return sample

    def _adc_to_current_ua(self, measurement_range: int, adc_value: int) -> float:
        current_vdd_mv = self.current_vdd_mv or HIGHEST_SOURCE_VOLTAGE_MV
        r = self._modifiers["r"][measurement_range]
        gs = self._modifiers["gs"][measurement_range]
        gi = self._modifiers["gi"][measurement_range]
        o = self._modifiers["o"][measurement_range]
        s = self._modifiers["s"][measurement_range]
        i = self._modifiers["i"][measurement_range]
        ug = self._modifiers["ug"][measurement_range]

        base = (adc_value - o) * (ADC_MULTIPLIER / r)
        adc = ug * (base * (gs * base + gi) + (s * (current_vdd_mv / 1000) + i))

        previous_rolling_avg = self._rolling_avg
        previous_rolling_avg_range4 = self._rolling_avg_range4

        self._rolling_avg = adc if self._rolling_avg is None else 0.18 * adc + 0.82 * self._rolling_avg
        self._rolling_avg_range4 = (
            adc if self._rolling_avg_range4 is None else 0.06 * adc + 0.94 * self._rolling_avg_range4
        )

        if self._previous_range is None:
            self._previous_range = measurement_range

        if self._previous_range != measurement_range or self._after_spike_samples > 0:
            if self._previous_range != measurement_range:
                self._range4_consecutive_samples = 0
                self._after_spike_samples = 3
            else:
                self._range4_consecutive_samples += 1

            if measurement_range == 4:
                if self._range4_consecutive_samples < 2:
                    self._rolling_avg = previous_rolling_avg
                    self._rolling_avg_range4 = previous_rolling_avg_range4
                adc = self._rolling_avg_range4 if self._rolling_avg_range4 is not None else adc
            else:
                adc = self._rolling_avg if self._rolling_avg is not None else adc
            self._after_spike_samples -= 1

        self._previous_range = measurement_range
        return adc * 1_000_000


def _coerce_metadata_value(value: str) -> str | int | float | None:
    lowered = value.lower()
    if lowered in {"nan", "-nan", "null", "none"}:
        return None
    if re.fullmatch(r"[-+]?\d+", value):
        return int(value)
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\d*\.\d+)(?:[eE][-+]?\d+)?", value):
        return float(value)
    return value


def _coerce_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _coerce_optional_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return int(value)


def _looks_like_ppk2(*, description: str | None, product: str | None) -> bool:
    normalized_description = (description or "").upper()
    normalized_product = (product or "").upper()
    return (
        "PPK2" in normalized_description
        or "PPK2" in normalized_product
        or normalized_description.startswith("NRF CONNECT USB CDC ACM")
    )


def _port_sort_key(port: PPK2Port) -> tuple[int, str]:
    location = (port.location or "").strip()
    preferred = 0 if location.endswith("1") else 1
    return (preferred, port.path)
