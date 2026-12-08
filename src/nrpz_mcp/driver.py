"""Thin ctypes wrapper around the R&S NRP-Z VXIplug&play driver (rsnrpz_64.dll from the NRP-Toolkit SDK).

Only the functions the MCP server needs are wrapped. Every call checks the ViStatus: negative values raise
NrpzError, positive values (warnings) are collected in Driver.warnings.
"""

import ctypes as C
import os

ViSession = C.c_uint32
ViStatus = C.c_int32
ViInt32 = C.c_int32
ViBoolean = C.c_uint16
ViReal64 = C.c_double

# constants from rsnrpz.h
MODE_CONTAV = 0
MODE_BUF_CONTAV = 1
TRIGGER_SOURCE_IMMEDIATE = 3
AUTO_COUNT_TYPE_RESOLUTION = 0

_INSTR = -1074001920  # VI_ERROR_INSTR_OFFSET (0xBFFC0900)
ERR_COMMAND_NOT_SUPPORTED = _INSTR + 0xF8
ERR_INVALID_VALUE = _INSTR + 0xF9
ERR_TIMEOUT = _INSTR + 0xFB
ERR_SETTINGS_CONFLICT = _INSTR + 0xF4
ERR_MEAS_NOT_AVAILABLE = _INSTR + 0x100
ERR_MAX_TIME_EXCEEDED = _INSTR + 0x101
# errors after which the session is still usable
RECOVERABLE = {
    ERR_COMMAND_NOT_SUPPORTED,
    ERR_INVALID_VALUE,
    ERR_TIMEOUT,
    ERR_SETTINGS_CONFLICT,
    ERR_MEAS_NOT_AVAILABLE,
    ERR_MAX_TIME_EXCEEDED,
}

_BUF = 4096


class NrpzError(Exception):
    def __init__(self, function: str, status: int, message: str):
        super().__init__(f"{function} failed ({status}): {message}")
        self.function = function
        self.status = status

    @property
    def recoverable(self) -> bool:
        return self.status in RECOVERABLE


