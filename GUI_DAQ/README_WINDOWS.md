# MiniDAQ GUI on Windows

Copied from `phase2_MiniDAQ/GUI_DAQ` at commit `124dc6d` (2026-09-23), made to
run on Windows, then updated by three-way merges to upstream `1654ccb`
(2026-11-03, base `124dc6d`) and `c374269` (2026-12-01, base `1654ccb`).
Upstream renamed `GUI_DAQ_init.py` to `openWindow.py` in `c374269`. On Linux every file behaves exactly as upstream: all Windows code
sits behind `sys.platform == "win32"` checks.

## Why the upstream GUI is Linux-only

Raw Ethernet (control, FPGA programming and detector data) goes through two
libpcap helpers in `native_capture/` (`ethernet_frame_io`, `minidaq_capture`)
that are built with `make` and granted `CAP_NET_RAW` with `setcap`. They use
POSIX APIs (`poll`, `fcntl`, signals). The Python side reads the interface MAC
with `fcntl.ioctl(SIOCGIFHWADDR)`, waits on pipes with `selectors`, and lists
interfaces with `pcapy-ng`. None of that exists on Windows.

## What replaces it

| Linux | Windows |
|---|---|
| `native_capture/ethernet_frame_io` (subprocess) | `win_pcap.PcapEthernetPort`, in-process through Npcap `wpcap.dll` |
| `fcntl.ioctl` MAC lookup | `win_pcap.interface_mac` (IP Helper API) |
| `native_capture/minidaq_capture` (subprocess) | `win_capture.run_live` inside `CaptureThread` |
| `native_capture/isolated_hits.h` | `isolated_hit_filter.py` (line-by-line port) |
| `pcapy.findalldevs()` | `win_pcap.list_devices()`; the combo box shows "Ethernet 3 - adapter (MAC)" |
| `install_native.sh` | `install_windows.ps1` + `requirements-windows.txt` |

Output is unchanged: same `.dat` words, same `MINIDAQ_STATS` / status lines.
`test_win_capture.py` runs the upstream native capture tests
(`test_isolated_hits.NativeIsolationTests`) against the Windows code.

Files changed from upstream: `ethernet_jtag_protocol.py`, `CaptureThread.py`,
`tab_capture.py`, `tab_lpgbt.py` (interface label, default bitstream path), `tab_csm.py` and `tab_sca.py`
(matplotlib temp dir), `Worker_lpGBT.py` and `tab_elink.py` (CSV files found
next to the script, so the GUI can start from any directory), `openWindow.py`
(imports `win_runtime` first), `native_decoder/setup.py` and `cppfit/setup.py`
(MSVC options), `pop_prbs.py` and `pop_link_setup.py` (readback pages 6-8 decoded
for the link count `firmware_links.py` detects, any MiniDAQ build; not Windows
specific, worth sending upstream). New: `firmware_links.py`, `test_firmware_links.py`, `win_pcap.py`,
`win_capture.py`, `isolated_hit_filter.py`, `win_runtime.py`, `test_win_capture.py`, `cppfit/msvc_compat.h`,
`install_windows.ps1`, `requirements-windows.txt`, `setup_new_pc.ps1`/`.bat`, this file.

Upstream `c374269` adds a trailer limit ("Maximum trailers to capture", on by
default at 10,000,000) to the Linux capture helper; `win_capture.py` has the same
limit (`--max-trailers`), so a capture stops at the same word on both systems.

Upstream `c374269` imports `vivado_programmer.py` but did not commit it.
`tab_express.py` and `jtag_target_selector.py` therefore import it inside a
`try`: until upstream adds the file, the Express Setup tab's MiniDAQ programming
and JTAG scan print "vivado_programmer.py is missing" and everything else works.
Remove that fallback once the file arrives. (On the KCU105, program the MiniDAQ
FPGA with `tcl/program_kcu105.tcl` instead.)

