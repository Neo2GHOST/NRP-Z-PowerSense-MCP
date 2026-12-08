"""MCP tools for a Rohde & Schwarz NRP-Z92 (and similar NRP-Z) USB power sensor."""

import atexit
import csv
import functools
import os
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .driver import Driver, NrpzError
from .sensor import Sensor, SensorError, rnd, running_viewers, stats, to_dbm

RESOURCE = os.environ.get("NRPZ_RESOURCE", "auto")

mcp = MCPServer(
    name="nrpz92",
    instructions=(
        "Controls a Rohde & Schwarz NRP-Z92 USB average power sensor (3-path diode, 9 kHz to 6 GHz, "
        "2 nW to 2 W = -57 to +33 dBm as the sensor reports it) through the R&S NRP-Toolkit driver rsnrpz_64.dll "
        f"(resource: {RESOURCE}). Start with get_status. The sensor only receives; it never emits anything. "
        "Typical flow: configure(frequency_hz=<signal frequency>) -> (zero with RF off) -> measure_power. "
        "The correction frequency MUST match the signal, otherwise the frequency-response correction is wrong. "
        "Zeroing (zero) needs the RF source switched off or disconnected; ask the user before calling it. "
        "Only continuous-average modes exist on this sensor: measure_power (single results), measure_buffered (fast "
        "series filled inside the sensor), log_power (timed series, optional CSV). Burst, timeslot, trace and "
        "statistics modes are not supported by the NRP-Z92. Units: W, dBm, dB, Hz, s. "
        "Pass the returned warnings on to the user. A mean below the lower limit is noise, not a measurement. "
        "SAFETY: never apply more than the maximum input power printed on the sensor (2 W / +33 dBm rated range); "
        "use an attenuator for stronger signals and set offset_db accordingly. R&S Power Viewer may run at the same "
        "time but shares the sensor; disconnect hands the sensor back."
    ),
)

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False)
CONFIG = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True)
ACTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

_sensor: Sensor | None = None


def sensor() -> Sensor:
    global _sensor
    if _sensor is None:
        try:
            _sensor = Sensor(Driver(), RESOURCE)
        except OSError as e:
            raise ToolError(
                f"Cannot load the R&S NRP-Z driver rsnrpz_64.dll ({e}). Install the R&S NRP-Toolkit with the SDK "
                "option, or set NRPZ_DLL to the full path of the DLL."
            ) from e
    return _sensor


