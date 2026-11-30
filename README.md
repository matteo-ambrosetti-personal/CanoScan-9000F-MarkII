# NegaScan

A local web app for scanning colour negatives, black and white negatives and slides with the
**Canon CanoScan 9000F Mark II** (and other SANE supported film scanners).

It runs a small server on your computer and opens the interface in your browser, so it works the
same on macOS, Linux and Windows browsers. Everything stays on your machine.

![NegaScan Select page: a turned preview with three segments of frames, one row per frame](docs/screenshot.png)

## What it does

The app has four pages, one per step, each with its own settings: **Preview · Select · Adjust ·
Export**.

- **Preview** the film holder at low resolution, shown inverted (or raw). NegaScan remembers,
  per holder, the **useful area** where film can be (Suggest finds it for you), so later
  previews are cropped and quicker, and the **view rotation**, so strips can run across the
  screen.
- **Select frames** in one of three modes: **one at a time** (draw the first frame, click each
  next one: same size, kept in line), **first and last** (draw the first, click the last, type
  how many shots: the frames in between are placed evenly), or **free** (draw every frame).
  Frames are organised as **Roll → Segment → Frame**, one row per frame, each with its own
  number, orientation, width, height and position (typed or dragged).
- **Adjust** one frame at a time on a large picture: rescan it at any resolution up to the
  scanner's maximum (with 1, 2 or 4 averaged passes) to judge detail and noise, then set film
  type, colour or B&W output, exposure, brightness, contrast, shadows, highlights, gamma, black
  and white points, temperature, tint, saturation, sharpening, colour noise reduction,
  smoothing and dot removal. Everything is applied to the full-resolution scan on export.
- **Quality presets** (Low, Medium, High, Extra, Max, Ultra, up to 9600 dpi and 48-bit colour) set the preview, rescan, scan and saved
  resolutions, the number of passes and the file format; every value is shown and editable,
  with the pixel size, file size, scan time and the print size each setting supports.
- **Export** all ticked frames, the selected frame, or **compare qualities** (the same frame at
  several presets, side by side). A table with one row per frame lets you change quality,
  resolution, format and file name per frame.
- **Cleaner scans**: oversampling and multi-pass averaging in linear raw, an optional
  **calibration** that removes the scanner's fixed column pattern, and a **Noise check** that
  tells random sensor noise, column streaks and lamp banding apart and says what to do.
- **Sessions and layouts**: save the whole job (frames, settings, preview) and reopen it later,
  or save just the frame layout of a holder to reuse on the next roll. Export settings, the
  holder and the film type are remembered between launches.
- A built-in **scanner simulator** so you can try everything without the scanner attached.

## Install the Mac app (Apple Silicon)

