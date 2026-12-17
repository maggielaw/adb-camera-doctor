#!/usr/bin/env python3
"""Collect Android camera diagnostics over adb into a report folder.

Zero dependencies: Python 3.8+ standard library plus the `adb` binary for
live collection. Built for Android camera HAL / CTS-ITS engineers who keep
re-typing the same getprop / dumpsys / logcat commands when a camera issue
shows up.

What it collects (live mode):
  - device model, Android version, build fingerprint and camera-related
    properties (getprop), plus platform-family clues from public SoC /
    kernel-module naming (labeled as clues, not confirmation)
  - `dumpsys media.camera` output, with a parsed summary (camera IDs,
    facing, HAL/device version, orientation, active clients, stream
    configuration, characteristics fields when the dump states them)
  - camera process inventory (`ps -A`): cameraserver and the vendor HAL
    server process, to distinguish "HAL process absent" from "HAL present
    but requests stalled"
  - recent logcat, a camera lifecycle stage timeline
    (open -> configure -> capture -> flush -> close) rebuilt from
    AOSP-public log tags/patterns, and per-stage failure classification
    that only fires when the pattern evidence is actually in the log
  - a Markdown summary report (report.md) linking the raw files

Public-information boundary: built-in patterns use only AOSP-public tags
and generic HAL3 lifecycle concepts. No vendor-proprietary log tags or
error codes are built in. Vendor-specific rules are user-configurable via
--rules <path> (see rules.example.json); keep your local rules file on
your own machine.

Mock mode (--mock, or --dry-run) runs the same parsing/report pipeline on
bundled synthetic sample files, so the logic is testable without a device.

Examples:
    python3 adb_camera_doctor.py
    python3 adb_camera_doctor.py --serial <device-serial>
    python3 adb_camera_doctor.py --mock
    python3 adb_camera_doctor.py --dumpsys-file my_dump.txt --logcat-file my_log.txt
    python3 adb_camera_doctor.py --rules ~/.config/adb-camera-doctor/rules.local.json

The tool uploads nothing. Reports can contain device identifiers (serial,
build fingerprint); review a report before sharing it.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

__version__ = "0.2.0"

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")

CAMERA_PROP_PREFIXES = ("ro.camera", "persist.vendor.camera",
                        "vendor.camera", "ro.vendor.camera")
DEVICE_PROPS = ("ro.product.model", "ro.product.manufacturer",
                "ro.build.version.release", "ro.build.version.sdk",
                "ro.build.fingerprint", "ro.hardware", "ro.board.platform",
                "ro.soc.manufacturer", "ro.soc.model")
# AOSP-public tags / generic HAL3 terms only. No vendor-proprietary tags.
LOGCAT_KEYWORDS = ("CameraService", "Camera3Device", "CameraDevice",
                   "CameraProviderManager", "CameraDeviceClient",
                   "ICameraDevice", "cameraserver", "camerahalserver",
                   "configureStreams", "processCaptureRequest",
                   "processCaptureResult", "capture request",
                   "camera error", "HAL error")


# --------------------------------------------------------------------------
# Parsing (pure functions; unit-tested against the synthetic fixtures)
# --------------------------------------------------------------------------

_CAMERA_ID_PATTERNS = (
    re.compile(r"Camera\s+ID\s*[:#]\s*\"?([\w.-]+)\"?", re.I),
    re.compile(r"Camera\s+device\s+\"?(\d[\w.-]*)\"?\b", re.I),
    re.compile(r"==\s*Camera\s+([\w.-]+)\s*==", re.I),
)
_FACING_RE = re.compile(r"facing\s*[:=]\s*(front|back|external)", re.I)
_HAL_VERSION_RE = re.compile(
    r"(?:HAL|device|provider)\s+version\s*[:=]\s*([0-9][\w.]*)", re.I)
_ORIENTATION_RE = re.compile(r"orientation\s*[:=]\s*(\d+)", re.I)
_FLASH_RE = re.compile(r"flash\s*(?:available)?\s*[:=]\s*(true|false|yes|no)",
                       re.I)
_CAPABILITIES_RE = re.compile(r"capabilities\s*[:=]\s*(.+)$", re.I)
_FOCAL_RE = re.compile(r"focal\s+lengths?\s*[:=]\s*\[?([\d.,\s]+)\]?", re.I)
_STREAM_DIM_RE = re.compile(r"(\d{3,5})\s*x\s*(\d{3,5})")
_STREAM_FORMAT_RE = re.compile(r"format\s*[:=]\s*([\w./-]+)", re.I)


def _parse_active_client_line(line):
    """Extract pid/package/camera-id/API-level from a client line, if stated."""
    client = {}
    pid = re.search(r"\bpid\s*[:=]?\s*(\d+)", line, re.I)
    if pid:
        client["pid"] = pid.group(1)
    package = re.search(r"package\s*[:=]\s*([\w.]+)", line, re.I)
    if package:
        client["package"] = package.group(1)
    camera = re.search(r"camera\s*(?:id)?\s*[:=]\s*\"?([\w.-]+)\"?", line, re.I)
    if camera:
        client["camera_id"] = camera.group(1)
    api = re.search(r"api\s*(?:level)?\s*[:=]\s*(\d+)", line, re.I)
    if api:
        client["api_level"] = api.group(1)
    return client or None


def parse_dumpsys_camera(text):
    """Extract a summary from `dumpsys media.camera` text.

    The dump format varies by Android version and vendor, so this only
    extracts what is stated in common, generic forms: camera IDs, facing,
    HAL/device version, orientation, flash/capabilities/focal-length
    characteristics, active clients, and stream configuration lines.
    Anything not found is reported as absent rather than guessed.
    """
    cameras = []
    seen = set()
    current = None
    active_clients = []
    streams = []
    in_clients_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.search(r"active\s+camera\s+clients?", stripped, re.I):
            in_clients_section = True
            if re.search(r"\(\s*none", stripped, re.I):
                in_clients_section = False
            continue
        if in_clients_section:
            if not stripped:
                in_clients_section = False
            elif re.search(r"\bclient\b", stripped, re.I) or \
                    re.search(r"\bpid\b", stripped, re.I):
                client = _parse_active_client_line(stripped)
                if client:
                    active_clients.append(client)
                continue
            else:
                in_clients_section = False

        if re.search(r"\bstream\b", stripped, re.I):
            dim = _STREAM_DIM_RE.search(stripped)
            if dim:
                stream = {"width": int(dim.group(1)),
                          "height": int(dim.group(2)), "format": None,
                          "camera_id": current["id"] if current else None}
                fmt = _STREAM_FORMAT_RE.search(stripped)
                if fmt:
                    stream["format"] = fmt.group(1)
                streams.append(stream)

        cam_id = None
        for pattern in _CAMERA_ID_PATTERNS:
            match = pattern.search(line)
            if match:
                cam_id = match.group(1)
                break
        if cam_id is not None:
            if cam_id not in seen:
                seen.add(cam_id)
                current = {"id": cam_id, "facing": None, "hal_version": None,
                           "orientation": None, "flash_available": None,
                           "capabilities": None, "focal_lengths": None}
                cameras.append(current)
            else:
                current = next(c for c in cameras if c["id"] == cam_id)
        if current is not None:
            facing = _FACING_RE.search(line)
            if facing and current["facing"] is None:
                current["facing"] = facing.group(1).lower()
            version = _HAL_VERSION_RE.search(line)
            if version and current["hal_version"] is None:
                current["hal_version"] = version.group(1)
            orientation = _ORIENTATION_RE.search(line)
            if orientation and current["orientation"] is None:
                current["orientation"] = orientation.group(1)
            flash = _FLASH_RE.search(line)
            if flash and current["flash_available"] is None:
                current["flash_available"] = flash.group(1).lower() in (
                    "true", "yes")
            capabilities = _CAPABILITIES_RE.search(line)
            if capabilities and current["capabilities"] is None:
                current["capabilities"] = capabilities.group(1).strip()
            focal = _FOCAL_RE.search(line)
            if focal and current["focal_lengths"] is None:
                current["focal_lengths"] = focal.group(1).strip()
    return {"camera_count": len(cameras), "cameras": cameras,
            "active_clients": active_clients, "streams": streams}


def parse_getprop(text):
    """Parse `getprop` output of the form [key]: [value]."""
    props = {}
    for line in text.splitlines():
        match = re.match(r"\[(.+?)\]:\s*\[(.*)\]\s*$", line.strip())
        if match:
            props[match.group(1)] = match.group(2)
    return props


def filter_logcat(text, keywords=LOGCAT_KEYWORDS):
    """Keep logcat lines mentioning camera-related tags/keywords."""
    lowered = [k.lower() for k in keywords]
    return [line for line in text.splitlines()
            if any(k in line.lower() for k in lowered)]


# --------------------------------------------------------------------------
# Lifecycle stage timeline + failure classification (AOSP-public patterns)
# --------------------------------------------------------------------------

_LOGCAT_LINE_RE = re.compile(
    r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)\s+(\d+)\s+(\d+)\s+"
    r"([VDIWEF])\s+([^:\s]+)\s*:\s*(.*)$")

# Ordered: first matching stage wins. Patterns use AOSP-public tag names
# and generic HAL3 lifecycle wording only.
_STAGE_PATTERNS = (
    ("death", re.compile(
        r"\b(died|death recipient|binder died|service died|"
        r"provider died|hal (?:process )?died)\b", re.I)),
    ("flush", re.compile(r"\bflush\b", re.I)),
    ("fence", re.compile(r"\bfence\b", re.I)),
    ("configure", re.compile(
        r"configureStreams|configure streams|endConfigure|"
        r"stream configuration", re.I)),
    ("capture-request", re.compile(
        r"processCaptureRequest|submit(?:ting)? (?:capture )?request|"
        r"capture request", re.I)),
    ("capture-result", re.compile(
        r"processCaptureResult|capture result|result metadata", re.I)),
    ("open", re.compile(
        r"\bconnect(?:ing|ed)?\b.*\bcamera\b|openCamera|"
        r"camera (?:device )?open(?:ed)?\b", re.I)),
    ("close", re.compile(
        r"\bdisconnect(?:ing|ed)?\b|close(?:d)? camera|"
        r"camera (?:device )?clos(?:e|ed|ing)\b", re.I)),
    ("error", re.compile(
        r"ERROR_[A-Z_]+|camera error|hal error|device error|onError\b",
        re.I)),
)

_CAMERA_LINE_RE = re.compile(
    r"camera|capture|configureStreams", re.I)


def parse_logcat_line(line):
    """Parse a threadtime logcat line; return dict or None."""
    match = _LOGCAT_LINE_RE.match(line.strip())
    if not match:
        return None
    return {"time": match.group(1), "pid": match.group(2),
            "tid": match.group(3), "level": match.group(4),
            "tag": match.group(5), "message": match.group(6),
            "raw": line.strip()}


def extract_timeline(logcat_text, rules=None):
    """Rebuild an ordered camera lifecycle timeline from logcat text.

    Only lines that look camera-related and match a public stage pattern
    (or a user rule) become events. Order is log order.
    """
    events = []
    for line in logcat_text.splitlines():
        parsed = parse_logcat_line(line)
        text = parsed["message"] if parsed else line
        tag = parsed["tag"] if parsed else ""
        stage = None
        if _CAMERA_LINE_RE.search(line) or tag.lower().startswith("camera"):
            for name, pattern in _STAGE_PATTERNS:
                if pattern.search(text) or pattern.search(tag):
                    stage = name
                    break
        rule_hits = match_rules(line, tag, rules) if rules else []
        if stage is None and not rule_hits:
            continue
        events.append({
            "time": parsed["time"] if parsed else None,
            "stage": stage or rule_hits[0].get("stage", "custom"),
            "tag": tag or None,
            "message": text.strip(),
            "raw": line.strip(),
            "rules": [r["name"] for r in rule_hits],
        })
    return events


_FAILURE_CATEGORIES = (
    ("open-failed", "Open/connect failure"),
    ("configure-rejected", "Configure rejected/failed"),
    ("request-no-result", "Capture request(s) with no matching result "
                          "in the captured window"),
    ("flush-timeout", "Flush timeout/stall"),
    ("fence-stall", "Fence wait/stall"),
    ("hal-death-disconnect", "HAL death / disconnect"),
)


def classify_failures(timeline, logcat_text):
    """Classify failures per stage, only on evidence present in the log.

    Returns one entry per category with observed=True/False and evidence
    lines. "Not observed" means the captured log contains no such
    evidence; it does not prove the failure never happened.
    """
    evidence = {key: [] for key, _ in _FAILURE_CATEGORIES}
    requests = [e for e in timeline if e["stage"] == "capture-request"]
    results = [e for e in timeline if e["stage"] == "capture-result"]

    for event in timeline:
        msg = event["message"]
        stage = event["stage"]
        if stage == "open" and re.search(
                r"fail|error|denied|permission|not found|unavailable",
                msg, re.I):
            evidence["open-failed"].append(event["raw"])
        if stage == "configure" and re.search(
                r"fail|error|reject|invalid|not supported", msg, re.I):
            evidence["configure-rejected"].append(event["raw"])
        if stage == "flush" and re.search(
                r"timeout|timed out|stuck|wait|not complete|incomplete",
                msg, re.I):
            evidence["flush-timeout"].append(event["raw"])
        if stage in ("death", "close") and re.search(
                r"died|death|error|disconnect", msg, re.I):
            # A clean disconnect is normal; only death/error wording counts.
            if stage == "death" or re.search(r"died|death|error", msg, re.I):
                evidence["hal-death-disconnect"].append(event["raw"])
        if re.search(r"fence", msg, re.I) and re.search(
                r"timeout|timed out|stuck|wait|not signal|never signal",
                msg, re.I):
            evidence["fence-stall"].append(event["raw"])

    # Fence evidence can also sit on non-stage lines.
    for line in logcat_text.splitlines():
        if re.search(r"fence", line, re.I) and re.search(
                r"timeout|timed out|stuck|not signal|never signal",
                line, re.I) and line.strip() not in evidence["fence-stall"]:
            evidence["fence-stall"].append(line.strip())

    if requests and len(requests) > len(results):
        evidence["request-no-result"].append(
            "%d capture request event(s) vs %d capture result event(s) "
            "in the captured window; last request: %s"
            % (len(requests), len(results), requests[-1]["raw"]))

    return [{"category": key, "label": label,
             "observed": bool(evidence[key]),
             "evidence": evidence[key]}
            for key, label in _FAILURE_CATEGORIES]


# --------------------------------------------------------------------------
# Process / service inventory
# --------------------------------------------------------------------------

# Public process names: AOSP cameraserver; camerahalserver is the publicly
# documented vendor HAL server process name on some platforms (public
# SELinux policy / init rc in public device trees). Provider impl process
# names follow the public android.hardware.camera.provider pattern.
_PROCESS_PATTERNS = (
    ("cameraserver", re.compile(r"\bcameraserver\b")),
    ("camera-hal-server", re.compile(r"\bcamerahalserver\b")),
    ("camera-provider", re.compile(
        r"android\.hardware\.camera\.provider|"
        r"camera\.provider[^\s]*-impl|vendor\.camera[^\s]*provider")),
)


def parse_ps(text):
    """Parse `ps -A` output; return camera-related process entries."""
    entries = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        name = parts[-1]
        for kind, pattern in _PROCESS_PATTERNS:
            if pattern.search(name) or pattern.search(line):
                entries.append({"kind": kind, "pid": parts[1],
                                "name": name, "raw": line.strip()})
                break
    return entries


def summarize_processes(ps_text):
    """Summarize camera process presence from a ps snapshot.

    A single snapshot cannot prove a restart; multiple pids for one kind
    are reported as such, not as confirmed restarts.
    """
    if ps_text is None:
        return {"available": False, "entries": [], "hal_present": None,
                "cameraserver_present": None, "multiple_pids": {}}
    entries = parse_ps(ps_text)
    by_kind = {}
    for entry in entries:
        by_kind.setdefault(entry["kind"], set()).add(entry["pid"])
    hal_present = bool(by_kind.get("camera-hal-server")
                       or by_kind.get("camera-provider"))
    return {
        "available": True,
        "entries": entries,
        "hal_present": hal_present,
        "cameraserver_present": bool(by_kind.get("cameraserver")),
        "multiple_pids": {k: sorted(v) for k, v in by_kind.items()
                          if len(v) > 1},
    }


# --------------------------------------------------------------------------
# Platform clues (public naming only; clues, not confirmation)
# --------------------------------------------------------------------------

# Public kernel-module names for one vendor family, from public mainline
# patches / public module-repo READMEs. Used only as naming clues.
_PUBLIC_MODULE_CLUES = {
    "camsys": "public camera-system kernel module name (ISP real-time path)",
    "imgsensor": "public image-sensor kernel module name",
    "imgsys": "public image-system kernel module name (ISP Pass2)",
    "seninf": "public sensor-interface kernel module name",
    "ccusys": "public camera co-processor kernel module name",
}


def infer_platform(props, modules_text=None):
    """Infer platform-family clues from getprop + module listing.

    Naming clues only: SoC/platform property values and public kernel
    module names. The report must label this "clues, not confirmation".
    """
    clues = []
    family = None
    soc_text = " ".join(str(props.get(k, "")) for k in
                        ("ro.board.platform", "ro.hardware",
                         "ro.soc.manufacturer", "ro.soc.model")).lower()
    if re.search(r"\bmt\d{4}\b|mediatek", soc_text):
        family = "MediaTek-like"
        clues.append("SoC/platform properties match public MediaTek-style "
                     "naming (mtNNNN / mediatek): %s" % soc_text.strip())
    elif re.search(r"\b(sm|sdm|msm)\d|qualcomm|qcom\b", soc_text):
        family = "Qualcomm-like"
        clues.append("SoC/platform properties match public Qualcomm-style "
                     "naming: %s" % soc_text.strip())
    elif "exynos" in soc_text:
        family = "Exynos-like"
        clues.append("SoC/platform properties mention exynos: %s"
                     % soc_text.strip())

    isp_generation = None
    if modules_text:
        for line in modules_text.splitlines():
            name = line.strip().lower()
            if not name:
                continue
            for module, description in _PUBLIC_MODULE_CLUES.items():
                if module in name:
                    clues.append("module `%s`: %s" % (line.strip(),
                                                      description))
                    if family is None:
                        family = "MediaTek-like"
            isp = re.search(r"isp[_-]?(\d+[a-z]*)", name)
            if isp and isp_generation is None:
                isp_generation = "ISP%s (from public module naming)" \
                    % isp.group(1)
    return {"family": family, "clues": clues,
            "isp_generation": isp_generation}


# --------------------------------------------------------------------------
# User-configurable rules (vendor rules ship empty/example-only)
# --------------------------------------------------------------------------

def load_rules(path):
    """Load user rules JSON: {"rules": [{name, stage, match:{tag,
    contains:[...]}, severity, hint}]}. Raises CollectionError if invalid.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise CollectionError("Cannot read rules file %s: %s" % (path, exc))
    except ValueError as exc:
        raise CollectionError("Rules file %s is not valid JSON: %s"
                              % (path, exc))
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list):
        raise CollectionError(
            'Rules file %s must be {"rules": [...]}' % path)
    for rule in rules:
        if not isinstance(rule, dict) or "name" not in rule:
            raise CollectionError(
                "Each rule in %s needs at least a \"name\"" % path)
        match = rule.get("match") or {}
        contains = match.get("contains") or []
        if isinstance(contains, str):
            contains = [contains]
        rule["_contains_lower"] = [str(c).lower() for c in contains]
        rule["_tag_lower"] = str(match.get("tag", "")).lower()
    return rules


