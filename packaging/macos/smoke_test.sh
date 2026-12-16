#!/usr/bin/env bash
# Check the built app: the bundled scanner driver is found, the server starts
# from inside the bundle, a simulated preview and scan work, and the window
# opens. Run after build_app.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$ROOT/dist/NegaScan.app"
BIN="$APP/Contents/MacOS/NegaScan"
OUTDIR="$ROOT/build/smoke"
rm -rf "$OUTDIR"
mkdir -p "$OUTDIR"

echo "== doctor (bundled SANE)"
"$BIN" --doctor | tee "$OUTDIR/doctor.txt"
grep -q "NegaScan.app" "$OUTDIR/doctor.txt" || { echo "doctor did not use the bundled scanimage"; exit 1; }

echo "== Image Capture helper (the scanner's own macOS driver, PyObjC bundled)"
"$BIN" --ica-helper list | tee "$OUTDIR/ica_list.txt"
grep -q '"devices"' "$OUTDIR/ica_list.txt" || { echo "the Image Capture helper did not run"; exit 1; }

echo "== headless server with the simulator"
PORT=8799
"$BIN" --headless --backend mock --port $PORT > "$OUTDIR/server.log" 2>&1 &
PID=$!
trap 'kill $PID 2>/dev/null || true' EXIT
for _ in $(seq 1 60); do
  curl -fs "http://127.0.0.1:$PORT/api/config" >/dev/null && break
  sleep 0.5
done
python3 - "$PORT" "$OUTDIR" <<'EOF'
import json, sys, time, urllib.request
port, outdir = sys.argv[1], sys.argv[2]
base = f"http://127.0.0.1:{port}"

def call(method, path, body=None):
    req = urllib.request.Request(base + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
        return json.loads(data) if r.headers.get("content-type", "").startswith("application/json") else data

def wait(job):
    for _ in range(600):
        j = call("GET", f"/api/jobs/{job['id']}")
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.1)
    raise SystemExit("job timed out")

assert b"NegaScan" in call("GET", "/")
dev = call("GET", "/api/devices")["devices"][0]["id"]
assert wait(call("POST", "/api/preview", {"device": dev, "dpi": 150}))["status"] == "done"
assert len(call("GET", "/api/overview.jpg")) > 10000
rect = {"x": 67.5, "y": 64, "w": 24, "h": 36}
r = call("POST", "/api/render", {"rect": rect, "params": {"rotate": 90}})
assert r["width"] > r["height"]
job = wait(call("POST", "/api/jobs", {"device": dev, "dpi": 600, "output_dir": outdir + "/scans", "roll": "smoke",
                                      "frames": [{"id": "a", "label": "S1-01", "rect": rect, "params": {}}]}))
assert job["status"] == "done", job
print("simulated preview, render and scan OK:", job["items"][0]["files"])
EOF
kill $PID 2>/dev/null || true
trap - EXIT

echo "== window"
"$BIN" --backend mock > "$OUTDIR/window.log" 2>&1 &
PID=$!
sleep 15
if ! kill -0 $PID 2>/dev/null; then
  echo "the app quit by itself:"; cat "$OUTDIR/window.log"; exit 1
fi
screencapture -x "$OUTDIR/window.png" 2>/dev/null || echo "(no screenshot permission on this machine)"
kill $PID 2>/dev/null || true
echo "smoke test passed"
