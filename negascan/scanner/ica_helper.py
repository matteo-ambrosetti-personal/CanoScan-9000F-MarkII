"""Helper process that drives the scanner through its own macOS driver.

Canon's driver for the CanoScan 9000F Mark II (the "Canon IJScanner4" Image
Capture driver) sets the film exposure itself, as Canon's ScanGear does, so
its film scans are much cleaner than SANE's, which always scan at the
default exposure. Apple's ImageCaptureCore framework is the documented way
for an app to use that driver.

ImageCaptureCore delivers its answers on the main thread's run loop, which in
NegaScan belongs to the window (or the web server). So, like ``scanimage``
for SANE, the scanner is driven from a separate short-lived process:

    python -m negascan.scanner.ica_helper list
    python -m negascan.scanner.ica_helper caps --device NAME
    python -m negascan.scanner.ica_helper scan --device NAME --unit transparency \
        --dpi 2400 --x 10 --y 20 --w 24 --h 36 --depth 16 --color --out DIR

(in the Mac app: ``NegaScan --ica-helper list`` and so on). Results are one
JSON object on stdout; progress goes to stderr as ``Progress: 42.0%`` lines,
like scanimage's; errors go to stderr with exit status 1. SIGINT cancels a
scan (exit status 130). All lengths on the command line are millimetres from
the top-left corner of the functional unit's scan area.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time

STANDARD_DPI = [75, 100, 150, 200, 300, 400, 600, 800, 1200, 1600, 2400, 3200, 4800, 9600]
UNIT_NAMES = {0: "flatbed", 1: "transparency", 2: "negative_transparency", 3: "document_feeder"}
MM_PER_INCH = 25.4


class HelperError(Exception):
    pass


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _objc():
    """Import PyObjC and ImageCaptureCore, and define the delegate classes once."""
    try:
        import objc
        import ImageCaptureCore as icc
        from Foundation import NSURL, NSDate, NSDefaultRunLoopMode, NSMakeRect, NSObject, NSRunLoop
    except ImportError as e:  # pragma: no cover - macOS only
        raise HelperError(
            f"ImageCaptureCore is not available ({e}). It needs macOS and PyObjC: "
            "pip install pyobjc-core pyobjc-framework-Cocoa pyobjc-framework-ImageCaptureCore"
        ) from e

    def protocols(*names):
        out = []
        for n in names:
            try:
                out.append(objc.protocolNamed(n))
            except Exception:  # noqa: BLE001 - informal protocol is enough
                pass
        return out

    browser_protocols = protocols("ICDeviceBrowserDelegate")

    def bool_last(fn):
        # With the formal protocol PyObjC takes each method's exact signature from it (BOOL is
        # 'B' on Apple silicon, 'c' on Intel) and checks ours against it, so give none. Without
        # it, say the last argument is a BOOL ('Z': PyObjC's own code for one).
        return fn if browser_protocols else objc.typedSelector(b"v@:@@Z")(fn)

    class NegaScanBrowserDelegate(NSObject, protocols=browser_protocols):
        def init(self):
            self = objc.super(NegaScanBrowserDelegate, self).init()
            if self is None:
                return None
            self.devices = []
            self.enumerated = False
            return self

        @bool_last
        def deviceBrowser_didAddDevice_moreComing_(self, browser, device, more):
            self.devices.append(device)
            if not more:
                self.enumerated = True

        @bool_last
        def deviceBrowser_didRemoveDevice_moreGoing_(self, browser, device, more):
            self.devices = [d for d in self.devices if d is not device]

        def deviceBrowserDidEnumerateLocalDevices_(self, browser):
            self.enumerated = True

    class NegaScanScannerDelegate(NSObject, protocols=protocols("ICScannerDeviceDelegate")):
        def init(self):
            self = objc.super(NegaScanScannerDelegate, self).init()
            if self is None:
                return None
            self.opened = False
            self.open_error = None
            self.ready = False
            self.selected = False
            self.select_error = None
            self.urls = []
            self.done = False
            self.scan_error = None
            self.removed = False
            self.closed = False
            return self

        # ICDeviceDelegate
        def didRemoveDevice_(self, device):
            self.removed = True

        def device_didOpenSessionWithError_(self, device, error):
            self.opened = True
            self.open_error = error

        def deviceDidBecomeReady_(self, device):
            self.ready = True

        def device_didCloseSessionWithError_(self, device, error):
            self.closed = True

        def device_didEncounterError_(self, device, error):
            if error is not None:
                _say(f"driver: {error.localizedDescription()}")

        def device_didReceiveStatusInformation_(self, device, status):
            try:
                msg = status.get("ICLocalizedStatusNotificationKey") or status.get("ICStatusNotificationKey")
                if msg:
                    _say(f"status: {msg}")
            except Exception:  # noqa: BLE001 - status is informational
                pass

        # ICScannerDeviceDelegate
        def scannerDeviceDidBecomeAvailable_(self, scanner):
            self.ready = True

        def scannerDevice_didSelectFunctionalUnit_error_(self, scanner, unit, error):
            self.selected = True
            self.select_error = error

        def scannerDevice_didScanToURL_(self, scanner, url):
            self.urls.append(url)

        def scannerDevice_didScanToURL_data_(self, scanner, url, data):
            self.urls.append(url)

        def scannerDevice_didCompleteOverviewScanWithError_(self, scanner, error):
            pass

        def scannerDevice_didCompleteScanWithError_(self, scanner, error):
            self.done = True
            self.scan_error = error

    ns = dict(objc=objc, icc=icc, NSURL=NSURL, NSDate=NSDate, NSDefaultRunLoopMode=NSDefaultRunLoopMode,
              NSMakeRect=NSMakeRect, NSRunLoop=NSRunLoop, BrowserDelegate=NegaScanBrowserDelegate,
              ScannerDelegate=NegaScanScannerDelegate)
    return ns


class Session:
    """One scanner, opened through ImageCaptureCore, on this process's main thread."""

    def __init__(self, device_name: str | None, timeout: float = 30.0):
        self.ns = _objc()
        self.cancel_requested = False
        self.device_name = device_name
        self.timeout = timeout
        self.browser = None
        self.device = None
        self.delegate = None

    # -- run loop ---------------------------------------------------------
    def spin(self, done, timeout: float, what: str, tick=None) -> None:
        ns = self.ns
        end = time.time() + timeout
        loop = ns["NSRunLoop"].currentRunLoop()
        while not done():
            loop.runMode_beforeDate_(ns["NSDefaultRunLoopMode"], ns["NSDate"].dateWithTimeIntervalSinceNow_(0.1))
            if tick:
                tick()
            elif self.cancel_requested:
                raise KeyboardInterrupt
            if time.time() > end:
                raise HelperError(f"the scanner did not answer in time ({what})")

    # -- devices ----------------------------------------------------------
    def browse(self, seconds: float = 6.0) -> list:
        ns, icc = self.ns, self.ns["icc"]
        self.browser = icc.ICDeviceBrowser.alloc().init()
        bd = ns["BrowserDelegate"].alloc().init()
        self._browser_delegate = bd  # keep a strong reference
        self.browser.setDelegate_(bd)
        mask = icc.ICDeviceTypeMaskScanner | icc.ICDeviceLocationTypeMaskLocal
        self.browser.setBrowsedDeviceTypeMask_(mask)
        self.browser.start()
        end = time.time() + seconds
        loop = ns["NSRunLoop"].currentRunLoop()
        # Wait until the local devices are listed, then a moment for late ones.
        while time.time() < end and not (bd.enumerated and bd.devices):
            loop.runMode_beforeDate_(ns["NSDefaultRunLoopMode"], ns["NSDate"].dateWithTimeIntervalSinceNow_(0.1))
        settle = time.time() + 0.5
        while time.time() < min(end, settle):
            loop.runMode_beforeDate_(ns["NSDefaultRunLoopMode"], ns["NSDate"].dateWithTimeIntervalSinceNow_(0.1))
        found = [d for d in bd.devices if _is_scanner(icc, d)]
        if not found and self._ask_control_permission():
            end = time.time() + seconds
            while time.time() < end and not bd.devices:
                loop.runMode_beforeDate_(ns["NSDefaultRunLoopMode"], ns["NSDate"].dateWithTimeIntervalSinceNow_(0.1))
            found = [d for d in bd.devices if _is_scanner(icc, d)]
        return found

    def _ask_control_permission(self) -> bool:
        """Newer macOS versions may want the user's permission to control devices: ask once, if so."""
        b = self.browser
        try:
            if not b.respondsToSelector_("requestControlAuthorizationWithCompletion:"):
                return False
            if str(b.controlAuthorizationStatus()) in ("ICAuthorizationStatusAuthorized", "authorized"):
                return False
        except Exception:  # noqa: BLE001
            return False
        answered = []
        b.requestControlAuthorizationWithCompletion_(lambda status: answered.append(str(status)))
        try:
            self.spin(lambda: bool(answered), 120.0, "permission to use the scanner")
        except HelperError:
            return False
        _say(f"device control permission: {answered[0]}")
        return answered[0] in ("ICAuthorizationStatusAuthorized", "authorized")

    def open(self) -> None:
        devices = self.browse()
        if not devices:
            raise HelperError("no scanner found through macOS Image Capture (is it switched on and connected?)")
        dev = None
        if self.device_name:
            dev = next((d for d in devices if str(d.name()) == self.device_name), None)
            if dev is None:
                names = ", ".join(str(d.name()) for d in devices)
                raise HelperError(f"scanner '{self.device_name}' not found (found: {names})")
        else:
            dev = devices[0]
        self.device = dev
        self.delegate = self.ns["ScannerDelegate"].alloc().init()
        dev.setDelegate_(self.delegate)
        dev.requestOpenSession()
        self.spin(lambda: self.delegate.opened or self.delegate.removed, self.timeout, "opening the scanner")
        if self.delegate.open_error is not None:
            raise HelperError(f"could not open the scanner: {self.delegate.open_error.localizedDescription()}")
        # Some drivers report readiness separately; give it a moment, but don't insist.
        try:
            self.spin(lambda: self.delegate.ready, 5.0, "scanner ready")
        except HelperError:
            pass

    def close(self) -> None:
        if self.device is not None:
            try:
                self.device.requestCloseSession()
                self.spin(lambda: self.delegate.closed, 5.0, "closing the scanner")
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
        if self.browser is not None:
            try:
                self.browser.stop()
            except Exception:  # noqa: BLE001
                pass

    # -- functional units -------------------------------------------------
    def unit_types(self) -> list[int]:
        return [int(t) for t in (self.device.availableFunctionalUnitTypes() or [])]

    def select(self, unit_type: int):
        cur = self.device.selectedFunctionalUnit()
        if cur is not None and int(cur.type()) == unit_type:
            return cur
        self.delegate.selected = False
        self.delegate.select_error = None
        self.device.requestSelectFunctionalUnit_(unit_type)
        self.spin(lambda: self.delegate.selected, self.timeout, "selecting the film or flatbed unit")
        if self.delegate.select_error is not None:
            raise HelperError(f"could not select {UNIT_NAMES.get(unit_type, unit_type)}: "
                              f"{self.delegate.select_error.localizedDescription()}")
        fu = self.device.selectedFunctionalUnit()
        if fu is None or int(fu.type()) != unit_type:
            raise HelperError(f"the driver did not switch to {UNIT_NAMES.get(unit_type, unit_type)}")
        return fu

    def describe_unit(self, fu) -> dict:
        icc = self.ns["icc"]
        fu.setMeasurementUnit_(icc.ICScannerMeasurementUnitInches)
        try:
            size = fu.physicalSize()
            w_mm, h_mm = float(size.width) * MM_PER_INCH, float(size.height) * MM_PER_INCH
        except Exception:  # noqa: BLE001 - a document feeder has no fixed size
            w_mm = h_mm = 0.0
        res = fu.supportedResolutions()
        pref = fu.preferredResolutions()
        depths = fu.supportedBitDepths()
        native = int(fu.nativeXResolution() or 0)
        top = max([d for d in STANDARD_DPI if _contains(res, d)] + [native, 0])
        return {
            "type": int(fu.type()),
            "name": UNIT_NAMES.get(int(fu.type()), str(fu.type())),
            "width_mm": round(w_mm, 3),
            "height_mm": round(h_mm, 3),
            "resolutions": [d for d in STANDARD_DPI if _contains(res, d)],
            "preferred_resolutions": _indexes(pref, 64),
            "min_resolution": _first(res),
            "max_resolution": top,
            "native_resolution": native,
            "bit_depths": [b for b in (1, 8, 16) if _contains(depths, b)],
            "features": [_feature(f) for f in (fu.vendorFeatures() or [])],
        }

    # -- scanning ---------------------------------------------------------
    def scan(self, unit_type: int, dpi: int, x_mm: float, y_mm: float, w_mm: float, h_mm: float,
             depth: int, color: bool, out_dir: str, name: str, features: dict[str, str]) -> str:
        icc, ns = self.ns["icc"], self.ns
        fu = self.select(unit_type)
        fu.setMeasurementUnit_(icc.ICScannerMeasurementUnitInches)
        size = fu.physicalSize()
        pw, ph = float(size.width) * MM_PER_INCH, float(size.height) * MM_PER_INCH
        x0, y0 = max(0.0, min(x_mm, pw)), max(0.0, min(y_mm, ph))
        x1, y1 = max(x0, min(x_mm + w_mm, pw)), max(y0, min(y_mm + h_mm, ph))
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            raise HelperError("the scan area is outside the scanner's area")
        if os.environ.get("NEGASCAN_ICA_ORIGIN", "top-left") == "bottom-left":
            y0, y1 = ph - y1, ph - y0
        fu.setPixelDataType_(icc.ICScannerPixelDataTypeRGB if color else icc.ICScannerPixelDataTypeGray)
        fu.setBitDepth_(icc.ICScannerBitDepth16Bits if depth >= 16 else icc.ICScannerBitDepth8Bits)
        fu.setResolution_(int(dpi))
        fu.setScanArea_(ns["NSMakeRect"](x0 / MM_PER_INCH, y0 / MM_PER_INCH, (x1 - x0) / MM_PER_INCH,
                                         (y1 - y0) / MM_PER_INCH))
        _apply_features(fu, features)
        dev = self.device
        dev.setTransferMode_(icc.ICScannerTransferModeFileBased)
        dev.setDownloadsDirectory_(ns["NSURL"].fileURLWithPath_(out_dir))
        dev.setDocumentName_(name)
        dev.setDocumentUTI_("public.tiff")
        self.delegate.done = False
        self.delegate.scan_error = None
        self.delegate.urls = []
        dev.requestScan()
        last = [-1.0, 0.0]
        cancel_sent = [False]

        def tick():
            if self.cancel_requested and not cancel_sent[0]:
                cancel_sent[0] = True
                _say("cancelling")
                dev.cancelScan()
            try:
                p = float(fu.scanProgressPercentDone())
            except Exception:  # noqa: BLE001
                return
            now = time.time()
            if p != last[0] and now - last[1] > 0.3:
                last[0], last[1] = p, now
                _say(f"Progress: {p:.1f}%")

        # A 9600 dpi strip can take a long time: no overall limit, only while nothing happens.
        self.spin(lambda: self.delegate.done or self.delegate.removed, 6 * 3600, "scanning", tick)
        if self.delegate.removed:
            raise HelperError("the scanner was disconnected during the scan")
        if self.cancel_requested:
            raise KeyboardInterrupt
        if self.delegate.scan_error is not None:
            raise HelperError(f"scan failed: {self.delegate.scan_error.localizedDescription()}")
        # The file can arrive just after the completion callback.
        try:
            self.spin(lambda: bool(self.delegate.urls), 10.0, "receiving the scanned file")
        except HelperError:
            found = _newest_tiff(out_dir)
            if found:
                return found
            raise
        return str(self.delegate.urls[-1].path())


