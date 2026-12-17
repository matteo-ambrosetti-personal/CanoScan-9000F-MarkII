NegaScan for Mac (Apple Silicon, macOS 12 or newer).

Everything it needs is inside the app, including a scanner driver (SANE): no Homebrew, Python or Terminal. With Canon's scanner software installed, it uses Canon's own driver for cleaner film scans.

1. Download `NegaScan-mac-arm64.dmg`, open it and drag NegaScan to Applications.
2. Open NegaScan. The first time, macOS says it cannot check the app for malicious software, because it is not signed with a paid Apple Developer account. Click Done, then open System Settings > Privacy & Security, scroll down and click **Open Anyway** next to NegaScan. From then on it opens normally.
3. Switch on the scanner and connect it by USB. If NegaScan does not find it, quit Image Capture and Canon IJ Scan Utility, which can hold on to it.

## What's new in 0.11

**Canon's driver, with nothing to set up, and Image Capture's look.** Load the film, press Preview, then Export. Checked against Image Capture on the same three B/W frames, same driver, same scanner.

- **No holder setup.** The first preview of the whole film area finds the holder's slits by itself (film is far brighter than the holder's plastic, even where the film is dense) and keeps them; later previews show only the slits.
  - Slits set up by hand on the Calibration page are never replaced.
  - Unticking "Only the film windows" previews the whole area again and refines the slits.
- **Frames found after the preview.** With nothing marked yet, the frames in the slits are marked straight away. The fogged leader after the last picture is no longer taken for a frame.
- **No calibration needed.** Canon's driver calibrates the scanner before every scan. Its own extra calibration option made frames noisier and slower in tests, so it stays off. NegaScan's sensor calibration stays on the Calibration page, for SANE.
- **Tones as Image Capture.** The new default tone, **Natural**, follows the curve of Canon's own driver, measured on the same film.
  - The exported frames match Image Capture's files to within 1% (median), with no adjustment.
  - **Print** (Adjust, Film & colour) is the older, darker curve with more contrast. Frames from earlier sessions keep Print.
- **Exports match the preview.** Canon's driver exposes a single frame differently from a preview of the whole area, and not only by a gain: in density, frame = 0.87 × preview − 0.37. Each frame scan is now brought back to the preview along that line, so levels taken from the preview fit it.
- **Holder plastic no longer darkens a frame.** A frame box drawn a little wider than the film took in the holder's edge, whose density set the white point and made the frame dark and flat. Plastic along the edges is now left out.
- **Levels read the same at any resolution.** They are measured at 150 dpi whatever the scan, so a 4800 dpi scan gets the same black and white points as the preview.
- **High is the recommended quality** (★): a 4800 dpi scan averaged down to 2400 dpi, about 1.6 min per frame. On the same frames it measured, against Image Capture at 2400 dpi:
  - With Sharpen 0: as much fine detail or more (1.0–1.4×), with less noise (0.5–0.9×).
  - With Sharpen 0.3: more fine detail (1.3–1.8×), with about the same noise as Image Capture.
  - With Sharpen 0.8: 1.5–2.5× the fine detail, with more visible grain.
- **Sharpen 0.3 for new frames with Canon's driver** (it was 0.8, picked on softer SANE scans, which keep it). Frames already marked keep their setting; Reset gives the scanner's default.

## What's new in 0.10.1

- **Canon's driver loads again.** With PyObjC 13, NegaScan's connection to Canon's driver was refused before it could look for the scanner (one callback declared its yes/no argument differently from Apple's definition), so NegaScan said "Real scanner unavailable". The callbacks now take their types from Apple's own definition.
- Run from the source folder ("Run NegaScan (latest).command"), NegaScan now finds its own SANE driver (the copy in build/sane, or the one inside an installed NegaScan.app) when Canon's driver isn't there, and the launcher installs the Python parts for Canon's driver if they are missing.

## What's new in 0.10

- **Cleaner film scans with Canon's own driver.** On a Mac where Canon's scanner software is installed, NegaScan now scans through Canon's driver (via macOS Image Capture) instead of SANE. Canon's driver raises the film exposure itself, as ScanGear and VueScan do; SANE always scanned film at the default exposure, which left dense negatives noisy. On the same B/W negative, one pass with Canon's driver has about 40% less pixel-level noise than two SANE passes, close to VueScan. Up to 9600 dpi and 16 bits per channel, as before.
  - The film is still scanned plain (not inverted) and inverted by NegaScan; the driver's tone curve is undone, so everything downstream works on linear data as before.
  - Canon's driver chooses the exposure for each scan, so each frame is brought to the overview's gain before the levels from the overview are applied.
  - Canon's driver measures positions from the corner of the film unit's lit area, so its holder profile is kept apart from SANE's (since 0.11 it is found on the first preview).
  - If Canon's driver finds no scanner, NegaScan falls back to SANE (bundled, as before).

