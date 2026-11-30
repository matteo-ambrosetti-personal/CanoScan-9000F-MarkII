NegaScan for Mac (Apple Silicon, macOS 12 or newer).

Everything it needs is inside the app, including the scanner driver: no Homebrew, Python or Terminal.

1. Download `NegaScan-mac-arm64.dmg`, open it and drag NegaScan to Applications.
2. Open NegaScan. The first time, macOS says it cannot check the app for malicious software, because it is not signed with a paid Apple Developer account. Click Done, then open System Settings > Privacy & Security, scroll down and click **Open Anyway** next to NegaScan. From then on it opens normally.
3. Switch on the scanner and connect it by USB. If NegaScan does not find it, quit Image Capture and Canon IJ Scan Utility, which can hold on to it.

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
