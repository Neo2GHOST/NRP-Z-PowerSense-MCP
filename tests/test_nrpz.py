"""Unit tests with a fake driver (no hardware needed)."""

import pytest

from nrpz_mcp import sensor as sensor_mod
from nrpz_mcp.driver import ERR_MAX_TIME_EXCEEDED, MODE_BUF_CONTAV, MODE_CONTAV, NrpzError
from nrpz_mcp.sensor import Sensor, SensorError, stats, to_dbm


class FakeDriver:
    def __init__(self, power=1e-3):
        self.warnings = []
        self.power = power
        self.calls = []
        self.opened = 0
        self.closed = 0
        self.freq = 1e9
        self.avg = {"enabled": True, "auto": True, "count": 4, "auto_resolution": 3, "auto_max_time_s": 4.0}
        self.aperture = 0.02
        self.offset = (False, 0.0)
        self.duty = (False, 100.0)
        self.smoothing = False
        self.mode = None
        self.fail_read = None
        self.zero_polls = 2
        self.errors = [(-200, "old error")]

    def sensors(self):
        return [{"resource": "USB::0x0aad::0x0062::123456", "type": "NRP-Z92", "serial": "123456"}]

    def open(self, resource, reset=False):
        self.opened += 1
        return 7

    def close(self, vi):
        self.closed += 1

    def reset(self, vi):
        self.calls.append("reset")

    def info(self, vi, ch):
        return {"Type": "NRP-Z92", "Serial": "123456", "MinPower": "2e-09", "MaxPower": "2", "MinFreq": "9000", "MaxFreq": "6e+09"}

    def error_query(self, vi):
        return self.errors.pop(0) if self.errors else (0, "No Error")

    def get_frequency(self, vi, ch):
        return self.freq

    def set_frequency(self, vi, ch, hz):
        self.freq = hz

    def get_averaging(self, vi, ch):
        return dict(self.avg)

    def set_averaging_manual(self, vi, ch, n):
        self.avg.update(auto=False, count=n)

    def set_averaging_auto(self, vi, ch, res):
        self.avg.update(auto=True, auto_resolution=res)

    def set_auto_max_time(self, vi, ch, s):
        self.avg["auto_max_time_s"] = s

    def get_offset(self, vi, ch):
        return self.offset

    def set_offset(self, vi, ch, on, db):
        self.offset = (on, db)

    def get_duty_cycle(self, vi, ch):
        return self.duty

    def set_duty_cycle(self, vi, ch, on, pct):
        self.duty = (on, pct)

    def get_aperture(self, vi, ch):
        return self.aperture

    def set_aperture(self, vi, ch, s):
        self.aperture = s

    def get_smoothing(self, vi, ch):
        return self.smoothing

    def set_smoothing(self, vi, ch, on):
        self.smoothing = on

    def prepare(self, vi, ch, mode, count=1):
        self.mode = (mode, count)
        self.calls.append(("prepare", mode, count))

    def abort(self, vi, ch):
        self.calls.append("abort")

    def read(self, vi, ch, timeout_ms):
        if self.fail_read:
            raise self.fail_read
        return self.power

    def read_buffer(self, vi, ch, count, timeout_ms):
        assert self.mode == (MODE_BUF_CONTAV, count)
        return [self.power] * count

    def zero_start(self, vi, ch):
        self.calls.append("zero")

    def zero_complete(self, vi, ch):
        self.zero_polls -= 1
        return self.zero_polls <= 0


@pytest.fixture(autouse=True)
def no_tasklist(monkeypatch):
    monkeypatch.setattr(sensor_mod, "running_viewers", lambda: [])
    monkeypatch.setattr(sensor_mod.time, "sleep", lambda s: None)


def test_to_dbm():
    assert to_dbm(1e-3) == pytest.approx(0.0)
    assert to_dbm(2.0) == pytest.approx(33.0103, abs=1e-3)
    assert to_dbm(0) is None and to_dbm(-1e-10) is None


def test_stats_mean_in_watts():
    s = stats([1e-3, 3e-3])
    assert s["mean_w"] == pytest.approx(2e-3)
    assert s["mean_dbm"] == pytest.approx(3.010, abs=1e-3)
    assert s["n"] == 2 and "std_w" in s


def test_session_opened_once_and_measure():
    d = FakeDriver(power=1e-6)
    s = Sensor(d)
    assert s.measure(3) == [1e-6] * 3
    s.measure(1)
    assert d.opened == 1
    assert d.mode == (MODE_CONTAV, 1)


def test_configure_validation_and_values():
    d = FakeDriver()
    s = Sensor(d)
    with pytest.raises(SensorError):
        s.configure(frequency_hz=7e9)
    with pytest.raises(SensorError):
        s.configure(averaging="lots")
    with pytest.raises(SensorError):
        s.configure(auto_resolution=5)
    st = s.configure(frequency_hz=2.4e9, averaging=32, offset_db=20, duty_cycle_percent=10)
    assert st["frequency_hz"] == 2.4e9
    assert st["averaging"]["auto"] is False and st["averaging"]["count"] == 32
    assert st["offset"] == {"enabled": True, "db": 20}
    assert st["duty_cycle"] == {"enabled": True, "percent": 10}
    assert s.frequency_set_here
    st = s.configure(averaging="auto", offset_db=0, duty_cycle_percent=100)
    assert st["averaging"]["auto"] and st["offset"]["enabled"] is False and st["duty_cycle"]["enabled"] is False


def test_buffered_restores_settings():
    d = FakeDriver()
    s = Sensor(d)
    vals = s.measure_buffered(50, 0.001, 2, 10)
    assert len(vals) == 50
    assert d.avg["auto"] is True and d.aperture == 0.02
    assert d.mode == (MODE_CONTAV, 1)


def test_timeout_aborts_but_keeps_session():
    d = FakeDriver()
    d.fail_read = NrpzError("meass_readMeasurement", ERR_MAX_TIME_EXCEEDED, "Maximum time exceeded")
    s = Sensor(d)
    with pytest.raises(NrpzError):
        s.measure()
    assert "abort" in d.calls and s.vi is not None and d.closed == 0


def test_fatal_error_drops_session():
    d = FakeDriver()
    d.fail_read = NrpzError("meass_readMeasurement", -1073807343, "Resource not found")
    s = Sensor(d)
    with pytest.raises(NrpzError):
        s.measure()
    assert s.vi is None and d.closed == 1


def test_zero_clears_old_errors_then_succeeds():
    d = FakeDriver()
    s = Sensor(d)
    out = s.zero(5)
    assert out["zeroed"] and s.zeroed_at is not None


def test_warnings():
    d = FakeDriver()
    s = Sensor(d)
    s.measure()
    w = " ".join(s.warnings([-1e-10]))
    assert "correction frequency" in w and "Not zeroed" in w and "lower limit" in w
    assert "maximum" in " ".join(s.warnings([3.0]))


def test_log_runs_for_duration(monkeypatch):
    d = FakeDriver()
    s = Sensor(d)
    t = [0.0]

    def mono():
        t[0] += 0.3
        return t[0]

    monkeypatch.setattr(sensor_mod.time, "monotonic", mono)
    rows = s.log(3.0, 0.0, 5)
    assert rows and all(0 <= r[0] < 3.0 for r in rows)