## What's new in 0.9.2

- **File names** default to `R01-F05_2400dpi_9passes_26-12-02-18-30.tif`: roll, frame, saved resolution, passes, and the date and time the file was saved (new field `{datetime}`, yy-mm-dd-hh-mm). Labels drop the segment number: R01-F05. Your earlier name pattern is replaced once by the new default; type your own again if you prefer it.
- **Two rolls in the holder.** Tick "Two rolls in the holder, one per slit" (Preview or Select) when the slits hold different film, say colour in slit 1 and B&W in slit 2. Each slit gets its own roll number, film type and film profile: the preview shows each slit as its own film, frames are found with each slit's film, each roll counts its own frames (R01-F07 beside R2520-F03), and file names use each frame's roll. On the Calibration page, a film profile can be used for slit 1 or slit 2. When new film goes into one slit, NegaScan asks for its roll number (keep it for the next strip of the same roll).
- **Sharper scans** (picked in a blind test on real colour and B&W film):
  - Passes are lined up exactly (to about 0.01 pixel) and moved with a sharp (Lanczos) filter. Before, they could be up to a pixel out, and each was softened when moved, which also made grain look lower than it was.
  - The sensor's red and blue lines see the film a fraction of a pixel away from green (on this scanner red about +0.5 to +0.8 px, blue about −0.3 to −0.4 px at 4800 dpi): every export now measures this on the most detailed parts of the frame and moves red and blue onto green. The figures are in the settings file (channel_offsets_px).
  - New frames get Sharpen 0.8. Frames already marked keep their setting (Adjust, or Copy settings → to all frames).
- **Scanner map** redrawn from photos of the real scanner: it stands with its short side towards you, hinge at the back and buttons at the front; slit 1 is on the right, slit 2 on the left, and the film runs from the hinge end towards you. The arrow mark on the glass (the scanner's origin) is drawn at the back right. Turn/Align settings made for the old drawing are reset.

## What's new in 0.9.1

- **Export, noise removal:**
  - The chart shows the value at every pass, and the table of measured and fitted noise is shown next to it (Hide table to fold it). The chart is drawn at the width it has, so nothing is cut off, and its hover readout works.
  - **Where to look:** click or drag on the small picture of the frame to choose which 3 mm to look at, pass by pass. NegaScan keeps the passes of the latest export on disk while there is room (deleted at the next export or when the app quits), so any spot can be seen after any number of passes, also in the matrix.
  - The matrix has quality rising from left to right and noise removal from bottom to top: the top right cell is the best of both. The contact sheet (_matrix.jpg) is laid out the same way.
  - **Pause** holds the export before the next pass or frame (Resume goes on); **Stop after this frame** finishes and saves the frame being scanned, then stops. Cancel still stops at once.
- **File names:** the fields ({roll}, {frame_no}, {date}, {noise}...) are listed under the File names box with their value for the selected frame; a click puts one where the cursor is, also in a frame's own name.
- **Frame numbers run along the roll.** Segments carry on counting after the one before (S2 starts at F07 after six frames), and each segment can count from either end (Numbers rise ▶ / ◀) or start at a number you type.
- **New film in the holder:** after a preview, if the film in a window looks different from the last preview, NegaScan asks whether you put new strips in (window 1, window 2 or both). The segments taken out keep their numbers (shown under Roll, with how many were saved), and the frames found on the new film carry on from the next number. The same is on the Select page: New film in the holder…

## What's new in 0.9

- **Calibration page** (optional, before Preview): holder setup and sensor calibration moved here from Preview. New: **film profiles**. Scan the film unit, pick an area of pictures, bare glass and the gap between two frames, name it (e.g. Portra 400) and save: NegaScan measures the lamp, the film base (orange mask) and the stock's colour balance. Choose the profile on Adjust, or "Use for this roll", and frames of that stock invert alike.
- **Preview: where is what.** A map of the scanner seen from above, next to your laptop: the holder in the middle of the glass, the slit on screen highlighted, with an arrow from the end shown first on screen (Start) to the other (End). The preview shows matching START/END marks. Move the scanner to where it stands; Align flips the slits if needed.
- **Select:** frames found automatically are no longer linked (each moves and resizes on its own). Width, height and position moved to a small card on the preview for the selected frame. The top of the picture is picked with four arrows.
- **Adjust:** a mini filmstrip of the neighbouring frames in the header; four arrows for the top of the picture.
- **Export:**
  - Noise removal now shows, for each frame, the noise measured after every pass (from the odd against the even passes), a 1/√n fit, the goal and the number of passes the fit says it needs, plus the same 3 mm of the frame at 100% after each pass, with a slider.
  - **Compare matrix…** scans the selected frame once per quality and saves it at each noise removal level as soon as that level would stop: a grid on the page and a contact sheet (_matrix.jpg) of the same film area in every cell.
  - Long explanations are behind ⓘ icons.
- The app always loads its current scripts after an update (no stale copies from the previous version).

## What's new in 0.8

- **Noise removal** (Export page): Off, Light, Medium, Strong, Max or Custom, chosen like the quality. NegaScan scans each frame several times and, after each pass, measures how much random noise is left from how the passes differ; it stops as soon as the noise is below the level's goal (or at the level's most passes). The noise is measured on 2400 ppi pixels of film, so a level gives the same result at any resolution. Film grain stays: it is part of the picture. Each file's status shows the passes used and the noise reached.
- **Compare noise removal…** (Export page): scans the selected frame at one resolution and saves it after 1, 2, 4, 8... passes, as separate files ending in _1pass, _2passes..., with the noise measured for each.
- **Calibration works with the 35mm holder**: holder setup no longer takes the bare glass beside the holder for a film window. That made calibration fail with "brighter than the sensor can measure". Settings saved by older versions are cleaned up automatically: run Holder setup again once.
- **Find frames** works when a strip fills a slit end to end: the clear film between frames was taken for bare glass, so every gap looked like a cut and most frames were lost. Dense film (a bright sky, the fogged leader) is no longer taken for holder plastic, and blank film such as the leader gets no frames.
- **Noise check** no longer mistakes film grain and lamp texture for sensor streaks (it used to suggest calibrating when the noise was random).