def _is_scanner(icc, device) -> bool:
    try:
        return bool(int(device.type()) & int(icc.ICDeviceTypeMaskScanner))
    except Exception:  # noqa: BLE001
        return True


def _contains(ixset, n: int) -> bool:
    try:
        return bool(ixset is not None and ixset.containsIndex_(n))
    except Exception:  # noqa: BLE001
        return False


def _first(ixset) -> int | None:
    try:
        v = int(ixset.firstIndex())
        return None if v >= 2**62 else v
    except Exception:  # noqa: BLE001
        return None


def _indexes(ixset, limit: int) -> list[int]:
    out: list[int] = []
    try:
        v = int(ixset.firstIndex())
        while v < 2**62 and len(out) < limit:
            out.append(v)
            v = int(ixset.indexGreaterThanIndex_(v))
    except Exception:  # noqa: BLE001
        pass
    return out


def _feature(f) -> dict:
    d = {"internal": str(f.internalName() or ""), "name": str(f.humanReadableName() or ""), "type": int(f.type())}
    try:
        if d["type"] == 0:  # enumeration
            d["values"] = [str(v) for v in (f.values() or [])]
            d["labels"] = [str(v) for v in (f.menuItemLabels() or [])]
            d["current"] = str(f.currentValue())
        elif d["type"] == 2:  # boolean
            d["value"] = bool(f.value())
        elif d["type"] == 1:  # range
            d["min"], d["max"], d["current"] = float(f.minValue()), float(f.maxValue()), float(f.currentValue())
    except Exception:  # noqa: BLE001 - informational
        pass
    return d