class Driver:
    """Python-level access to rsnrpz_64.dll. Channel numbers start at 1."""

    def __init__(self, dll: str | None = None):
        self.dll = C.WinDLL(dll or os.environ.get("NRPZ_DLL", "rsnrpz_64.dll"))
        self.warnings: list[str] = []

    # ------------------------------------------------------------------ plumbing
    def message(self, vi: int, status: int) -> str:
        buf = C.create_string_buffer(512)
        self.dll.rsnrpz_error_message(ViSession(vi), ViStatus(status), buf)
        return buf.value.decode("latin-1", "replace").strip()

    def _call(self, name: str, vi: int, *args) -> None:
        fn = getattr(self.dll, name)
        fn.restype = ViStatus
        st = fn(*args)
        if st < 0:
            raise NrpzError(name.removeprefix("rsnrpz_"), st, self.message(vi, st))
        if st > 0:
            self.warnings.append(f"{name.removeprefix('rsnrpz_')}: {self.message(vi, st)}")

    def _get(self, name: str, vi: int, ch: int, ctype):
        x = ctype()
        self._call(name, vi, ViSession(vi), ViInt32(ch), C.byref(x))
        return x.value

    def _set(self, name: str, vi: int, ch: int, value) -> None:
        self._call(name, vi, ViSession(vi), ViInt32(ch), value)

    # ------------------------------------------------------------------ discovery / session
    def sensors(self) -> list[dict]:
        """Sensors seen by the NRP-Toolkit, without opening them."""
        n = ViInt32()
        self._call("rsnrpz_GetSensorCount", 0, ViSession(0), C.byref(n))
        out = []
        for i in range(1, n.value + 1):
            name, typ, serial = (C.create_string_buffer(256) for _ in range(3))
            self._call("rsnrpz_GetSensorInfo", 0, ViSession(0), ViInt32(i), name, typ, serial)
            out.append({"resource": name.value.decode(), "type": typ.value.decode(), "serial": serial.value.decode()})
        return out

    def open(self, resource: str, reset: bool = False) -> int:
        vi = ViSession()
        self._call("rsnrpz_init", 0, resource.encode(), ViBoolean(1), ViBoolean(int(reset)), C.byref(vi))
        return vi.value

    def close(self, vi: int) -> None:
        self._call("rsnrpz_close", vi, ViSession(vi))

    def reset(self, vi: int) -> None:
        self._call("rsnrpz_reset", vi, ViSession(vi))

    def info(self, vi: int, ch: int) -> dict[str, str]:
        """All 'key:value' info entries of the sensor."""
        n = self._get("rsnrpz_chan_infosCount", vi, ch, ViInt32)
        buf = C.create_string_buffer(_BUF)
        out = {}
        for i in range(n):
            self._call("rsnrpz_chan_infoHeader", vi, ViSession(vi), ViInt32(ch), ViInt32(i), ViInt32(_BUF), buf)
            key, _, value = buf.value.decode("latin-1", "replace").partition(":")
            out[key.strip()] = value.strip()
        return out

    def error_query(self, vi: int) -> tuple[int, str]:
        code, buf = ViInt32(), C.create_string_buffer(512)
        self._call("rsnrpz_error_query", vi, ViSession(vi), C.byref(code), buf)
        return code.value, buf.value.decode("latin-1", "replace").strip()

    # ------------------------------------------------------------------ settings
    def get_frequency(self, vi, ch) -> float:
        return self._get("rsnrpz_chan_getCorrectionFrequency", vi, ch, ViReal64)

    def set_frequency(self, vi, ch, hz: float) -> None:
        self._set("rsnrpz_chan_setCorrectionFrequency", vi, ch, ViReal64(hz))

    def get_averaging(self, vi, ch) -> dict:
        return {
            "enabled": bool(self._get("rsnrpz_avg_getEnabled", vi, ch, ViBoolean)),
            "auto": bool(self._get("rsnrpz_avg_getAutoEnabled", vi, ch, ViBoolean)),
            "count": self._get("rsnrpz_avg_getCount", vi, ch, ViInt32),
            "auto_resolution": self._get("rsnrpz_avg_getAutoResolution", vi, ch, ViInt32),
            "auto_max_time_s": self._get("rsnrpz_avg_getAutoMaxMeasuringTime", vi, ch, ViReal64),
        }

    def set_averaging_manual(self, vi, ch, count: int) -> None:
        self._set("rsnrpz_avg_configureAvgManual", vi, ch, ViInt32(count))

    def set_averaging_auto(self, vi, ch, resolution: int) -> None:
        self._set("rsnrpz_avg_configureAvgAuto", vi, ch, ViInt32(resolution))

    def set_auto_max_time(self, vi, ch, seconds: float) -> None:
        self._set("rsnrpz_avg_setAutoMaxMeasuringTime", vi, ch, ViReal64(seconds))

    def get_offset(self, vi, ch) -> tuple[bool, float]:
        return (
            bool(self._get("rsnrpz_corr_getOffsetEnabled", vi, ch, ViBoolean)),
            self._get("rsnrpz_corr_getOffset", vi, ch, ViReal64),
        )

    def set_offset(self, vi, ch, enabled: bool, db: float) -> None:
        self._set("rsnrpz_corr_setOffset", vi, ch, ViReal64(db))
        self._set("rsnrpz_corr_setOffsetEnabled", vi, ch, ViBoolean(int(enabled)))

    def get_duty_cycle(self, vi, ch) -> tuple[bool, float]:
        return (
            bool(self._get("rsnrpz_corr_getDutyCycleEnabled", vi, ch, ViBoolean)),
            self._get("rsnrpz_corr_getDutyCycle", vi, ch, ViReal64),
        )

    def set_duty_cycle(self, vi, ch, enabled: bool, percent: float) -> None:
        self._call(
            "rsnrpz_corr_configureDutyCycle", vi, ViSession(vi), ViInt32(ch), ViBoolean(int(enabled)), ViReal64(percent)
        )

    def get_aperture(self, vi, ch) -> float:
        return self._get("rsnrpz_chan_getContAvAperture", vi, ch, ViReal64)

    def set_aperture(self, vi, ch, seconds: float) -> None:
        self._set("rsnrpz_chan_setContAvAperture", vi, ch, ViReal64(seconds))

    def get_smoothing(self, vi, ch) -> bool:
        return bool(self._get("rsnrpz_chan_getContAvSmoothingEnabled", vi, ch, ViBoolean))

    def set_smoothing(self, vi, ch, enabled: bool) -> None:
        self._set("rsnrpz_chan_setContAvSmoothingEnabled", vi, ch, ViBoolean(int(enabled)))

    # ------------------------------------------------------------------ measuring
    def prepare(self, vi, ch, mode: int, count: int = 1) -> None:
        """Stop whatever runs, then single-shot measurement with immediate trigger in the given mode."""
        self.abort(vi, ch)
        self._set("rsnrpz_chan_setInitContinuousEnabled", vi, ch, ViBoolean(0))
        self._set("rsnrpz_chan_mode", vi, ch, ViInt32(mode))
        self._set("rsnrpz_trigger_setSource", vi, ch, ViInt32(TRIGGER_SOURCE_IMMEDIATE))
        if mode == MODE_BUF_CONTAV:
            self._set("rsnrpz_chan_setContAvBufferSize", vi, ch, ViInt32(count))
        self._set("rsnrpz_trigger_setCount", vi, ch, ViInt32(count))

    def abort(self, vi, ch) -> None:
        self._call("rsnrpz_chan_abort", vi, ViSession(vi), ViInt32(ch))

    def read(self, vi, ch, timeout_ms: int) -> float:
        p = ViReal64()
        self._call("rsnrpz_meass_readMeasurement", vi, ViSession(vi), ViInt32(ch), ViInt32(timeout_ms), C.byref(p))
        return p.value

    def read_buffer(self, vi, ch, count: int, timeout_ms: int) -> list[float]:
        arr, n = (ViReal64 * count)(), ViInt32()
        self._call(
            "rsnrpz_meass_readBufferMeasurement",
            vi,
            ViSession(vi),
            ViInt32(ch),
            ViInt32(timeout_ms),
            ViInt32(count),
            arr,
            C.byref(n),
        )
        return list(arr)[: n.value]

    def zero_start(self, vi, ch) -> None:
        self._call("rsnrpz_chan_zero", vi, ViSession(vi), ViInt32(ch))

    def zero_complete(self, vi, ch) -> bool:
        return bool(self._get("rsnrpz_chan_isZeroComplete", vi, ch, ViBoolean))