## What's new in 0.7.2

- **35mm holder**: only its two film slits are used (a third detected window is dropped). Preview shows the two slits one above the other, without the plastic between them, as large as the screen allows.
- **Select** has a **Show** choice for the 35mm holder: Window 1, Window 2 or Both. One slit at a time fills the screen; picking a frame in the list shows its slit.

## What's new in 0.7.1

- **Stopping a scan no longer breaks the next ones**: NegaScan now stops a scan the way the driver expects and waits for the scanner to finish cancelling. It retries a scan that fails with "Error during device I/O", and an export stops after repeated I/O errors instead of failing every frame.
- **Calibration when the lamp is too bright**: colour channels that the bare lamp clips are left out (and named) instead of failing. **Calibrate from the film…** (Preview page) measures the sensor on the clear film between two frames, with negatives loaded.

## What's new in 0.7

- **Holder setup, once per holder**: with the empty holder in (no film) and the white cover out of the lid, NegaScan finds the holder's film windows (the two slits of the 35mm holder) and calibrates the scanner across them. This fixes calibration: the scanner stops film-unit scans without a holder, and the white cover blocks the light. Previews then scan only the windows.
- **Find frames in the windows** (Select page): frames are placed from the gaps between the pictures, one segment per piece of film.
- **Horizontal by default**: the preview is turned 270°, strips run across the screen, and new frames take the top of the screen as the top of the picture.
- **Adjust**: show 10 or 20% of the film around the frame and drag its edges to fine-tune the crop.
- Collapsible segments on the Select page; the Preview page shows only preview settings and the Export page only export settings.
- Clear messages when no light reaches the glass or the scanner stops a scan.

## What was new in 0.6

- **Six quality presets**: Low, Medium, High, Extra, Max and Ultra. **Max** scans at the full 9600 dpi and averages down to 4800; **Ultra** keeps every pixel at 9600 dpi. Extra is 0.5's Ultra (4800 dpi, two passes); saved sessions and settings move over automatically.
- **48-bit colour, clearly labelled**: TIFF files were already 16 bits per channel; the format is now called "TIFF 48-bit colour", and the app shows what the scanner offers and really delivered ("film up to 9600 dpi, 48-bit colour").
- Presets your scanner driver can't do are greyed out, with the reason.
- **9600 dpi made practical**: processing runs in strips so a 740 MB frame fits in memory, exports check free disk space first, the Export page shows the memory a frame needs, and scan times are learned from your scanner.
- Compare qualities offers all six presets (High, Max and Ultra ticked).

## What was new in 0.5

- Four pages, each with its own settings: **Preview, Select, Adjust, Export**.
- **Preview** remembers, per holder, the useful area (previews are cropped and quicker) and the view rotation (strips can run across the screen).
- **Select** has three modes (one at a time, first and last, free) and one row per frame, organised as Roll → Segment → Frame, with orientation, width, height and position per frame.
- **Adjust** works on one frame: rescan it up to the maximum resolution with 1, 2 or 4 passes, plus shadows and highlights, colour noise reduction, smoothing, dot removal and a **Noise check**.
- **Export** has quality presets (Low, Medium, High, Ultra) with the print size each one supports, a per-frame table (quality, resolution, format, name) and **Compare qualities**.
- Cleaner scans: oversampling and multi-pass averaging, and an optional **Calibrate** step (Preview page) that removes the fine vertical streaks the Mac/Linux driver leaves in film scans.
- Export folder, file names and quality are remembered between launches.
