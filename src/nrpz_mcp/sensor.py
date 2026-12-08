"""High-level control of one R&S NRP-Z power sensor (developed on the NRP-Z92) through the rsnrpz driver."""

import math
import statistics
import subprocess
import threading
import time
from contextlib import contextmanager

from .driver import MODE_BUF_CONTAV, MODE_CONTAV, NrpzError

CH = 1  # one sensor per session -> channel 1
MAX_AVG_COUNT = 1_048_576
MAX_BUFFER = 8192
VIEWER_PROCESSES = ("PowerViewerPlus.exe", "PowerViewer.exe", "NrpTerm2.exe")


class SensorError(Exception):
    pass


def to_dbm(watts: float) -> float | None:
    return 10 * math.log10(watts / 1e-3) if watts > 0 else None


def rnd(x: float | None, digits: int = 4) -> float | None:
    return None if x is None else float(f"{x:.{digits + 2}g}") if abs(x) < 1e-3 else round(x, digits)


def stats(values: list[float]) -> dict:
    """Statistics of power readings in W (mean in W, then converted, so that noise near zero stays honest)."""
    mean = statistics.fmean(values)
    out = {
        "n": len(values),
        "mean_w": rnd(mean),
        "mean_dbm": rnd(to_dbm(mean), 3),
        "min_w": rnd(min(values)),
        "max_w": rnd(max(values)),
        "min_dbm": rnd(to_dbm(min(values)), 3),
        "max_dbm": rnd(to_dbm(max(values)), 3),
    }
    if len(values) > 1:
        out["std_w"] = rnd(statistics.stdev(values))
    return out


def running_viewers() -> list[str]:
    """R&S applications that may also drive the sensor."""
    found = []
    try:
        raw = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=5, creationflags=0x08000000
        ).stdout
        out = raw.decode("latin-1", "replace").lower()  # console code page varies; image names are ASCII
    except Exception:  # noqa: BLE001
        return found
    for name in VIEWER_PROCESSES:
        if f'"{name.lower()}"' in out:
            found.append(name)
    return found