def tool(annotations: ToolAnnotations):
    """Register a tool; every exception reaches the AI client with its real message."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            except ToolError:
                raise
            except (NrpzError, SensorError, ValueError) as e:
                raise ToolError(str(e)) from e
            except Exception as e:  # noqa: BLE001
                raise ToolError(f"{type(e).__name__}: {e}") from e

        return mcp.tool(annotations=annotations)(wrapper)

    return deco


def confirm(ok: bool, what: str) -> None:
    if not ok:
        raise ToolError(f"{what} Ask the user, then call again with user_confirmed=true.")


def reading(p: float) -> dict:
    return {"power_w": rnd(p), "power_dbm": rnd(to_dbm(p), 3)}


def downsample(rows: list, n: int) -> list:
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    return [rows[int(i * step)] for i in range(n)]


def save_csv(path: str, header: list[str], rows: list) -> str:
    p = Path(path).expanduser().resolve()
    if p.suffix.lower() != ".csv":
        raise SensorError("save_path must end in .csv")
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return str(p)


# ---------------------------------------------------------------------------------------------- status
@tool(READ)
def list_sensors() -> dict:
    """NRP-Z sensors the NRP-Toolkit driver sees on USB (resource string, type, serial). Does not open them."""
    s = sensor()
    return {"configured_resource": RESOURCE, "sensors": s.drv.sensors(), "open_session": s.resource}


@tool(READ)
def get_status() -> dict:
    """Sensor identity and limits (type, serial, frequency and power range, calibration date), current settings
    (correction frequency, averaging, aperture, offset, duty cycle) and zeroing state of this session."""
    s = sensor()
    st = s.settings()
    i = s.info
    lo, hi = s.min_power_w, s.max_power_w
    return {
        "resource": s.resource,
        "sensor": {
            "type": i.get("Type"),
            "serial": i.get("Serial"),
            "stock_number": i.get("Stock Number"),
            "firmware": i.get("SW Build"),
            "technology": i.get("Technology"),
            "impedance_ohm": i.get("Impedance"),
            "frequency_range_hz": [s.freq_range_hz[0], s.freq_range_hz[1]],
            "power_range_w": [lo, hi],
            "power_range_dbm": [rnd(to_dbm(lo), 1) if lo else None, rnd(to_dbm(hi), 1) if hi else None],
            "calibration_date": i.get("Cal. Abs."),
            "test_limit": i.get("TestLimit"),
        },
        "settings": st,
        "zeroed_this_session": s.zeroed_at is not None,
        "zeroed_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(s.zeroed_at)) if s.zeroed_at else None,
        "other_apps_running": running_viewers(),
        "warnings": s.warnings(),
    }


# ---------------------------------------------------------------------------------------------- configuration
@tool(CONFIG)
def configure(
    frequency_hz: float | None = None,
    averaging: str | int | None = None,
    auto_resolution: int | None = None,
    auto_max_time_s: float | None = None,
    offset_db: float | None = None,
    aperture_s: float | None = None,
    smoothing: bool | None = None,
    duty_cycle_percent: float | None = None,
) -> dict:
    """Change sensor settings; omitted values stay. Returns all settings afterwards.

    frequency_hz: signal frequency for the frequency-response correction (9 kHz to 6 GHz). Always set it.
    averaging: 'auto' (count chosen by the sensor) or a fixed count 1..1048576. More averaging = less noise, slower.
    auto_resolution: auto-averaging target 1..4 (1 = fast/coarse, 4 = slow/0.001 dB); implies averaging='auto'.
    auto_max_time_s: upper limit for one auto-averaged result.
    offset_db: added to every result, e.g. +20 for a 20 dB attenuator in front of the sensor; 0 disables it.
    aperture_s: integration time of one sample (default 0.02 s); keep it a multiple of any modulation period.
    smoothing: ContAv smoothing filter (reduces modulation ripple).
    duty_cycle_percent: duty-cycle correction for pulsed signals (gives pulse power); 0 or 100 disables it.
    """
    return sensor().configure(
        frequency_hz=frequency_hz,
        averaging=averaging,
        auto_resolution=auto_resolution,
        auto_max_time_s=auto_max_time_s,
        offset_db=offset_db,
        aperture_s=aperture_s,
        smoothing=smoothing,
        duty_cycle_percent=duty_cycle_percent,
    )


@tool(ACTIVE)
def reset_sensor(user_confirmed: bool = False) -> dict:
    """Preset the sensor (*RST): all settings to factory defaults (also those set in R&S Power Viewer), zeroing
    state of this session is forgotten. Requires user_confirmed=true."""
    confirm(user_confirmed, "This resets all sensor settings to defaults.")
    return {"reset": True, "settings": sensor().reset()}


@tool(ACTIVE)
def zero(user_confirmed: bool = False, timeout_s: float = 30.0) -> dict:
    """Zero the sensor (removes the zero offset; important below about -40 dBm). The RF signal MUST be switched off
    or the sensor disconnected from the source during zeroing (several seconds); zeroing with a signal applied
    gives wrong results. Requires user_confirmed=true after the user has confirmed RF is off."""
    confirm(user_confirmed, "Zeroing needs the RF source switched off or disconnected from the sensor.")
    out = sensor().zero(timeout_s)
    out["note"] = "RF may be switched on again."
    return out


# ---------------------------------------------------------------------------------------------- measuring
@tool(READ)
def measure_power(count: int = 1, timeout_s: float = 15.0) -> dict:
    """Measure average power (ContAv) with the current settings. count > 1 takes several successive results and
    returns statistics plus each value. timeout_s applies per result (auto averaging at low levels can take
    several seconds)."""
    s = sensor()
    t0 = time.monotonic()
    vals = s.measure(count, timeout_s)
    st = s.settings()
    out = {
        **(reading(vals[0]) if count == 1 else {"statistics": stats(vals), "values_w": [rnd(v) for v in vals]}),
        "frequency_hz": st["frequency_hz"],
        "offset_db": st["offset"]["db"] if st["offset"]["enabled"] else 0.0,
        "duty_cycle_percent": st["duty_cycle"]["percent"] if st["duty_cycle"]["enabled"] else None,
        "averaging": "auto" if st["averaging"]["auto"] else st["averaging"]["count"],
        "elapsed_s": round(time.monotonic() - t0, 3),
        "warnings": s.warnings(vals),
    }
    return out


@tool(READ)
def measure_buffered(
    count: int = 100,
    aperture_s: float | None = None,
    averages: int = 1,
    timeout_s: float = 30.0,
    save_path: str | None = None,
) -> dict:
    """Fast series measured inside the sensor: `count` (1..8192) results, each of averages x aperture_s (default:
    current aperture, typically 0.02 s). Sample spacing is about averages x aperture. Use it for fluctuations
    faster than log_power can follow. Averaging and aperture are restored afterwards. save_path (.csv) stores all
    values; the reply holds statistics and up to 200 values."""
    s = sensor()
    t0 = time.monotonic()
    vals = s.measure_buffered(count, aperture_s, averages, timeout_s)
    if not vals:
        raise SensorError("The sensor returned no buffered results.")
    elapsed = time.monotonic() - t0
    out = {
        "statistics": stats(vals),
        "approx_sample_period_s": rnd(elapsed / len(vals), 4),
        "values_w": [rnd(v) for v in downsample(vals, 200)],
        "values_downsampled": len(vals) > 200,
        "elapsed_s": round(elapsed, 3),
    }
    if save_path:
        out["saved"] = save_csv(save_path, ["index", "power_w", "power_dbm"], [(i, v, to_dbm(v)) for i, v in enumerate(vals)])
    out["warnings"] = s.warnings(vals)
    return out


@tool(READ)
def log_power(duration_s: float = 10.0, interval_s: float = 1.0, timeout_s: float = 15.0, save_path: str | None = None) -> dict:
    """Record power over time: one ContAv result every interval_s (0 = as fast as the averaging allows) for
    duration_s (max 900 s). Returns statistics and up to 200 (t, W, dBm) points; save_path (.csv) stores all."""
    if not 0 < duration_s <= 900:
        raise SensorError("duration_s must be > 0 and <= 900")
    if interval_s < 0:
        raise SensorError("interval_s must be >= 0")
    s = sensor()
    rows = s.log(duration_s, interval_s, timeout_s)
    if not rows:
        raise SensorError("No reading finished within duration_s; increase it or reduce averaging.")
    vals = [p for _, p in rows]
    out = {
        "statistics": stats(vals),
        "points": [[round(t, 3), rnd(p), rnd(to_dbm(p), 3)] for t, p in downsample(rows, 200)],
        "points_format": ["t_s", "power_w", "power_dbm"],
        "points_downsampled": len(rows) > 200,
    }
    if save_path:
        out["saved"] = save_csv(save_path, ["t_s", "power_w", "power_dbm"], [(t, p, to_dbm(p)) for t, p in rows])
    out["warnings"] = s.warnings(vals)
    return out


@tool(CONFIG)
def disconnect() -> dict:
    """Close the driver session so that other software (R&S Power Viewer) has the sensor to itself. The next tool
    call opens it again."""
    return {"was_open": sensor().disconnect() if _sensor else False}


@atexit.register
def _close() -> None:
    if _sensor is not None:
        _sensor.disconnect()


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
