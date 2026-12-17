# adb-camera-doctor

Collect Android camera diagnostics over `adb` into one timestamped report folder, instead of re-typing the same `getprop` / `dumpsys` / `logcat` commands every time a camera issue shows up. Version 0.2.0 adds a lifecycle stage timeline, per-stage failure classification, camera process inventory, and platform clues.

Built for Android camera HAL engineers and CTS/ITS testers who need a consistent snapshot of a device's camera state to attach to a bug, compare before/after a change, or hand to a teammate.

## Requirements

- Python 3.8+ (standard library only, nothing to install)
- `adb` from Android platform-tools on your `PATH` (live mode only)
- A device with USB debugging enabled and authorized

## Usage

```bash
# Collect from the only connected device
python3 adb_camera_doctor.py

# Pick a device when several are connected
python3 adb_camera_doctor.py --serial <device-serial>

# More logcat history, custom output location
python3 adb_camera_doctor.py --logcat-lines 20000 --output-dir ~/camera-reports

# No device handy? Run the same pipeline on bundled synthetic samples
python3 adb_camera_doctor.py --mock

# Or parse dumpsys/logcat/getprop/ps/module-listing text you already captured
python3 adb_camera_doctor.py --dumpsys-file my_dump.txt --logcat-file my_log.txt

# Add your own local rules (see "Custom rules" below)
python3 adb_camera_doctor.py --rules ~/.config/adb-camera-doctor/rules.local.json
```

Each run creates `camera-report-YYYYMMDD-HHMMSS/` containing:

| File | Contents |
| --- | --- |
| `report.md` | Markdown summary (sections below) |
| `dumpsys_media_camera.txt` | Raw `dumpsys media.camera` output |
| `getprop.txt` | Raw `getprop` output |
| `logcat_camera.txt` | Recent logcat lines matching AOSP-public camera tags/keywords |
| `ps.txt` | Raw `ps -A` output (when collected) |
| `vendor_modules.txt` | `/vendor/lib/modules` listing (when accessible) |

`report.md` sections:

- **Device** — model / Android version / build fingerprint / SoC properties.
- **Platform clues (clues, not confirmation)** — likely platform family and ISP generation inferred only from public SoC naming (`mtNNNN`, `smNNNN`, …) and public kernel-module names. Naming clues, never proof.
- **Cameras** — parsed camera list (ID, facing, HAL/device version, orientation, flash, capabilities/focal lengths when stated), active clients (package, camera ID, pid, API level), and stream configuration lines (size, format).
- **Camera processes** — `cameraserver` and vendor HAL server/provider processes from `ps -A`, with a verdict distinguishing **HAL process absent** from **HAL present but requests stalled**. Multiple pids in one snapshot are reported as such; a single snapshot cannot prove a restart.
- **Lifecycle stage timeline** — open → configure → capture request/result → flush/fence → close events rebuilt from AOSP-public log patterns, in log order.
- **Failure classification** — per category (open failure, configure rejected, request with no matching result in the captured window, flush timeout, fence stall, HAL death/disconnect): observed or **not observed in captured log**, with evidence lines. Classification only fires when the pattern evidence is actually present; "not observed" does not prove it never happened.
- **Custom rules** — how many user rules loaded/matched, or a note that none were.
- **Camera-related properties** and filtered-log line count.

Example excerpt (from `--mock`, synthetic data):

```markdown
## Failure classification

| Category | Observed in captured log | Evidence |
| --- | --- | --- |
| Configure rejected/failed | no | not observed in captured log |
| Capture request(s) with no matching result in the captured window | yes | 2 capture request event(s) vs 1 capture result event(s) ... |
| Flush timeout/stall | yes | ... flush timeout waiting for synthetic frame 2 |
```

## Public-information boundary

Built-in patterns use **only AOSP-public log tags/fields and generic HAL3 lifecycle concepts**. No vendor-proprietary log tags, error codes, metadata definitions, or internal framework details are built in, and none should be contributed. Anything vendor-specific belongs in your own local rules file (below), which stays on your machine. All bundled fixtures are synthetic and labeled as such; never bundle real device logs.

## Custom rules

Copy `rules.example.json` to a local path (for example `~/.config/adb-camera-doctor/rules.local.json`), replace the synthetic `EXAMPLE_*` placeholders with patterns from your own environment, and pass `--rules <path>`:

```json
{
  "rules": [
    {"name": "my-rule", "stage": "capture",
     "match": {"tag": "EXAMPLE_TAG_REPLACE_ME",
               "contains": ["EXAMPLE_PATTERN_REPLACE_ME"]},
     "severity": "error", "hint": "What this means in your environment."}
  ]
}
```

A rule matches when the log tag equals `match.tag` (if given) and every `contains` string appears in the line (case-insensitive). Matched events join the timeline with their rule name. The shipped example matches nothing real.

## Notes and limits

- `dumpsys media.camera` and logcat wording vary by Android version and vendor. Parsers only extract what is stated in common, generic forms; anything else is reported as "not stated" / "not observed in captured log" rather than guessed. Raw outputs are always saved, so nothing is lost.
- Timeline/classification quality depends on how much logcat you capture (`--logcat-lines`) and whether the relevant window is still in the buffer. A request/result count mismatch can also mean the result fell outside the captured window — the report says so.
- Process inventory and module listing are best-effort: if `ps -A` or `ls /vendor/lib/modules` is not accessible, the report says inventory is unavailable instead of failing the whole collection. If `adb` is missing, no device is authorized, or several devices are connected without `--serial`, the tool exits with a clear error instead of writing a partial report.
- `--mock` / `--dry-run` uses the clearly-labeled synthetic files in `fixtures/`; no real device data is bundled. Live collection has not been verified against every vendor's dump format.
- This tool does not run CTS/ITS tests and does not parse ITS result files; it collects the device-side state around them.

## Privacy

The tool uploads nothing and makes no network calls. Reports can contain device identifiers (serial number in the source line, build fingerprint, model, client package names), so review a report before sharing it outside your team. Keep local rules files and real logs off public repos.

## Tests

```bash
python3 -m unittest discover tests
python3 adb_camera_doctor.py --mock
```

Tests run against the synthetic fixtures; no device needed.

## 中文说明

面向 Android 相机 HAL / CTS-ITS 工程师的小工具（0.2.0）：一条命令通过 adb 收集设备信息、平台线索（仅公开命名推断，标注为线索非确认）、`dumpsys media.camera`（相机列表、active client、stream 配置、characteristics）、相机进程盘点（区分「HAL 进程不在」与「HAL 在但 request 卡住」）和相机 logcat，并用 AOSP 公开标签重建 open→configure→capture→flush→close 阶段时间线、按阶段做故障归类（没有证据就写「捕获日志中未观察到」，不猜）。内置规则只用公开信息，不含任何厂商私有 tag/错误码；厂商规则请写在自己机器上的本地规则文件里，用 `--rules` 加载，不要提交到公开仓库。零依赖，只需要 Python 3.8+ 和 adb；没有设备时可用 `--mock` 用内置合成样例试跑。工具不上传任何数据，但报告里可能含设备标识，分享前请先检查。

## License

MIT — see [LICENSE](LICENSE). Contributions welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).
