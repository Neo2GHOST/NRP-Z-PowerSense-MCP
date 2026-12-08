# NRP-Z PowerSense MCP — AI control of Rohde & Schwarz NRP-Z USB power sensors

<p align="center">
  <img src="docs/images/rs-nrp-z92.jpg" alt="Rohde & Schwarz NRP-Z92 average power sensor (9 kHz – 6 GHz, 2 nW – 2 W) with its matched 6 GHz attenuator" width="260">
</p>

<p align="center"><sub>Rohde & Schwarz NRP-Z92 average power sensor (9 kHz – 6 GHz, 2 nW – 2 W) with its matched 6 GHz attenuator — the sensor this server was developed and tested on. Photo: Neo2GHOST.</sub></p>

**NRP-Z PowerSense** is a [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server that turns a
**Rohde & Schwarz NRP-Z92** USB average power sensor (3-path diode sensor, 9 kHz – 6 GHz, −57 … +33 dBm) into an RF
power meter an AI assistant can use directly, without a base unit and without VISA.

Highlights:

- Talks to the sensor through the official R&S NRP-Toolkit driver (`rsnrpz_64.dll`) via `ctypes`.
- **Measure** continuous-average power in W and dBm, single results or statistics (`measure_power`).
- **Fast series** buffered inside the sensor, up to 8192 values (`measure_buffered`), and **timed logging** up to 900 s
  with CSV export (`log_power`).
- **Configure** correction frequency, averaging (auto or fixed count), offset for attenuators, aperture, smoothing,
  duty cycle; **zeroing** guarded by an explicit user confirmation.
- Clear warnings when a result is below the noise floor or the correction frequency does not match the signal.

**Driver:** the R&S driver files are not included in this repository (they are copyrighted by Rohde & Schwarz).
Install the free **R&S NRP-Toolkit** (with the SDK option) from rohde-schwarz.com before use.

## Compatible instruments

| Instrument | Status |
|---|---|
| **R&S NRP-Z92** (3-path diode, 9 kHz – 6 GHz, 2 nW – 2 W) | ✅ **Verified** |
| R&S NRP-Z11, NRP-Z21, NRP-Z22, NRP-Z23, NRP-Z24, NRP-Z31, NRP-Z41, NRP-Z61, NRP-Z91, NRP-Z211, NRP-Z221 (diode sensors) | ⚠️ Untested — same rsnrpz driver and ContAv mode; power/frequency limits differ |
| R&S NRP-Z51, NRP-Z52, NRP-Z55, NRP-Z56, NRP-Z57, NRP-Z58 (thermal sensors) | ⚠️ Untested — ContAv works the same way, slower settling |
| R&S NRP-Z27, NRP-Z37 (power sensor modules), NRP-Z28, NRP-Z98 (level control sensors) | ⚠️ Untested / needs work |
| R&S NRP-Z81, NRP-Z85, NRP-Z86 (wideband peak sensors) | ⚠️ Untested / needs work — only average modes are implemented, no trace/burst/statistics |
| R&S FSH-Z1, FSH-Z18 (FSH power sensors using the NRP-Z interface) | ⚠️ Untested / needs work |

Untested instruments are listed because they share the same protocol or SCPI command set. Reports and pull requests from owners of these instruments are welcome.

---

## Technical documentation (NRP-Z92 MCP)

MCP server for the Rohde & Schwarz **NRP-Z92** USB average power sensor (3-path diode, 9 kHz – 6 GHz,
2 nW – 2 W). It talks to the sensor through the R&S NRP-Toolkit VXIplug&play driver `rsnrpz_64.dll`
via `ctypes`; no VISA is needed. It should also work with other NRP-Z sensors in ContAv mode, but it has
only been tested on the NRP-Z92.

## Requirements

- Windows, 64-bit Python ≥ 3.11
- R&S NRP-Toolkit with the SDK option (installs `rsnrpz_64.dll` into `C:\Windows\System32`)
- Sensor connected via USB (shows as *R&S NRP-Z Power Sensors* in Device Manager)

Tested driver set: NRP-Toolkit 4.4.0.0 (USB driver `rsnrpz_x64.sys` 2.71.0.0, `rsnrpz_64.dll` 3.0.1.0,
`NrpControl2_64.dll` 3.70.1.0). The R&S driver files are not redistributed here; download the NRP-Toolkit from
rohde-schwarz.com. To use a DLL outside the system path, set `NRPZ_DLL` to its full path.

## Install

```powershell
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
claude mcp add --scope user nrpz92 -- "C:/path/to/NRP-Z-PowerSense-MCP/.venv/Scripts/python.exe" -m nrpz_mcp
```

Environment variables (optional):

| Variable        | Default          | Meaning                                              |
|-----------------|------------------|------------------------------------------------------|
| `NRPZ_RESOURCE` | `auto`           | e.g. `USB::0x0aad::0x0062::<serial>`; auto = first sensor |
| `NRPZ_DLL`      | `rsnrpz_64.dll`  | full path of the driver DLL if not on the DLL path   |

## Tools

| Tool               | What it does                                                                 |
|--------------------|------------------------------------------------------------------------------|
| `list_sensors`     | sensors visible to the driver (no open)                                      |
| `get_status`       | identity, ranges, calibration date, all settings, zeroing state, warnings    |
| `configure`        | frequency, averaging (auto/count), auto resolution, offset, aperture, smoothing, duty cycle |
| `measure_power`    | ContAv result(s) in W and dBm, statistics for count > 1                     |
| `measure_buffered` | fast series filled inside the sensor (up to 8192 values), optional CSV      |
| `log_power`        | timed series up to 900 s, optional CSV                                      |
| `zero`             | zeroing; needs RF off, `user_confirmed=true`                                 |
| `reset_sensor`     | *RST to defaults, `user_confirmed=true`                                      |
| `disconnect`       | closes the driver session (hands the sensor back to Power Viewer)            |

## Notes

- The NRP-Z92 supports only continuous-average modes (ContAv and buffered ContAv); the driver
  rejects burst, timeslot, trace and statistics modes for this sensor.
- Always set `frequency_hz` to the signal frequency; the frequency-response correction depends on it.
- R&S Power Viewer can run at the same time (the driver allows it), but both programs change the same
  sensor settings. Close it for reliable remote measurements.
- Auto averaging with no signal takes about 6 s per result (the sensor averages noise up to its time limit).
  With a signal present it is much faster, or use a fixed count.
- Buffered mode needs the trigger count to equal the buffer size; the server sets both.

## Tests

```powershell
.venv/Scripts/python.exe -m pytest -q   # fake driver, no hardware needed
```

## License

[MIT](LICENSE) © 2026 Neo2GHOST. Third-party trademarks and product names belong to their owners; this project is not
affiliated with or endorsed by any instrument manufacturer.