C++ extensions with MSVC: both build with Visual Studio 2022 Build Tools.
`trackfit_cpp.cpp` uses the POSIX `ssize_t`, supplied by the force-included
`cppfit/msvc_compat.h`. Both extensions are compiled with
`_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR`: PyQt5-Qt5 5.15.2 loads an old
`msvcp140.dll`, and `std::mutex` built with MSVC 17.10+ otherwise crashes the
GUI on import (access violation in `import native_decoder_cpp`).
Third-party extensions have the same problem: `awkward_cpp` (used by `uproot`
for ROOT RT files) crashes when imported after PyQt5. `win_runtime.py`, imported
first by `openWindow.py`, loads the newer `msvcp140.dll` from System32 before
PyQt5 so every module shares it.

## Updating to a newer upstream

Upstream files are CRLF. Merge each file changed on both sides with line endings
normalised (`git merge-file` on LF copies of ours/base/theirs, then back to
CRLF); otherwise the whole file shows as one conflict. Rebuild `native_decoder`
when `native_decoder.cpp` changes (close the GUI first: Windows locks the
loaded `.pyd`).

Run the unit tests with `.\.venv\Scripts\python.exe -m win_runtime` (the same
runtime preload, then `unittest discover`). 2026-12-01, upstream `c374269` plus
the CSM QC page: 418 tests, all pass except `NativeIsolationTests` (g++) and the
three that import the missing `vivado_programmer.py` (`test_vivado_programmer`,
`test_jtag_target_selector`, one in `test_express_setup`).

## CSM QC page

