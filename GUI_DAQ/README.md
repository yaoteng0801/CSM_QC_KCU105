# MiniDAQ GUI

This directory contains the current `master` GUI for MiniDAQ configuration,
Ethernet acquisition, monitoring, geometry display, and `.dat` replay. The GUI
uses Ethernet for detector control and acquisition; MiniDAQ FPGA programming
uses XSDB and `hw_server` from the installed Xilinx tools. See the
[repository README](../README.md) for the firmware architecture, register 61
chamber map, FIFO configuration, and complete 40-bit data formats.

## Install and Run

```bash
cd GUI_DAQ
source ./install_native.sh
python openWindow.py
```

## Express Setup

The first tab brings MiniDAQ programming, CSM/lpGBT setup, chamber selection,
mezzanine configuration, and live-monitor shortcuts onto one page. Select the
Ethernet interface on **Ethernet Capture** first; Express uses that same interface.

The **UID** dropdown is populated by a background JTAG scan at startup. Discovery
uses lightweight XSDB when supplied by the selected installation, with Vivado
Hardware Manager as a fallback. The scan log reports the engine and elapsed time. It lists
only adapters with a detected **XCKU** FPGA, displaying both the adapter serial
and device name. Use **Scan** to refresh after changing cables. A previous
selection is restored when available; with multiple new targets, choose the
board explicitly. Discovery reads device identities without programming or
resetting the FPGA. Loading is blocked until the scan finishes and a target is
selected. Closing the GUI cancels discovery and cleans up its private processes.

- **Load miniDAQ** uses XSDB from the entered Xilinx tools version, selected UID
  and FPGA device, server port, and firmware basename. After verified programming it waits for link settling
  and restores `minidaq_parameters.ini`. Set persistent register defaults using
  **MiniDAQ_setup → Set as default**. Loading defaults never starts acquisition.
- **Load CSM** configures the checked master/slave lpGBTs and programs the CSM
  FPGAs selected by the separate programming-progress checkboxes. Choose the CSM
  bitstream with **Browse**; programming progress is shared with LpGBT Config.
  Master bootstrap writes may initially have no reply, but setup passes only
  after three consecutive uplink-ready reads. An unverified bootstrap is then
  repeated with reply verification and its uplink checked again. Final link
  verification reads hardware status rather than trusting an indicator color.
  Leave absent CSMs' lpGBT and FPGA programming checkboxes unchecked.
- Enter each CSM's chamber name and click **Select mezz** to load matching RT
  and geometry files when available. **Auto** selects all mezzanines,
  **Chamber-depend** uses the chamber reference range, and **Manual** keeps the
  checked selection. Auto continues with detected boards even when other slots
  are empty. A blank chamber name preserves that CSM's current selection.
  Setup stops if the scan detects no boards. Selection and status are shared with Mezz Config.
- **Mezz Config** runs scan, optional YAML settings, TDC/ASD programming, reset,
  D-line checking, and input restoration. **Full setup** performs MiniDAQ and CSM
  programming first, then the mezzanine sequence. A failed task stops the sequence.
- The ASD threshold is displayed in mV (`2 × (code − 128)`). Changing it updates
  the shared configuration; program ASDs to apply it. Each mezzanine shows TDC,
  ASD, and D-line indicators. Live-monitor buttons open measurement selectors.

The port retains this project's startup acquisition defaults, including the
20-cycle window and 40000-cycle pulse interval. Online Capture Setup and the
TDC spectra fit/all-hit selection are preserved. **Load miniDAQ** and **Full
setup** locate the requested Vivado/Vivado Lab installation when installed, otherwise
an available installation from PATH or the usual `/tools`, `/hdd`, and `/opt`
Xilinx folders. Programming requires executable `xsdb` alongside those tools;
it does not launch Vivado Hardware Manager. The resolved tool and bitstream paths are printed before launch.
The bitstream field accepts a full `.bit` path or the legacy firmware basename.
If that basename is absent from `firmware/`, the newest matching file in the
sibling `firm_MiniDAQ` build is used. XSDB loads only the `.bit` file; `.ltx` files
are used separately for Vivado ILA debugging. The launcher reuses an existing
hardware server or starts and cleans up its own server, without killing others.
Before launching XSDB, the GUI checks that a configured Digilent UID is among
the connected USB adapters. If two adapters are connected, choose the one wired
to MiniDAQ. An existing local server restricted to another UID is left running;
programming uses its own temporary port instead. Stage messages appear in the
GUI log, and a stalled XSDB process is stopped after 120 seconds. XSDB selects
the exact adapter, FPGA part, and chain position from the dropdown, uses 15 MHz
JTAG, and checks configuration status before reporting success. Full setup stops
if programming or the subsequent parameter restoration fails.