def match_rules(line, tag, rules):
    """Return user rules matching a log line (tag + all contains)."""
    if not rules:
        return []
    lowered = line.lower()
    hits = []
    for rule in rules:
        if rule.get("_tag_lower") and rule["_tag_lower"] != (tag or "").lower():
            continue
        if all(c in lowered for c in rule.get("_contains_lower", [])):
            hits.append(rule)
    return hits


# --------------------------------------------------------------------------
# Collection
# --------------------------------------------------------------------------

class CollectionError(Exception):
    pass


def run_adb(args, serial=None, timeout=60):
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += args
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CollectionError("adb command timed out: %s" % " ".join(cmd))
    if result.returncode != 0:
        raise CollectionError("adb command failed (%s): %s"
                              % (" ".join(cmd), result.stderr.strip()))
    return result.stdout


def _adb_optional(args, serial, timeout=60):
    """Best-effort adb read; returns None instead of raising."""
    try:
        return run_adb(args, serial, timeout=timeout)
    except CollectionError:
        return None


def check_device(serial=None):
    if shutil.which("adb") is None:
        raise CollectionError(
            "adb not found on PATH. Install Android platform-tools and make "
            "sure `adb` runs in this terminal, or use --mock to try the "
            "report pipeline on synthetic sample data.")
    output = run_adb(["devices"])
    devices = [line.split("\t")[0] for line in output.splitlines()[1:]
               if line.strip().endswith("\tdevice")]
    if serial:
        if serial not in devices:
            raise CollectionError(
                "Device %s is not connected/authorized. `adb devices` shows: %s"
                % (serial, ", ".join(devices) or "no devices"))
        return serial
    if not devices:
        raise CollectionError(
            "No authorized Android device found. Connect a device, enable USB "
            "debugging, accept the RSA prompt, and check `adb devices`. "
            "Or use --mock to try the report pipeline on synthetic data.")
    if len(devices) > 1:
        raise CollectionError(
            "Multiple devices connected (%s); pick one with --serial."
            % ", ".join(devices))
    return devices[0]


