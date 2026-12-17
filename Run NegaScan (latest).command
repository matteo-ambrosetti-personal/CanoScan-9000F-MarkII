#!/bin/bash
# Runs the latest NegaScan straight from this folder (the source code), with
# Canon's own scanner driver. Double-click it; keep the window open while you
# scan, close it (or press Ctrl+C) to stop NegaScan.
cd "$(dirname "$0")" || exit 1
PY=./.venv/bin/python
LOGDIR="$HOME/NegaScan"
mkdir -p "$LOGDIR"
echo "NegaScan $($PY -c 'import negascan; print(negascan.__version__)') from $(pwd)"
echo "Branch: $(git branch --show-current 2>/dev/null)"
echo
# Canon's driver is reached through PyObjC; install what is missing (once).
if ! $PY -c "import ImageCaptureCore, Foundation, imagecodecs" 2>/dev/null; then
  echo "== Installing the Python parts for Canon's driver (PyObjC, imagecodecs)"
  $PY -m pip install -q pyobjc-core pyobjc-framework-Cocoa pyobjc-framework-ImageCaptureCore imagecodecs
fi
echo "== What Canon's driver offers (saved to $LOGDIR/ica_caps.json)"
$PY -m negascan.scanner.ica_helper caps > "$LOGDIR/ica_caps.json" 2> "$LOGDIR/ica_caps.log"
echo "exit status $?"; cat "$LOGDIR/ica_caps.log"; head -c 600 "$LOGDIR/ica_caps.json"; echo
echo
echo "== Starting NegaScan in your browser (log: $LOGDIR/negascan_run.log)"
echo "   Keep this window open while scanning; Ctrl+C or close it to stop."
$PY -m negascan 2>&1 | tee "$LOGDIR/negascan_run.log"