Download **NegaScan-mac-arm64.dmg** from the
[latest release](https://github.com/matteo-ambrosetti-personal/CanoScan-9000F-MarkII/releases/latest),
open it and drag NegaScan to Applications. Everything is inside the app, including the scanner
driver, so there is nothing else to install.

The app is not signed with a paid Apple Developer account, so the first time you open it macOS
blocks it: click Done, then in System Settings > Privacy & Security click **Open Anyway** next to
NegaScan. After that it opens normally.

The app is built by `.github/workflows/macos-app.yml` with the scripts in `packaging/macos/`
(a SANE `scanimage` with only the pixma backend and static libusb, bundled with PyInstaller and
shown in a native window via pywebview).

## Run from source (macOS, Linux)

1. Install [Homebrew](https://brew.sh) if you do not have it, then SANE (the scanner driver layer,
   which includes the `pixma` driver for the 9000F Mark II) and Python:

   ```bash
   brew install sane-backends python
   ```

2. Connect and switch on the scanner, then check SANE can see it:

   ```bash
   scanimage -L
   ```

   You should see a line like `device 'pixma:04A9190D' is a CANON CanoScan 9000F Mark II`.
   If nothing is listed, quit **Image Capture**, **Preview** and **Canon IJ Scan Utility** (they
   can hold the scanner), unplug and replug the USB cable and try again.

3. Install NegaScan from this folder (a virtual environment keeps it separate from other Python
   software):

   ```bash
   python3 -m venv .venv
   ```

   ```bash
   source .venv/bin/activate
   ```

   ```bash
   pip install -e .
   ```

4. Check the setup. This prints the scanner's sources, modes and resolutions as SANE reports them:

   ```bash
   negascan doctor
   ```

### Linux

Install `sane-utils` (Debian/Ubuntu: `sudo apt install sane-utils`), then follow steps 2 to 4.

### Windows

The Windows driver for this scanner is TWAIN, which NegaScan does not support yet. You can run the
app with the simulator, or use SANE inside WSL with the scanner passed through with `usbipd`.

## Run

```bash
negascan
```

Your browser opens at <http://127.0.0.1:8765/>. Stop the server with Ctrl+C.

Useful options:

| Option | Meaning |
| --- | --- |
| `--backend mock` | Only the simulator (no scanner needed) |
| `--mock-holder 35mm\|120\|slides` | Which holder the simulator shows |
| `--mock-max-dpi 4800` | Highest film resolution the simulator offers (default 9600) |
| `--port 8765` | Port to listen on |
| `--no-browser` | Do not open a browser window |

The simulator is always listed in the scanner menu, next to any real scanner.

## Workflow

The step tabs under the toolbar show where you are: **1 Preview · 2 Select · 3 Adjust · 4 Export**.
Each page shows only its own settings, and you can go back to any page at any time.

### 1. Preview

1. **Load the film** in the 9000F Mark II holder, emulsion side down, remove the white document
   mat from the lid, and close it.
2. Pick the **Holder**, the **Film** type and a **Quality** preset, then press **Preview**.
3. **Useful area** (once per holder): press **Suggest** to find the part of the holder where
   film can be, or **Draw** it yourself. With **Only the useful area** ticked, the next previews
   scan only that part. **Forget** goes back to the whole holder.
4. **View**: ⟲ and ⟳ turn the preview so strips run across the screen. This only turns the
   view; the orientation of the pictures is set per frame. Both settings are remembered for
   the holder.
5. **Calibration** (optional, recommended once): see [Noise and calibration](#noise-and-calibration).

### 2. Select

1. Type the **roll** number (one roll per session).
2. Choose **how to select**:
   - **One at a time**: drag a box around the first frame, then click on each next frame. It
     gets the same size and, with **Keep in line** ticked, stays in the same column or row.
   - **First and last**: drag a box around the first frame, click on the last one, and type how
     many shots there are. The frames in between are placed evenly. The next frame starts a new
     segment.
   - **Free**: drag a box around every frame, at any size.
3. Press **Start selecting** (`A`), mark the frames, then **Done** (Enter). **New segment** starts
   the next piece of film; segments are numbered, and frames carry their roll, segment and frame
   number (`R01-S2-F05`). The frame number can be changed (for example `12A`).
4. Each frame row has: include, number, orientation (⟲ ⟳, the arrow shows where the top of the
   picture is), **Adjust**, remove, and **W, H, X, Y** in mm. Drag a frame to move it (along the
   strip when locked; Alt+drag moves it freely, Shift+drag moves the whole segment) and drag a
   corner to resize it.
5. Segment tools: **Keep in line**, **Same size**, **Mirror**, **Top of all pictures**,
   **+ Frames**, **Fill between…**, **Even spacing** and **Snap to gaps** (lines frames up with
   the clear film between them).

### 3. Adjust

One frame at a time: pick it in the list or with ◀ ▶ (← →).

- **Rescan** the frame at any resolution up to the scanner's maximum, with 1, 2 or 4 passes, to
  see real detail and noise. The rescan is used for this page only; the export scans again with
  the export settings.
- **Film & colour**: film type, colour or B&W, **Auto** levels from the film base, and sliders for
  exposure, brightness, contrast, shadows, highlights, gamma, black and white points,
  temperature, tint, saturation, sharpening and crop inset.
- **Noise**: colour noise reduction (on by default), smoothing, remove isolated dots, and
  **Noise check**.
- **Copy settings** (orientation, colour, noise) to the segment or to all frames.

Everything here is stored with the frame and applied to the full-resolution raw scan on export.

### 4. Export

- **Quality** preset and its values (preview, rescan, scan at, passes, saved at, format), with an
  estimate of pixel size, file size, scan time and print size.
- **Folder**, **file names** (fields `{roll} {segment} {frame_no} {frame} {n} {label} {dpi}
  {format} {depth} {film} {color} {width} {height} {wmm} {hmm} {quality} {date} {time}`; the
  default is `{roll}_{segment}-{frame_no}`), JPEG quality, raw TIFF, settings files (`.json` in
  a `settings` folder, off by default) and calibration.
- The **frame table** has one row per frame: export or not, quality (Default, a preset, or
  Custom with its own resolution and format), file name, and the status of the last export.
- **Export N frames** exports the ticked frames, **Export selected frame** just one, and
  **Compare qualities…** exports the selected frame once per chosen preset, with the quality in
  the file name.

If something looks wrong with a real scanner, **Session → Save diagnostics…** writes a zip to the
Desktop with the scanner report and a sample of the raw data.

Keyboard shortcuts: press `?` in the app.

## Quality presets

| Preset | Preview | Scan | Passes | Saved | Format | 35mm file | For |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Low | 75 dpi | 600 dpi | 1 | 600 dpi | JPEG 24-bit | 0.3 MB | screens, sharing |
| Medium | 150 dpi | 1200 dpi | 1 | 1200 dpi | TIFF 48-bit | 12 MB | prints up to about 10 × 15 cm |
| High | 150 dpi | 4800 dpi | 1 | 2400 dpi | TIFF 48-bit | 46 MB | all the real detail, low noise |
| Extra | 150 dpi | 4800 dpi | 2 | 4800 dpi | TIFF 48-bit | 185 MB | large, clean archive files |
| Max | 300 dpi | 9600 dpi | 1 | 4800 dpi | TIFF 48-bit | 185 MB | the cleanest 4800 dpi file |
| Ultra | 300 dpi | 9600 dpi | 1 | 9600 dpi | TIFF 48-bit | 740 MB | every pixel the scanner delivers |

File sizes are uncompressed; the TIFFs are saved with lossless compression, so they are
usually somewhat smaller.

**Colour depth.** "48-bit colour" is 16 bits for each of red, green and blue: every scan is
captured that way, and TIFF 48-bit keeps it. JPEG and PNG (and TIFF 24-bit) store 8 bits per
channel. Black and white pictures are saved as 16-bit grey. The Preview page shows what the
scanner offers and what it really delivered on the last scan ("film up to 9600 dpi, 48-bit
colour").

**Resolution.** The film unit goes up to 9600 dpi, the highest resolution the scanner driver
offers for film; if your driver offers less, Max and Ultra are greyed out. The 9000F Mark II
resolves about
[1700 ppi of real detail from film](https://www.filmscanner.info/en/CanonCanoScan9000FMark2.html),
far below 9600, so higher resolutions mostly add grain and sensor noise to the pixels. When the
scan resolution is higher than the saved one, NegaScan **oversamples**: it averages neighbouring
pixels in linear raw before inverting the negative, which halves the random noise at 2× (High,
Max). Passes are aligned to a fraction of a pixel and averaged (Extra). The driver has special
handling for 9600 dpi film scans, so compare Extra, Max and Ultra on your own film with
**Compare qualities** before committing a roll to 9600.

The Export page shows the print size by pixels, the size the real detail supports, the file
size, the scan time (a guess until NegaScan has timed a scan at that resolution on your
scanner) and the memory a frame needs. A 35mm frame at 9600 dpi is 13606 × 9071 pixels and
needs about 2.5 GB of memory while it is processed. Exports check the free disk space first.

## Noise and calibration

Where the coloured specks in smooth areas (sky) come from, and what NegaScan does about each:

- **Random sensor noise.** Dense parts of a negative pass little light, and inverting the
  negative amplifies their noise, most of all in the blue channel. Fix: oversampling (High, Max),
  more passes (Extra) and colour noise reduction.
- **Fixed column pattern (fine vertical streaks).** Under SANE the film unit's data is
  [raw 16-bit with no gamma table](https://www.rigacci.org/wiki/doku.php/doc/appunti/hardware/canoscan_9000f_mark_ii_negative_film),
  and the driver
  [skips the sensor calibration command for this scanner generation](https://github.com/hippich/sane-backends/blob/master/backend/pixma_mp810.c),
  so differences between sensor columns stay in the image. Canon's and
  [VueScan's](https://www.hamrick.com/vuescan/canon_9000f_mark_ii.html) software calibrate, and
  [9000F users fix streaks the same way](https://community.usa.canon.com/t5/General-Discussion/Light-Streaks-on-Dark-Photos-Scanned-with-Canoscan-9000F-MarkII/m-p/212196).
  Fix: **Calibrate…** on the Preview page.
- **Horizontal banding**: the lamp warming up or flickering. Fix: let the scanner warm up, or
  scan with 2 passes.

**Calibrate…** (Preview page): take the holder out, close the lid, and NegaScan scans a thin
strip of the bare light at each chosen resolution. It stores one gain per sensor column and
applies it to every film scan at that resolution (or the nearest one). Calibrate again if you
move the scanner or after a long time.

**Noise check** (Adjust page) measures the flattest parts of the frame and reports which kind of
noise it has and what to change.

## Notes on quality

- Scans are captured at 16 bits per channel (48-bit colour) in linear (uninverted) mode. The inversion happens in
  NegaScan, not in the scanner driver, so you keep full control.
- Colour negatives are converted through optical density: the film base (orange mask) is divided
  out, then each channel gets its own black and white point, which removes the mask and any cast.
- The film base and levels measured on the preview are locked when you press Auto, so the final
  high resolution scans match what you saw. Without Auto, levels are measured per frame.
- See [Quality presets](#quality-presets) for resolutions: scanning at 4800 dpi and saving at
  2400 (High) keeps all the real detail with less noise; 120 film is usually best at 1200 to
  2400 dpi.
- Infrared dust removal (FARE) is not supported.

## Files

- Output images: `<folder>/<roll>_<segment>-<frame_no>.tif` (pattern set in **File names**),
  optionally with a raw TIFF and a `settings/<name>.json` file with the settings used.
- Sessions, layouts, holder profiles (`holders.json`), remembered settings (`prefs.json`) and
  calibrations (`calibration/`): `~/NegaScan/` (change with the `NEGASCAN_HOME` environment
  variable).
- If `scanimage` is not on your `PATH`, set `NEGASCAN_SCANIMAGE` to its full path.

## Development

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

The server is FastAPI (`negascan/app.py`); image processing is NumPy (`negascan/processing/`);
the scanner is driven through the `scanimage` command (`negascan/scanner/sane_cli.py`); the
interface is plain JavaScript modules with no build step (`negascan/web/`).
