#!/usr/bin/env bash
# Build a self-contained `scanimage` for the Mac app: SANE with only the pixma
# backend (CanoScan 9000F Mark II), libusb and libjpeg linked in statically, so the app
# needs nothing installed on the user's Mac.
#
# Output: build/sane/bin/scanimage and build/sane/etc/sane.d/
# Run on macOS (the GitHub Actions workflow does). Sources are the ones the
# current Homebrew formulae point to.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD="$ROOT/build"
SRC="$BUILD/src"
PREFIX="$BUILD/prefix"
OUT="$BUILD/sane"
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-12.0}"
JOBS="$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"

rm -rf "$SRC" "$PREFIX" "$OUT"
mkdir -p "$SRC/libusb" "$SRC/jpeg" "$SRC/sane" "$PREFIX" "$OUT/bin" "$OUT/etc/sane.d"

url_of() {
  brew info --json=v2 "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["formulae"][0]["urls"]["stable"]["url"])'
}

echo "== libusb"
curl -fsSL "$(url_of libusb)" -o "$SRC/libusb.tar"
tar xf "$SRC/libusb.tar" -C "$SRC/libusb" --strip-components=1
(
  cd "$SRC/libusb"
  ./configure --prefix="$PREFIX" --disable-shared --enable-static --disable-dependency-tracking
  make -j"$JOBS"
  make install
)

echo "== libjpeg (the pixma backend needs it)"
curl -fsSL "$(url_of jpeg)" -o "$SRC/jpeg.tar"
tar xf "$SRC/jpeg.tar" -C "$SRC/jpeg" --strip-components=1
(
  cd "$SRC/jpeg"
  ./configure --prefix="$PREFIX" --disable-shared --enable-static --disable-dependency-tracking
  make -j"$JOBS"
  make install
)

echo "== sane-backends"
curl -fsSL "$(url_of sane-backends)" -o "$SRC/sane.tar"
tar xf "$SRC/sane.tar" -C "$SRC/sane" --strip-components=1
(
  cd "$SRC/sane"
  # The preload table in backend/dll.c stores backend entry points as generic
  # function pointers; recent clang rejects that by default, so relax it.
  # Only our static libusb is visible to pkg-config; Homebrew's libraries are not
  # picked up, so the result depends on system frameworks only.
  export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig"
  export PKG_CONFIG_PATH=""
  ./configure \
    --prefix=/usr/local/negascan-sane \
    --disable-shared --enable-static --enable-preload \
    --with-usb --without-snmp --without-avahi --without-systemd --without-gphoto2 --without-v4l \
    --disable-locking --disable-nls --disable-dependency-tracking \
    BACKENDS="pixma" \
    CPPFLAGS="-I$PREFIX/include" LDFLAGS="-L$PREFIX/lib" \
    CFLAGS="-O2 -Wno-error=incompatible-function-pointer-types -Wno-incompatible-function-pointer-types" \
    LIBS="-framework IOKit -framework CoreFoundation -framework Security -lobjc"
  grep -q '^#define HAVE_LIBUSB 1' include/sane/config.h || { echo "SANE was configured without USB support"; exit 1; }
  make -j"$JOBS" -C lib
  make -j"$JOBS" -C sanei
  make -j"$JOBS" -C backend
  make -j"$JOBS" -C frontend scanimage
  cp frontend/scanimage "$OUT/bin/scanimage"
)
printf '# Backends shipped with NegaScan\npixma\n' > "$OUT/etc/sane.d/dll.conf"
# USB only: the 9000F Mark II has no network port. Turning off pixma's network
# (BJNP) discovery also keeps macOS from asking for Local Network access.
printf '# pixma settings shipped with NegaScan\nnetworking=no\n' > "$OUT/etc/sane.d/pixma.conf"
strip -x "$OUT/bin/scanimage" || true

echo "== check"
otool -L "$OUT/bin/scanimage"
if otool -L "$OUT/bin/scanimage" | tail -n +2 | grep -v -E '^\s*/(usr/lib|System/Library)/'; then
  echo "scanimage links libraries outside the system"; exit 1
fi
SANE_CONFIG_DIR="$OUT/etc/sane.d" "$OUT/bin/scanimage" --version
SANE_CONFIG_DIR="$OUT/etc/sane.d" "$OUT/bin/scanimage" -L || true
echo "scanimage ready: $OUT/bin/scanimage"