`tab_qc.py` is the page and `csm_qc.py` the sequence; neither exists upstream.
They also add small hooks to `tab_lpgbt.py` (result callbacks on the IDCODE and
programming starts), `Worker_Monitor.py` and `tab_monitor.py` (`scan_limit`) and
`MainWindow.py` (the tab and `show_adc_plots`). Keep these when merging upstream.
QC scans mezzanines in the mezz page's "auto" mode (just the checked boxes) and
restores the operator's mode afterwards, so the scan's own "expected mezzanines"
dialog does not appear; QC asks about missing mezzanines itself.
Results go to `<output>/<serial>/<operator>/YYYYMMDDHHMM/`: `qc_summary.txt`,
`qc_summary.json`, `qc_log.txt`, the monitoring CSV and plot, `plots/ADC_overall/`
and the capture's run folder. A failed step offers **Redo this step** (after
making the hardware safe) or **Stop QC**. The page sets the number of
monitoring runs (default 20) and the spectra run (default 30 to 60 s, at least
20 triggers). Each of PRBS, BER monitor, Monitoring and Spectra run has a
**Skip** box. A skipped PRBS or BER monitor works as a target BER of 0: the
configuration still runs, only the measurement is left out. A skipped
monitoring or spectra run leaves that step out. Skipped steps show blue and
read SKIPPED in the report, with the reason ("skipped by the operator" or
"target BER 0"); `qc_summary.txt` has a `Skipped:` line and the PASS pop-up
names them. The spectra run uses the Ethernet Capture page's
**Triggered_internal** profile (selected through the page, so its run-mode
registers are written; the operator's profile comes back afterwards) and fails
when any detected TDC has no hits in its ADC plot. Monitoring scans every 3 s. Each reading (mezzanine, SCA and lpGBT voltages and
temperatures) fails the QC when more than 20 % of its scans (at least 2) are bad,
meaning empty or abnormal, or when its noise around a straight-line fit exceeds
50 mV or 5 °C (warm-up drift is not counted). Abnormal is deliberately wide, to
catch dead or stuck sensors: voltages outside 0.5 to 5 V (VSSA −0.5 to 0.5 V,
VREF 0.25 to 1 V) and temperatures outside 10 to 80 °C (`MONITOR_QC_RANGES` in
`csm_qc.py`). Readings outside the Monitor page limits but inside those ranges,
and fewer bad scans, are only noted in the report. PRBS or D-line errors clear the
count and the measurement starts again, up to 3 times, before the step fails. `PRBS_LINE_RATE_BPS` in `csm_qc.py` is 12.8e9 as the
QC procedure specifies; the transceivers themselves run at 10.24 Gb/s.

Tested on Windows 11, Python 3.11, Npcap 1.90 (2026-10-28): all upstream unit
tests pass except `test_isolated_hits.NativeIsolationTests`, which compiles the
Linux helper with g++; `test_win_capture.py` runs those cases against the Windows
code (15/15). The full GUI starts (11 tabs, native decoder and track fitting
active). 2026-10-29: Ethernet control to the KCU105 works (FPGA register
writes and link-status readback). Later the same day: master and slave lpGBT
configured (uplink ready = 11), CSM FPGA IDCODE read over the SCA.

Upstream `1654ccb` also adds firmware registers 71 (external-trigger logic) and
72 (SMA trigger gates). With firmware older than that, the GUI shows "Local
settings only" for the external-trigger editor and the FPGA ignores writes to
71/72; everything else works.

## Install and run

1. On a new PC, double-click **`setup_new_pc.bat`**. It checks for Python
   3.11, the Visual C++ runtime and Npcap, downloads and installs what is
   missing (each installer only if it is validly signed by its publisher), then
   runs `install_windows.ps1`. A `.venv` copied from another PC is renamed and
   rebuilt. `setup_new_pc.bat -CheckOnly` only reports. The free Npcap installer
   cannot run unattended, so its window opens: keep the defaults. If you tick
   "Restrict Npcap driver's access to Administrators only", start the GUI as
   administrator.
2. Start the GUI:

   ```powershell
   .\.venv\Scripts\python.exe openWindow.py
   ```

3. On the **Ethernet Capture** tab select the adapter cabled to the KCU105
   (for the 1000BASE-T link: a gigabit NIC, no IP configuration needed).

## lpGBT temperature calibration

The lpGBT internal temperature sensor (the `Temp` reading of the master and
slave lpGBT on the Monitor page and in the CSM live window) is calibrated per
chip. Put CERN's calibration data, `lpgbt_calibration.db` or
`lpgbt_calibration.csv` (the same data; the `.db` looks up faster), in
`GUI_DAQ`, or set `LPGBT_CALIBRATION_FILE` to its path. The files are 185 to
220 MB, so they are not in git (`.gitignore`); copy them to each PC.

`lpgbt_calibration.py` follows CERN's `lpgbt_control_lib`
(`lpgbt_calibrated.py`). The reader reads each lpGBT's chip ID once and looks it
up. The first scan estimates the temperature with VREF at its 0 °C tuning code.
VREF is then tuned to 1 V for the latest temperature
(`VREFTUNE = VREF_SLOPE·T + VREF_OFFSET`). Each reading is the calibrated ADC
voltage at gain x2 times `TEMPERATURE_SLOPE` plus `TEMPERATURE_OFFSET`, and it
retunes VREF for the next scan. The log shows `CHIPID ...: per-chip temperature
calibration`. A chip that is not in the file, an unreadable chip ID, or a
missing file gives `average temperature calibration` (the mean over all chips)
instead. A reading outside −60 to 150 °C is shown but not used for tuning.

VREF used to be left at code 128. Now that it is tuned to 1 V, the other lpGBT
ADC readings (VDD monitors, VTRx thermistor), whose conversions assume
VREF = 1 V, shift slightly towards their true values. Those conversions are
not yet calibrated per chip.

## Limits

* Detector-data capture runs in Python (numpy per packet). It is meant for
  bring-up and moderate rates; at full gigabit line rate expect kernel drops,
  which are reported as `[WARN] libpcap kernel drops`. The `.dat` file is still
  written in order.
* The C++ extensions (`native_decoder`, `cppfit`) need MSVC Build Tools (the
  installer builds them when found). Without them the GUI falls back to the
  Python decoder and track fitting is disabled.
* Without a saved choice the capture tab selects the first adapter with link
  (often the office NIC). Select the KCU105 adapter once; the GUI remembers it.
* `numpy==2.4.1` needs Python 3.11 or newer (the installer defaults to 3.11).
