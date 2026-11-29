# NegaScan

A local web app for scanning colour negatives, black and white negatives and slides with the
**Canon CanoScan 9000F Mark II** (and other SANE supported film scanners).

It runs a small server on your computer and opens the interface in your browser, so it works the
same on macOS, Linux and Windows browsers. Everything stays on your machine.

![NegaScan with two 35mm strips planned and scanned](docs/screenshot.png)

## What it does

- **Preview** the whole film holder at low resolution, shown inverted (or raw).
- **Plan frames fast**: click the first frame and the last frame of a strip, type how many shots
  it holds, and every frame in between is placed automatically using the fixed spacing between
  shots.
- **Several strips per holder** and **film cut at different points**: add a strip per piece, or
  split a strip at any frame so each piece gets its own spacing.
- **Snap to gaps** aligns the frames with the unexposed gaps visible in the preview. Any frame
  can also be dragged, nudged with the arrow keys, resized, or skipped.
- **Per-frame adjustments** with live preview and histogram: film type (colour negative, B&W
  negative, slide), colour or B&W output, automatic orange mask removal from the film base,
  exposure, brightness, contrast, gamma, black and white points, temperature, tint, saturation,
  sharpening, crop inset, rotation and mirroring. Copy settings to a strip or to all frames.
- **Batch scan and export**: one scanner pass per frame at the chosen resolution (up to
  4800 dpi), 16 or 8 bit, saved as TIFF 16-bit, TIFF 8-bit, JPEG or PNG with the resolution
  stored in the file, plus an optional raw (uninverted) TIFF and a JSON sidecar with all settings.
- **Sessions and layouts**: save the whole job (plan, settings, preview) and reopen it later, or
  save just the frame layout of a holder to reuse on the next roll.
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
| `--port 8765` | Port to listen on |
| `--no-browser` | Do not open a browser window |

The simulator is always listed in the scanner menu, next to any real scanner.

## Workflow

The step bar under the toolbar shows where you are: **1 Preview · 2 Mark frames · 3 Adjust · 4 Export**.

1. **Load the film** in the 9000F Mark II holder, emulsion side down, remove the white document
   mat from the lid, and close it. Pick the **Holder** and **Film** type, name the roll, press
   **Preview**.
2. **Mark frames, one series per strip.** Press **+ Series** (or `A`) and drag a box around the
   first frame of a strip (a click uses the holder's frame size). Then click on each next frame:
   it gets the same size and, with **Keep in line** ticked, stays in the same column (↕) or row
   (↔), so a click only sets its position along the strip. Press **Enter** or **Done** when the
   strip is finished. Nothing is spaced automatically; when you want it, use:
   - **Fill between…**: mark only the first and last frame, give the total number of shots, and
     the frames in between are placed evenly;
   - **Even spacing**: re-space the frames between the first and the last;
   - **Snap to gaps**: line the frames up with the clear film between them.
3. **Fine tune.** Drag a frame to move it (along the strip when locked; Alt+drag moves it freely,
   Shift+drag moves the whole series), drag a corner to resize. Resizing changes only that frame
   unless the series has **Same size** ticked; **Match size in series** applies one frame's size
   to all. Arrow keys nudge, `S` skips a frame, Delete removes it, Cmd/Ctrl+Z undoes.
4. **Orientation per series:** **Top of photos** (▲ ▶ ▼ ◀) says which edge of the frames is the
   top of the pictures, and **Mirror** fixes film loaded the wrong way round. Exports are rotated
   accordingly; a "TOP" bar on every frame shows the setting. The series buttons set all
   frames at once; each frame can then be turned on its own.
5. **Edit each frame** in the full-screen editor (double-click a frame, press `E`, or
   **Edit frame…**): a large picture on the left and every setting of that frame on the right.
   Each frame has its own orientation, mirror, film type, colour or black and white output,
   tone and colour sliders, noise reduction, size, export format and resolution, and file name.
   **Copy settings of this frame** applies chosen groups (orientation, colour, noise, export,
   size) to the series or to all frames. ← and → move between frames.
6. **Noise:** colour noise reduction (on by default) smooths the coloured specks that come from
   the scanner sensor and film grain in smooth areas such as sky, without softening detail;
   **Remove isolated dots** cleans single bright or coloured pixels. Both are scaled to the scan
   resolution, so judge them on the export or on a **Sharper preview**.
7. **Export:** **Export this frame** scans just the selected frame; the **Scan & export** tab
   scans all included frames, this series, or the selected frame. File names can use
   `{roll} {strip} {frame} {n} {label} {dpi} {format} {depth} {film} {color} {width} {height}
   {wmm} {hmm} {date} {time}`. The settings of each image can be saved as a `.json` file in a
   `settings` folder (off by default).

If something looks wrong with a real scanner, **Session → Save diagnostics…** writes a zip to the
Desktop with the scanner report and a sample of the raw data.

Keyboard shortcuts: press `?` in the app.

## Notes on quality

- Scans are captured at 16 bits per channel in linear (uninverted) mode. The inversion happens in
  NegaScan, not in the scanner driver, so you keep full control.
- Colour negatives are converted through optical density: the film base (orange mask) is divided
  out, then each channel gets its own black and white point, which removes the mask and any cast.
- The film base and levels measured on the preview are locked when you press Auto, so the final
  high resolution scans match what you saw. Without Auto, levels are measured per frame.
- The 9000F Mark II resolves roughly 2400 to 3200 dpi of real detail from film. 4800 dpi files
  are much bigger with little gain; 120 film is usually best at 1200 to 2400 dpi.
- Infrared dust removal (FARE) is not available through SANE and is not supported.

## Files

- Output images: `<folder>/<roll>_<strip>-<frame>.tif` (pattern set in **File names**, fields
  `{roll} {strip} {frame} {n} {label} {date}`), plus a `.json` sidecar with the settings used.
- Sessions and layouts: `~/NegaScan/` (change with the `NEGASCAN_HOME` environment variable).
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