## Program a CSM FPGA over Ethernet

The [shared bitstream folder](../README.md#bitstream-downloads) is the location
for new FPGA builds. Download the CSM `.bit` file locally before selecting it
in the GUI; existing checked-in bit files remain available.

Select the board-facing interface on the **Ethernet Capture** tab. On the
**LpGBT Config** tab, select the `.bit` file and click **Program via Ethernet**
for CSM0 or CSM1. The current hardware route programs SCA0 on the selected CSM.
A preliminary IDCODE read is not required because the firmware performs its own
final DONE/INIT and JTAG capture-status check.

The GUI sends 1408-byte chunks using raw EtherType `0x88B5`. Progress advances
only after the FPGA returns both transport admission and SCA completion
acknowledgements. Every chunk has a CRC32, the complete bitstream has a CRC32,
and the FPGA reports the rolling CRC in each completion ACK. A lost frame or
ACK is retried at most three times with the same session/sequence identity;
cancel sends an ABORT frame and releases the firmware programmer.

The **Read IDCODE** button uses the same raw-Ethernet and SCA/JTAG path without
starting a programming session. Firmware returns `IDCODE_ACK` with the complete
32-bit value and the captured IR status, so the GUI reports IDCODE, DONE, and
INIT. The FPGA status indicator requires the expected `0x0362D093` IDCODE and,
when the bitstream supports status reporting, valid DONE/INIT. The request is
safe to repeat: a duplicate request replays the cached result instead of
rerunning the JTAG scan.

## Ethernet Traffic Classes

MiniDAQ uses three independent raw-Ethernet traffic classes:

- `0x0068`: detector hit frames. The FPGA TX scheduler gives this class
  priority whenever the hit FIFO contains at least 1024 40-bit words.
- `0x88B5`: programming and active control. FPGA register writes, lpGBT writes,
  SCA commands, JTAG programming, and their acknowledgements use this class.
- `0x88B6`: monitoring/readback. FPGA, lpGBT, and SCA read replies use a
  separate pair of request/result FIFOs. TX admission requires at most 256 hit
  words and is limited to one monitor frame per millisecond.

The generic `MDC1`/`MDM1` control protocol is version 2. FPGA readback remains
160 bits, but pages 1-4 and 6-8 are right-aligned at bit 0 and contain no
embedded page-address or UART-parity byte. Page 5 remains the complete 160-bit
BER record. The requested address is verified from the Ethernet response
metadata instead of from the readback payload.

Arbitration is locked until the selected frame's `TLAST`, so bytes from two
classes can never be interleaved. The acquisition capture filter accepts only
the exact `0x0068` hit class; control and monitoring replies are consumed by
the raw-Ethernet helper and never enter the hit decoder.

All GUI hardware access is now Ethernet-only. lpGBT requests carry their CSM
and master/slave target explicitly, so there is no persistent routing register
or legacy selection state in the FPGA.

The detector source MAC and capture filter are fixed by the current firmware:

```text
ether src 02:00:00:c7:05:01 and ether[12:2] = 0x0068
```

The low-level filter field is hidden in the normal workflow. The GUI removes
the obsolete `last/last_filter` setting from `capture_settings.ini` at startup
and always restores this filter, so an old saved filter cannot silently block
detector hits.

## Acquisition Profiles

Select the profile on the **Ethernet Capture** tab before live capture or DAT
replay:

| GUI profile | `acquisition_mode` | `noise_test_mode` | Data interpreted as |
|---|---:|---:|---|
| Triggered | 0 | 0 | Trigger-driven events |
| Triggerless | 1 | 0 | Per-chamber hit-driven events |
| Triggerless Noise Raw | 1 | 1 | Unframed raw hit words |
| Triggerless Noise Counter | 1 | 2 | One-second cumulative counter records |

For live capture, select the board-facing Ethernet interface, output directory,
run number, and profile, then click **Start DAQ**. The GUI applies and verifies
the selected mode before it starts hardware acquisition. It writes only the
detector words to the run `.dat` file while decoding the same stream for the
live plots.

**Remove isolated hits from .dat** is unchecked by default. In **Triggerless** event
mode, check it before starting to remove hits with no immediately adjacent
hit tube in the same chamber and multilayer. Neighbors include left/right and
the staggered tubes above/below, using physical centers from the loaded geometry
(including `.geo` files). All neighboring groups are retained; repeated hits in
one tube do not count as neighbors. The decision uses the complete event, before
software time cuts or track fitting.

After isolation removal, the writer reapplies the same enabled **Triggerless
Settings (MiniDAQ)** tube cuts for that chamber: minimum distinct tubes/event,
distinct tubes/every configured ML, distinct tubes/every configured layer, and
hit layers/every configured ML. All enabled cuts must pass. Duplicate hits and
channel aliases count as one tube; configured layers/MLs with no survivors count
as zero. As in firmware, an event must retain at least one mapped tube even when
all four cuts are disabled. Failing events, including their header, triggers and
trailer, are omitted from both DAT and live decoding. Event IDs are not renumbered.
The geometry and filter settings are snapshotted at capture start.

Filtering runs in the native capture writer, and the live decoder receives the
same filtered stream as the saved DAT. Event IDs, trigger words and word order
are preserved for passing events; their trailer hit counts are updated.
Unmapped hits are kept in passing events but do not contribute to tube cuts.
Damaged, aborted, packet-loss-affected or incomplete events
are saved unchanged. **Live Status → Capture and Throughput** shows isolated hits
removed, events filtered (examined), events rejected after isolation, and
damaged/incomplete events kept, without periodic
log messages. These totals reset at the start of each capture or replay.
The run's `_neighbors.txt` file records the geometry and tube cuts used for the
decision. The selection is saved between sessions and locked during capture;
triggered and noise profiles always save their original stream. DAT replay reads
the file as recorded. This option does not change FPGA firmware or Ethernet traffic.

**Display min hits** only controls which decoded events enter the Geometry
event-display buffer. It does not change the firmware `hit_threshold`, remove
events from spectra, or remove data from the `.dat` file. In triggerless mode,
an external trigger can also commit the current hardware event below the
configured `hit_threshold`, so a valid event can contain fewer hits than that
threshold.

## Triggerless Geometry Assignment

Current `master` supports at most two logical chambers, shown as Geometry 0 and
Geometry 1. A chamber is a firmware event-assembly group and does not have to
match the physical CSM number. Each chamber has its own triggerless event
builder, event sequence, trigger FIFO, and readout FIFO; both chambers share
the same RGMII output.

Each Geometry tab contains these subtabs in order:

1. **Geometry display**
2. **Settings**
3. **Event hit count**

TDC assignment is at the top of **Settings**, with the geometry fields arranged
in three columns below it. Geometry changes are applied automatically; there is
no separate Apply button. A TDC can be assigned to only one geometry.

When **Start DAQ** is pressed in triggerless mode, the GUI compares the enabled
Mezz Config TDCs with both Geometry assignments. If the sets differ, the
warning lists enabled-but-unassigned and assigned-but-disabled mezzanines and
offers **Start DAQ Anyway** or **Cancel**. Continuing excludes enabled but
unassigned TDCs from acquisition. The GUI then writes and verifies the
80-bit TDC chamber map in firmware register 61 before enabling the run; that
register can only be changed while the DAQ is stopped.

The **Event hit count** histogram displays hit-count bins 0 through 20 for its
geometry and automatically rescales the event-count axis. Events with more
than 20 hits are included in the total event count but accumulated silently
instead of being drawn as an overflow bin.

Triggerless event IDs contain a chamber bit and a chamber-local sequence:

```text
event_id20 = {chamber_id[0], chamber_sequence[18:0]}
```

The two chambers count independently. The GUI therefore does not report a
repeat or missing event merely because packets switch between chambers; an
event-ID mismatch means that a given event header and trailer disagree.

## Load a Chamber GEO File

In the appropriate **Geometry → Settings** tab, click **Load...** and select a
`.geo` table such as `EML1A05.geo`. Loading applies automatically. That example
imports 336 tubes: 6 layers (3 per multilayer), 56 columns, and 7 mezzanines per
multilayer with 8 columns per mezzanine.

The supported header is:

```text
MZ  MezzCh  locY  locZ  Layer  Tube_y  ML
```

`MZ` becomes the initial global TDC ID (0–39). `MezzCh` encodes
`100*(MZ+1)+channel`, with channel 0–23; a plain channel number is also accepted.
`Layer` is local to each multilayer; `Layer`, `Tube_y`, and `ML` start at 1.
The GUI uses `locZ` as horizontal x and `locY` as vertical y, in millimetres.
Every channel's wiring and tube centre comes directly from its row, including
differences between ML1 and ML2. Missing channels are left unmapped.

For an imported layout, dimensions and column counts are read-only. Change the
TDC IDs in the assignment grid to match the connected hardware; this preserves
each slot's channel wiring and tube positions. **Save...** writes a GUI `.txt`
configuration containing the full imported map, so it can be reloaded without
the original `.geo` file. Hit decoding, channel labels, NRT=2 multilayer
selection, and the triggerless firmware geometry table all use this map.

The GEO table contains no tube radius, drift limit, or tube length. Imports use
MDT defaults of 14.985 mm radius and 14.6 mm maximum drift distance and retain
the editor's tube length. These values remain editable under **Geometry**.

For regular layouts, **Total layers** and **Layers per ML** now stay in sync:
selecting 6 total layers with 2 multilayers selects 3 layers per ML. The
**Columns / mezz** choices follow the channel count and layers per ML, allowing
8 columns for a 24-channel, 3-layer mezzanine. Use the GEO import for the exact
EML wiring rather than relying on the regular-layout channel pattern.

## Process an Existing DAT File

An additional `offline_decode` program is not required. The GUI reuses its
normal decoder, spectra, Geometry displays, event navigation, and plot-saving
path for recorded files:

1. Select the `.dat` file in **Offline DAT Processing**.
2. Select the chamber's ROOT calibration or a legacy RT coefficient TXT file
   if track fitting is needed (see below).
3. Click **Process DAT**.

Replay reads the acquisition/noise modes from the original `_configuration.txt`
beside the DAT. Without usable capture metadata, it compares event headers and
trailers to distinguish triggered and triggerless framing. If neither identifies
the format (for example, a raw noise stream without metadata), the current mode
selection is used; choose the recording's profile in that case. The selected
decoder mode and its source are printed in the log. The DAT itself has no
self-describing format header.

Replay reports and plots go into a new `replays/<timestamp>/` folder beside the
DAT, preserving the original capture metadata, diagnostics, plots and duration.
Replay does not start hardware, change hardware mode, or modify the chamber map.
**Stop DAQ** also stops an active replay.

## RT Calibration and Multilayers

On **Geometry N → Settings → RT Calibration**, select the
chamber's `.root` file and leave **NRT** on **Auto**, or select **2 (ML1 / ML2)**.
Click **Apply RT** to load it for this geometry. Capture and replay preserve
the applied assignments. Stop an active capture or replay before changing RT.
The loaded filename, actual NRT, and time ranges appear below the controls.

Catalogue ROOT files contain ten Chebyshev coefficients in each of the vectors
`RTParam0` (ML1) and `RTParam1` (ML2). With NRT=2, the fitter, drift circles, and
fit residuals select the curve using the hit layer and the loaded geometry's
`MAX_TDC_LAYER`. Load the matching chamber geometry too: MDT and sMDT tube
radii, layer counts, and spacings differ. Each Geometry tab has an independent RT assignment.

For framed **Triggerless** capture and DAT replay, both TDC spectra use
**Fit data only**, checked by default. This plots `t_corr_ns - fitted T0`,
with a separate fitted T0 for each chamber-event, using only accepted track
fits and their retained hits. This view requires an RT calibration and the
C++ track fitter, and its range follows the loaded RT calibration.
Uncheck the box to include all hits from every decoded chamber-event, without
the software quality or fit-inlier cuts. Events with a fit use its fitted T0.
Events without a fit use the earliest raw hit after 17-bit rollover correction
as T0; time slew correction still applies. Both views use the same fixed range
and bin width. In the unchecked view, `entry` includes underflow and overflow
hits; histogram bars, mean, and standard deviation use only in-range hits.
Both views accumulate throughout capture/replay,
so changing the checkbox also switches the data already collected.
Triggered spectra continue to use `hit_ledge - trigger_ledge`.

These ROOT vectors do **not** include physical time limits. Leave **Catalogue
times** checked and keep the matching `<chamber>_ML1.txt` and
`<chamber>_ML2.txt` beside the ROOT file. The GUI reads their first and last times
to normalize time to [-1, 1]; coefficients always come from ROOT. For a standalone
ROOT file, uncheck that option to show the manual timing fields and enter the
calibrated Tmin/Tmax in ns for each multilayer. Missing tables or invalid ranges
are reported without replacing the previous calibration. Catalogue source tables
cannot be selected as coefficient TXT files.

Legacy one-coefficient-per-line TXT files use NRT=1 and default to 0–200 ns.
NRT=1 shares the first curve across both multilayers. File, NRT, and timing
choices are saved per geometry in `capture_settings.ini`. Run configuration
snapshots record each chamber’s RT file, coefficients and time ranges. ROOT reading uses
[Uproot](https://uproot.readthedocs.io/en/latest/basic.html), included in
`requirements.txt`; PyROOT is not required. Re-run `source ./install_native.sh`
after updating to install that dependency and rebuild the C++ fitter for NRT=2.

## Runtime Verification

When live capture starts successfully, the GUI output log reports:

```text
Native pcap initialized on <interface>
```

The **Ethernet Capture** tab shows **Live Status**, including the current run,
chamber names, save folder, capture throughput, and decoder/non-empty-event counts.
**Status / Diagnostics** contains the FPGA triggerless diagnostics. These displays
continue updating during capture when another tab is selected.

**Capture Controls** includes an optional maximum number of saved event trailers
(default 10,000,000) and **CSM & Mezz status record** (default on, every 30 seconds).
Select monitoring targets on the **Monitoring** page before starting a recorded
capture; its CSV is saved in the run folder and stops with that capture. Status
recording is disabled for internal-trigger capture and noise scans. The **High
Voltage** button records an ON/OFF label in the run configuration and summary;
it does not switch a hardware supply. Online Capture Setup retains its existing
controls and acquisition settings.

## Troubleshooting

### `native_decoder_cpp` cannot be imported

Make sure the extension was built with the same Python interpreter used to
launch MiniDAQ:

```bash
.venv/bin/python --version
cd native_decoder
../.venv/bin/python setup.py build_ext --inplace
cd ..
```

If Python was upgraded, remove stale files from `native_decoder/build/` and
old `native_decoder_cpp*.so` files, then rebuild.

Also rebuild after switching between branches that contain different decoder
interfaces. A stale extension can import successfully but still expose an old
constructor or data format.

### `trackfit_cpp` cannot be imported

Reinstall the fitter using the same virtual environment that runs MiniDAQ:

```bash
source .venv/bin/activate
python -m pip install --no-build-isolation -e ./cppfit
```

### `pybind11` or Python headers are missing

Activate the virtual environment and reinstall the Python dependencies:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Also install `python3-devel` on RHEL-family systems or `python3-dev` on
Debian-family systems.

### `pcap.h` is missing or the linker cannot find `-lpcap`

Install `libpcap-devel` on RHEL-family systems or `libpcap-dev` on
Debian-family systems, then rerun:

```bash
make -C native_capture
```

### Live capture reports `Operation not permitted`

Reapply the executable capabilities:

```bash
sudo setcap cap_net_raw,cap_net_admin=eip native_capture/minidaq_capture
sudo setcap cap_net_raw,cap_net_admin=eip native_capture/ethernet_frame_io
getcap native_capture/minidaq_capture
getcap native_capture/ethernet_frame_io
```

### The native capture helper is not built

The GUI expects the executables at exactly
`native_capture/minidaq_capture` and
`native_capture/ethernet_frame_io`. Build them from the `GUI_DAQ` directory:

```bash
make -C native_capture
```

### Packets arrive but the GUI reports no hits

Confirm that the incoming detector frames use source MAC
`02:00:00:c7:05:01` and bytes 12-13 equal `0x0068`. Control traffic with
EtherType `0x88B5` or `0x88B6` is intentionally not sent to the hit decoder.
Also verify that the selected GUI acquisition profile matches the programmed
firmware mode and rebuild `native_decoder_cpp` after changing branches.

### Triggerless chamber-map readback is zero or mismatched

Stop the DAQ and use a bitstream built from the current `master` firmware.
Older bitstreams do not implement the current register 61 mapping/readback.
If the mismatch persists with a current bitstream, inspect the Ethernet
control/readback path before bypassing the GUI check; acquisition is not
started after a failed map verification.

### Process DAT produces packets/words but no events

Select the acquisition profile used when the file was recorded. Triggered,
triggerless framed, noise-raw, and noise-counter streams require different
decoder interpretations.