class Sensor:
    def __init__(self, driver, resource: str = "auto"):
        self.drv = driver
        self.resource_setting = resource
        self.resource: str | None = None
        self.vi: int | None = None
        self.info: dict[str, str] = {}
        self.zeroed_at: float | None = None
        self.frequency_set_here = False
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ session
    def _pick_resource(self) -> str:
        if self.resource_setting and self.resource_setting.lower() != "auto":
            return self.resource_setting
        found = self.drv.sensors()
        if not found:
            raise SensorError(
                "No NRP-Z sensor found by the NRP-Toolkit driver. Check the USB cable (or the NRP-Z4 adapter) and that "
                "the sensor appears as 'R&S NRP-Z Power Sensors' in Device Manager."
            )
        return found[0]["resource"]

    @contextmanager
    def session(self):
        """Open the sensor on demand and keep it open; drop the session after a fatal error."""
        with self._lock:
            self.drv.warnings.clear()
            if self.vi is None:
                self.resource = self._pick_resource()
                self.vi = self.drv.open(self.resource)
                try:
                    self.info = self.drv.info(self.vi, CH)
                except NrpzError:
                    self.info = {}
            try:
                yield self.vi
            except NrpzError as e:
                if not e.recoverable:
                    self._drop()
                raise

    def _drop(self) -> None:
        if self.vi is not None:
            try:
                self.drv.close(self.vi)
            except Exception:  # noqa: BLE001
                pass
        self.vi = None
        self.zeroed_at = None
        self.frequency_set_here = False

    def disconnect(self) -> bool:
        with self._lock:
            was_open = self.vi is not None
            self._drop()
            return was_open

    # ------------------------------------------------------------------ properties of the sensor
    def _limit(self, key: str) -> float | None:
        try:
            return float(self.info[key])
        except (KeyError, ValueError):
            return None

    @property
    def min_power_w(self):
        return self._limit("MinPower")

    @property
    def max_power_w(self):
        return self._limit("MaxPower")

    @property
    def freq_range_hz(self):
        return self._limit("MinFreq"), self._limit("MaxFreq")

    def settings(self) -> dict:
        with self.session() as vi:
            d = self.drv
            off_on, off_db = d.get_offset(vi, CH)
            dc_on, dc_pct = d.get_duty_cycle(vi, CH)
            return {
                "frequency_hz": d.get_frequency(vi, CH),
                "averaging": d.get_averaging(vi, CH),
                "aperture_s": rnd(d.get_aperture(vi, CH), 6),
                "smoothing": d.get_smoothing(vi, CH),
                "offset": {"enabled": off_on, "db": round(off_db, 3)},
                "duty_cycle": {"enabled": dc_on, "percent": round(dc_pct, 4)},
            }

    # ------------------------------------------------------------------ configuration
    def configure(
        self,
        frequency_hz: float | None = None,
        averaging: str | int | None = None,
        auto_resolution: int | None = None,
        auto_max_time_s: float | None = None,
        offset_db: float | None = None,
        aperture_s: float | None = None,
        smoothing: bool | None = None,
        duty_cycle_percent: float | None = None,
    ) -> dict:
        with self.session() as vi:
            d = self.drv
            if frequency_hz is not None:
                lo, hi = self.freq_range_hz
                if lo is not None and hi is not None and not lo <= frequency_hz <= hi:
                    raise SensorError(f"frequency_hz {frequency_hz:g} is outside the sensor range {lo:g} to {hi:g} Hz")
                d.set_frequency(vi, CH, frequency_hz)
                self.frequency_set_here = True
            if auto_resolution is not None and not 1 <= auto_resolution <= 4:
                raise SensorError("auto_resolution must be 1 (fast, 1 dB) to 4 (slow, 0.001 dB)")
            if averaging is not None:
                if isinstance(averaging, str) and averaging.strip().lower() == "auto":
                    current = d.get_averaging(vi, CH)["auto_resolution"]
                    d.set_averaging_auto(vi, CH, auto_resolution or current or 3)
                else:
                    try:
                        n = int(averaging)
                    except (TypeError, ValueError):
                        raise SensorError("averaging must be 'auto' or an integer count") from None
                    if not 1 <= n <= MAX_AVG_COUNT:
                        raise SensorError(f"averaging count must be 1 to {MAX_AVG_COUNT}")
                    d.set_averaging_manual(vi, CH, n)
            elif auto_resolution is not None:
                d.set_averaging_auto(vi, CH, auto_resolution)
            if auto_max_time_s is not None:
                if not 0 < auto_max_time_s <= 999:
                    raise SensorError("auto_max_time_s must be > 0 and <= 999 s")
                d.set_auto_max_time(vi, CH, auto_max_time_s)
            if offset_db is not None:
                if not -200 <= offset_db <= 200:
                    raise SensorError("offset_db must be -200 to 200 dB")
                d.set_offset(vi, CH, offset_db != 0, offset_db)
            if aperture_s is not None:
                if not 1e-6 <= aperture_s <= 1.0:
                    raise SensorError("aperture_s must be 1e-6 to 1 s")
                d.set_aperture(vi, CH, aperture_s)
            if smoothing is not None:
                d.set_smoothing(vi, CH, smoothing)
            if duty_cycle_percent is not None:
                if not 0 <= duty_cycle_percent <= 100:
                    raise SensorError("duty_cycle_percent must be 0 (off) to 100")
                on = 0 < duty_cycle_percent < 100
                d.set_duty_cycle(vi, CH, on, duty_cycle_percent if on else 100.0)
        return self.settings()

    def reset(self) -> dict:
        with self.session() as vi:
            self.drv.reset(vi)
            self.frequency_set_here = False
            self.zeroed_at = None
        return self.settings()

    # ------------------------------------------------------------------ measuring
    def warnings(self, values: list[float] | None = None) -> list[str]:
        w = list(self.drv.warnings)
        viewers = running_viewers()
        if viewers:
            w.append(
                f"{', '.join(viewers)} is running and shares the sensor: it may change settings or stop its own "
                "display while this server measures. Close it for reliable remote measurements."
            )
        if not self.frequency_set_here:
            w.append(
                "The correction frequency was not set through this server: make sure frequency_hz (see get_status) "
                "matches the signal, otherwise the frequency-response correction is wrong."
            )
        if self.zeroed_at is None:
            w.append("Not zeroed in this session: readings near the lower range limit may carry a zero offset.")
        if values:
            mean = statistics.fmean(values)
            lo, hi = self.min_power_w, self.max_power_w
            if mean <= 0 or (lo is not None and mean < lo):
                w.append(
                    "Mean is below the sensor's specified lower limit"
                    + (f" ({to_dbm(lo):.0f} dBm)" if lo else "")
                    + ": essentially noise / zero offset, no usable signal. Zero the sensor with RF off if a small "
                    "signal is expected."
                )
            if hi is not None and max(values) > hi:
                w.append(
                    f"Power above the sensor's maximum ({to_dbm(hi):.1f} dBm): reduce the power at once, the sensor can "
                    "be damaged."
                )
        return w

    def measure(self, count: int = 1, timeout_s: float = 15.0) -> list[float]:
        if not 1 <= count <= 1000:
            raise SensorError("count must be 1 to 1000")
        with self.session() as vi:
            self.drv.prepare(vi, CH, MODE_CONTAV, 1)
            values = []
            for _ in range(count):
                values.append(self._read(vi, timeout_s))
            return values

    def _read(self, vi: int, timeout_s: float) -> float:
        try:
            return self.drv.read(vi, CH, int(timeout_s * 1000))
        except NrpzError:
            self._safe_abort(vi)
            raise

    def _safe_abort(self, vi: int) -> None:
        try:
            self.drv.abort(vi, CH)
        except Exception:  # noqa: BLE001
            pass

    def measure_buffered(self, count: int, aperture_s: float | None, averages: int, timeout_s: float) -> list[float]:
        """Fast series: the sensor fills a buffer of `count` results, each `averages` x aperture long."""
        if not 1 <= count <= MAX_BUFFER:
            raise SensorError(f"count must be 1 to {MAX_BUFFER}")
        if not 1 <= averages <= MAX_AVG_COUNT:
            raise SensorError(f"averages must be 1 to {MAX_AVG_COUNT}")
        if aperture_s is not None and not 1e-6 <= aperture_s <= 1.0:
            raise SensorError("aperture_s must be 1e-6 to 1 s")
        with self.session() as vi:
            d = self.drv
            saved_avg = d.get_averaging(vi, CH)
            saved_ap = d.get_aperture(vi, CH)
            try:
                if aperture_s is not None:
                    d.set_aperture(vi, CH, aperture_s)
                d.set_averaging_manual(vi, CH, averages)
                d.prepare(vi, CH, MODE_BUF_CONTAV, count)
                try:
                    return d.read_buffer(vi, CH, count, int(timeout_s * 1000))
                except NrpzError:
                    self._safe_abort(vi)
                    raise
            finally:
                # back to single ContAv with the user's averaging and aperture
                try:
                    d.prepare(vi, CH, MODE_CONTAV, 1)
                    d.set_aperture(vi, CH, saved_ap)
                    if saved_avg["auto"]:
                        d.set_averaging_auto(vi, CH, saved_avg["auto_resolution"])
                    else:
                        d.set_averaging_manual(vi, CH, saved_avg["count"])
                except NrpzError:
                    pass

    def log(self, duration_s: float, interval_s: float, timeout_s: float, should_stop=None) -> list[tuple[float, float]]:
        """Readings with a timestamp (s from start) for duration_s; interval_s = 0 means as fast as possible."""
        with self.session() as vi:
            self.drv.prepare(vi, CH, MODE_CONTAV, 1)
            t0 = time.monotonic()
            out = []
            next_t = 0.0
            while True:
                now = time.monotonic() - t0
                if now >= duration_s or (should_stop and should_stop()):
                    break
                if now < next_t:
                    time.sleep(min(next_t - now, duration_s - now))
                    continue
                t = time.monotonic() - t0
                out.append((t, self._read(vi, timeout_s)))
                next_t = (next_t + interval_s) if interval_s > 0 else 0.0
                if interval_s > 0 and next_t < t:  # fell behind (slow averaging): no catch-up bursts
                    next_t = t + interval_s
            return out

    def zero(self, timeout_s: float = 30.0) -> dict:
        with self.session() as vi:
            d = self.drv
            self._safe_abort(vi)
            for _ in range(32):  # empty the error queue so that only zeroing errors remain
                if d.error_query(vi)[0] == 0:
                    break
            t0 = time.monotonic()
            d.zero_start(vi, CH)
            time.sleep(0.5)
            while not d.zero_complete(vi, CH):
                if time.monotonic() - t0 > timeout_s:
                    raise SensorError(f"Zeroing did not finish within {timeout_s:g} s.")
                time.sleep(0.25)
            code, msg = d.error_query(vi)
            elapsed = round(time.monotonic() - t0, 2)
            if code != 0:
                raise SensorError(f"Zeroing reported an error: {code} {msg} (Was RF still applied to the sensor?)")
            self.zeroed_at = time.time()
            return {"zeroed": True, "duration_s": elapsed}