_SHARPEN_WORDS = ("unsharp", "usm", "sharp", "definizione", "schärf", "nettet")


def _apply_features(fu, wanted: dict[str, str]) -> None:
    """NegaScan wants the plain scan: no sharpening, no automatic image correction.

    Features are matched by their internal name (or, failing that, by the
    name shown in Image Capture); ``wanted`` overrides these defaults.
    """
    for f in fu.vendorFeatures() or []:
        try:
            key = str(f.internalName() or "")
            shown = str(f.humanReadableName() or "")
            low = (key + " " + shown).lower()
            t = int(f.type())
            override = wanted.get(key) if key in wanted else wanted.get(shown)
            if t == 2:  # boolean
                if override is not None:
                    f.setValue_(override.lower() in ("1", "true", "yes", "on"))
                elif any(w in low for w in _SHARPEN_WORDS):
                    f.setValue_(False)
            elif t == 0 and override is not None:  # enumeration
                labels = [str(v) for v in (f.menuItemLabels() or [])]
                values = list(f.values() or [])
                if override in labels:
                    f.setCurrentValue_(values[labels.index(override)])
                else:
                    match = next((v for v in values if str(v) == override), None)
                    if match is not None:
                        f.setCurrentValue_(match)
            elif t == 1 and override is not None:  # range
                f.setCurrentValue_(float(override))
        except Exception as e:  # noqa: BLE001 - never fail a scan over a vendor option
            _say(f"could not set driver option: {e}")


