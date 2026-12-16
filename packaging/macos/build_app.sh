#!/usr/bin/env bash
# Bundle NegaScan into NegaScan.app (Python, libraries, web UI and the
# scanimage built by build_sane.sh) and wrap it in a drag-to-install DMG.
# Output: dist/NegaScan.app and dist/NegaScan-mac-arm64.dmg
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
BUILD="$ROOT/build"
DIST="$ROOT/dist"
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-12.0}"
PY="${PYTHON:-python3}"

[ -x "$BUILD/sane/bin/scanimage" ] || { echo "run build_sane.sh first"; exit 1; }
rm -rf "$BUILD/venv" "$BUILD/wheels" "$BUILD/pyinstaller" "$DIST"

"$PY" -m venv "$BUILD/venv"
source "$BUILD/venv/bin/activate"
pip install --upgrade pip wheel
# NumPy publishes a macOS 14+ build and a macOS 11+ build for Apple Silicon;
# take the 11+ one so the app also runs on older systems.
pip download numpy --only-binary=:all: --platform macosx_11_0_arm64 --no-deps -d "$BUILD/wheels"
pip install "$BUILD"/wheels/numpy-*.whl
pip install . "pywebview>=5" "pyinstaller>=6.3"

python packaging/macos/make_icon.py "$BUILD/NegaScan.icns"
VERSION="$(python -c 'import negascan; print(negascan.__version__)')"

pyinstaller --noconfirm --clean --windowed \
  --name NegaScan \
  --icon "$BUILD/NegaScan.icns" \
  --osx-bundle-identifier com.lightthroughthemirror.negascan \
  --workpath "$BUILD/pyinstaller" --distpath "$DIST" --specpath "$BUILD" \
  --add-data "$ROOT/negascan/web:negascan/web" \
  --add-binary "$BUILD/sane/bin/scanimage:sane/bin" \
  --add-data "$BUILD/sane/etc:sane/etc" \
  --collect-submodules uvicorn \
  --collect-all webview \
  --collect-all ImageCaptureCore \
  --collect-all imagecodecs \
  --hidden-import negascan.scanner.ica_helper \
  --exclude-module tkinter \
  "$ROOT/packaging/macos/launcher.py"

APP="$DIST/NegaScan.app"
PLIST="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$PLIST" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string $VERSION" "$PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $VERSION" "$PLIST" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Set :CFBundleVersion $VERSION" "$PLIST"
/usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string $MACOSX_DEPLOYMENT_TARGET" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSHumanReadableCopyright string NegaScan $VERSION" "$PLIST" 2>/dev/null || true

# Ad-hoc signature (no Apple Developer account): required for Apple Silicon.
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

# Report the newest macOS version any bundled binary asks for.
python - "$APP" <<'EOF'
import subprocess, sys, pathlib, re
app = pathlib.Path(sys.argv[1])
worst = (0, 0)
where = ""
for p in app.rglob("*"):
    if not p.is_file() or p.is_symlink():
        continue
    with open(p, "rb") as f:
        magic = f.read(4)
    if magic not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        continue
    out = subprocess.run(["otool", "-l", str(p)], capture_output=True, text=True).stdout
    # Only the deployment target counts: `minos` in LC_BUILD_VERSION, or
    # `version` in the older LC_VERSION_MIN_MACOSX. Other "version" lines
    # (e.g. a linked library's "current version") are not macOS versions.
    cmd = ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("cmd "):
            cmd = line.split()[1]
            continue
        m = None
        if cmd == "LC_BUILD_VERSION":
            m = re.match(r"minos (\d+)\.(\d+)", line)
        elif cmd == "LC_VERSION_MIN_MACOSX":
            m = re.match(r"version (\d+)\.(\d+)", line)
        if m:
            v = (int(m.group(1)), int(m.group(2)))
            if v > worst:
                worst, where = v, str(p.relative_to(app))
print(f"Minimum macOS needed by the bundle: {worst[0]}.{worst[1]} ({where})")
EOF

STAGE="$BUILD/dmg"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "NegaScan" -srcfolder "$STAGE" -ov -format UDZO "$DIST/NegaScan-mac-arm64.dmg"
du -sh "$APP" "$DIST/NegaScan-mac-arm64.dmg"