def collect_live(serial, logcat_lines):
    serial = check_device(serial)
    getprop = run_adb(["shell", "getprop"], serial)
    dumpsys = run_adb(["shell", "dumpsys", "media.camera"], serial,
                      timeout=120)
    logcat = run_adb(["logcat", "-d", "-t", str(logcat_lines)], serial,
                     timeout=120)
    # Optional inventory; absence must not fail the whole collection.
    ps_text = _adb_optional(["shell", "ps", "-A"], serial)
    modules = _adb_optional(["shell", "ls", "/vendor/lib/modules"], serial)
    return {"source": "device %s" % serial, "getprop": getprop,
            "dumpsys": dumpsys, "logcat": logcat,
            "ps": ps_text, "modules": modules}


def read_file(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def collect_mock(args):
    dumpsys_path = args.dumpsys_file or os.path.join(FIXTURES, "sample_dumpsys.txt")
    logcat_path = args.logcat_file or os.path.join(FIXTURES, "sample_logcat.txt")
    getprop_path = args.getprop_file or os.path.join(FIXTURES, "sample_getprop.txt")
    ps_path = args.ps_file or os.path.join(FIXTURES, "sample_ps.txt")
    modules_path = args.modules_file or os.path.join(
        FIXTURES, "sample_modules.txt")
    return {"source": "mock/sample files (synthetic data)",
            "getprop": read_file(getprop_path),
            "dumpsys": read_file(dumpsys_path),
            "logcat": read_file(logcat_path),
            "ps": read_file(ps_path) if os.path.exists(ps_path) else None,
            "modules": (read_file(modules_path)
                        if os.path.exists(modules_path) else None)}


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def _md_cell(text):
    return str(text).replace("|", "\\|")


def build_report(collected, when, rules=None):
    props = parse_getprop(collected["getprop"])
    summary = parse_dumpsys_camera(collected["dumpsys"])
    camera_log = filter_logcat(collected["logcat"])
    camera_props = {k: v for k, v in sorted(props.items())
                    if k.startswith(CAMERA_PROP_PREFIXES)}
    timeline = extract_timeline(collected["logcat"], rules=rules)
    failures = classify_failures(timeline, collected["logcat"])
    processes = summarize_processes(collected.get("ps"))
    platform = infer_platform(props, collected.get("modules"))
    stalled = any(f["observed"] for f in failures
                  if f["category"] in ("request-no-result",
                                       "flush-timeout", "fence-stall"))

    lines = []
    lines.append("# Camera diagnostics report")
    lines.append("")
    lines.append("- Generated: %s" % when.strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("- Source: %s" % collected["source"])
    lines.append("- Tool: adb-camera-doctor %s" % __version__)
    lines.append("")
    lines.append("## Device")
    lines.append("")
    for key in DEVICE_PROPS:
        if key in props:
            lines.append("- `%s`: %s" % (key, props[key]))
    if not any(k in props for k in DEVICE_PROPS):
        lines.append("- (no device properties found in getprop output)")
    lines.append("")
    lines.append("## Platform clues (clues, not confirmation)")
    lines.append("")
    if platform["clues"]:
        lines.append("- Likely platform family: %s"
                     % (platform["family"] or "unknown"))
        if platform["isp_generation"]:
            lines.append("- ISP generation clue: %s"
                         % platform["isp_generation"])
        for clue in platform["clues"]:
            lines.append("- %s" % clue)
    else:
        lines.append("- No platform naming clues found in getprop / module "
                     "listing. This does not identify the platform.")
    lines.append("")
    lines.append("## Cameras (from `dumpsys media.camera`)")
    lines.append("")
    lines.append("Camera count found in dump: %d" % summary["camera_count"])
    lines.append("")
    if summary["cameras"]:
        lines.append("| Camera ID | Facing | HAL/device version | "
                     "Orientation | Flash |")
        lines.append("| --- | --- | --- | --- | --- |")
        for cam in summary["cameras"]:
            flash = cam.get("flash_available")
            lines.append("| %s | %s | %s | %s | %s |" % (
                cam["id"], cam["facing"] or "not stated",
                cam["hal_version"] or "not stated",
                cam.get("orientation") or "not stated",
                "not stated" if flash is None else ("yes" if flash else "no")))
        lines.append("")
        for cam in summary["cameras"]:
            extras = []
            if cam.get("capabilities"):
                extras.append("capabilities: %s" % cam["capabilities"])
            if cam.get("focal_lengths"):
                extras.append("focal lengths: %s" % cam["focal_lengths"])
            if extras:
                lines.append("- Camera %s characteristics — %s"
                             % (cam["id"], "; ".join(extras)))
        lines.append("")
    lines.append("### Active clients")
    lines.append("")
    if summary["active_clients"]:
        lines.append("| Package | Camera ID | PID | API level |")
        lines.append("| --- | --- | --- | --- |")
        for client in summary["active_clients"]:
            lines.append("| %s | %s | %s | %s |" % (
                client.get("package", "not stated"),
                client.get("camera_id", "not stated"),
                client.get("pid", "not stated"),
                client.get("api_level", "not stated")))
    else:
        lines.append("- None stated in the dump (no active client lines "
                     "found).")
    lines.append("")
    lines.append("### Stream configuration")
    lines.append("")
    if summary["streams"]:
        lines.append("| Camera ID | Size | Format |")
        lines.append("| --- | --- | --- |")
        for stream in summary["streams"]:
            lines.append("| %s | %dx%d | %s |" % (
                stream["camera_id"] or "not stated", stream["width"],
                stream["height"], stream["format"] or "not stated"))
    else:
        lines.append("- No stream configuration lines found in the dump.")
    lines.append("")
    lines.append("Full dump: [dumpsys_media_camera.txt](dumpsys_media_camera.txt)")
    lines.append("")
    lines.append("## Camera processes")
    lines.append("")
    if not processes["available"]:
        lines.append("- Process inventory unavailable (ps output not "
                     "collected); cannot tell whether the HAL process "
                     "was present.")
    else:
        if processes["entries"]:
            lines.append("| Kind | PID | Name |")
            lines.append("| --- | --- | --- |")
            for entry in processes["entries"]:
                lines.append("| %s | %s | %s |" % (
                    entry["kind"], entry["pid"], _md_cell(entry["name"])))
            lines.append("")
        else:
            lines.append("- No camera-related processes found in the ps "
                         "snapshot.")
            lines.append("")
        for kind, pids in sorted(processes["multiple_pids"].items()):
            lines.append("- Multiple pids for %s in one snapshot (%s): "
                         "possible restart or multiple instances; a single "
                         "snapshot cannot prove a restart."
                         % (kind, ", ".join(pids)))
        if processes["hal_present"] is False:
            lines.append("- Verdict: **HAL process absent** in this "
                         "snapshot (no HAL server / provider process).")
        elif processes["hal_present"] and stalled:
            lines.append("- Verdict: **HAL process present, but requests "
                         "appear stalled** (see failure classification).")
        elif processes["hal_present"]:
            lines.append("- Verdict: HAL process present; no stall "
                         "evidence in the captured log window.")
    lines.append("")
    lines.append("## Lifecycle stage timeline")
    lines.append("")
    lines.append("Rebuilt from AOSP-public log patterns (open / configure "
                 "/ capture / flush / close) plus any user rules. Absence "
                 "of a stage means it was not observed in the captured "
                 "log window, not that it never happened.")
    lines.append("")
    if timeline:
        lines.append("| Time | Stage | Tag | Message |")
        lines.append("| --- | --- | --- | --- |")
        for event in timeline:
            message = event["message"]
            if event["rules"]:
                message += " [rule: %s]" % ", ".join(event["rules"])
            lines.append("| %s | %s | %s | %s |" % (
                event["time"] or "not stated", event["stage"],
                event["tag"] or "not stated", _md_cell(message)))
    else:
        lines.append("- No lifecycle events observed in the captured log.")
    lines.append("")
    lines.append("## Failure classification")
    lines.append("")
    lines.append("| Category | Observed in captured log | Evidence |")
    lines.append("| --- | --- | --- |")
    for failure in failures:
        evidence = "<br>".join(_md_cell(e) for e in failure["evidence"]) \
            or "not observed in captured log"
        lines.append("| %s | %s | %s |" % (
            failure["label"], "yes" if failure["observed"] else "no",
            evidence))
    lines.append("")
    lines.append("## Custom rules")
    lines.append("")
    if rules:
        hits = [e for e in timeline if e["rules"]]
        lines.append("- %d user rule(s) loaded; %d timeline event(s) "
                     "matched." % (len(rules), len(hits)))
    else:
        lines.append("- No user rules loaded. Built-in patterns cover "
                     "AOSP-public tags only; vendor-specific tags/error "
                     "codes are intentionally not built in. Add your own "
                     "local rules with `--rules <path>` (see "
                     "rules.example.json) and keep that file on your own "
                     "machine.")
    lines.append("")
    lines.append("## Camera-related properties")
    lines.append("")
    if camera_props:
        for key, value in camera_props.items():
            lines.append("- `%s`: %s" % (key, value))
    else:
        lines.append("- (none matched %s)" % ", ".join(CAMERA_PROP_PREFIXES))
    lines.append("")
    lines.append("Full getprop output: [getprop.txt](getprop.txt)")
    lines.append("")
    lines.append("## Recent camera logcat")
    lines.append("")
    lines.append("%d line(s) matched camera tags/keywords out of the "
                 "collected log." % len(camera_log))
    lines.append("")
    lines.append("Filtered log: [logcat_camera.txt](logcat_camera.txt)")
    lines.append("")
    lines.append("> Privacy: this report can contain device identifiers "
                 "(serial, build fingerprint). Review it before sharing. "
                 "The tool itself uploads nothing.")
    lines.append("")
    return "\n".join(lines), camera_log


def write_report(collected, output_root, rules=None):
    when = datetime.datetime.now()
    folder = os.path.join(output_root,
                          "camera-report-" + when.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(folder, exist_ok=True)
    report_md, camera_log = build_report(collected, when, rules=rules)
    files = {
        "report.md": report_md,
        "getprop.txt": collected["getprop"],
        "dumpsys_media_camera.txt": collected["dumpsys"],
        "logcat_camera.txt": "\n".join(camera_log) + ("\n" if camera_log else ""),
    }
    if collected.get("ps") is not None:
        files["ps.txt"] = collected["ps"]
    if collected.get("modules") is not None:
        files["vendor_modules.txt"] = collected["modules"]
    for name, content in files.items():
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write(content)
    return folder


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="adb_camera_doctor.py",
        description="Collect Android camera diagnostics over adb into a "
                    "timestamped report folder.")
    parser.add_argument("--version", action="version",
                        version="adb-camera-doctor %s" % __version__)
    parser.add_argument("--serial", help="device serial (required if more "
                                         "than one device is connected)")
    parser.add_argument("--output-dir", default=".",
                        help="where to create the report folder (default: .)")
    parser.add_argument("--logcat-lines", type=int, default=5000,
                        help="recent logcat lines to collect (default: 5000)")
    parser.add_argument("--mock", action="store_true",
                        help="run on bundled synthetic sample files, no device needed")
    parser.add_argument("--dry-run", action="store_true",
                        help="alias for --mock: exercise parsing/reporting "
                             "without touching a device")
    parser.add_argument("--dumpsys-file",
                        help="read dumpsys media.camera text from this file "
                             "(implies mock mode)")
    parser.add_argument("--logcat-file",
                        help="read logcat text from this file (implies mock mode)")
    parser.add_argument("--getprop-file",
                        help="read getprop text from this file (implies mock mode)")
    parser.add_argument("--ps-file",
                        help="read `ps -A` text from this file "
                             "(implies mock mode)")
    parser.add_argument("--modules-file",
                        help="read a /vendor/lib/modules listing from this "
                             "file (implies mock mode)")
    parser.add_argument("--rules",
                        help="path to a local user-rules JSON file "
                             "(vendor-specific patterns live there, not in "
                             "this repo; see rules.example.json)")
    args = parser.parse_args(argv)

    mock = (args.mock or args.dry_run or args.dumpsys_file
            or args.logcat_file or args.getprop_file or args.ps_file
            or args.modules_file)
    try:
        rules = load_rules(args.rules) if args.rules else None
        collected = collect_mock(args) if mock else collect_live(
            args.serial, args.logcat_lines)
        folder = write_report(collected, args.output_dir, rules=rules)
    except CollectionError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 2
    print("Report written to %s" % folder)
    print("Start with %s" % os.path.join(folder, "report.md"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