def _newest_tiff(d: str) -> str | None:
    try:
        files = [os.path.join(d, n) for n in os.listdir(d) if n.lower().endswith((".tif", ".tiff"))]
    except OSError:
        return None
    return max(files, key=os.path.getmtime) if files else None


def _unit_type(name: str, available: list[int]) -> int:
    name = name.lower()
    if name.startswith("flat"):
        return 0
    if name.startswith("neg"):
        return 2
    # Film: the positive transparency unit gives the plain (not inverted) film,
    # which NegaScan inverts itself. Fall back to the negative unit if needed.
    for t in (1, 2):
        if t in available:
            return t
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="negascan-ica-helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("caps")
    c.add_argument("--device")
    s = sub.add_parser("scan")
    s.add_argument("--device")
    s.add_argument("--unit", default="transparency")
    s.add_argument("--dpi", type=int, required=True)
    for k in ("x", "y", "w", "h"):
        s.add_argument(f"--{k}", type=float, required=True)
    s.add_argument("--depth", type=int, default=16)
    s.add_argument("--color", action="store_true")
    s.add_argument("--out", required=True, help="folder for the scanned file")
    s.add_argument("--name", default="negascan-scan")
    s.add_argument("--feature", action="append", default=[], help="driver option NAME=VALUE")
    args = ap.parse_args(argv)

    session = None
    interrupted = [False]

    def on_sigint(signum, frame):
        interrupted[0] = True
        if session is not None:
            session.cancel_requested = True

    signal.signal(signal.SIGINT, on_sigint)
    signal.signal(signal.SIGTERM, on_sigint)
    try:
        if args.cmd == "list":
            session = Session(None)
            devs = session.browse()
            out = [{"name": str(d.name()), "uuid": str(d.UUIDString() or ""),
                    "transport": str(d.transportType() or "")} for d in devs]
            print(json.dumps({"devices": out}), flush=True)
            return 0
        session = Session(args.device)
        session.open()
        if args.cmd == "caps":
            units = []
            for t in session.unit_types():
                fu = session.select(t)
                units.append(session.describe_unit(fu))
            print(json.dumps({"device": str(session.device.name()), "units": units}), flush=True)
            return 0
        features = {}
        for kv in args.feature:
            k, _, v = kv.partition("=")
            features[k] = v
        path = session.scan(_unit_type(args.unit, session.unit_types()), args.dpi, args.x, args.y, args.w, args.h,
                            args.depth, args.color, args.out, args.name, features)
        print(json.dumps({"file": path}), flush=True)
        return 0
    except KeyboardInterrupt:
        _say("cancelled")
        return 130
    except HelperError as e:
        _say(f"error: {e}")
        return 130 if interrupted[0] else 1
    finally:
        if session is not None:
            session.close()


if __name__ == "__main__":
    sys.exit(main())
