# Contributing

Bug reports and small, focused improvements are welcome — especially parser
fixes for `dumpsys media.camera` formats from Android versions or vendors the
current patterns miss.

## Ground rules

- Keep it zero-dependency: Python 3.8+ standard library plus `adb` only.
- Never bundle real device data. Fixtures must be synthetic and labeled as
  such; scrub serials, fingerprints, and IMEI-like identifiers from any
  sample you paste into an issue.
- Public information only: built-in patterns may use AOSP-public tags/fields
  and generic HAL3 concepts. Do not contribute vendor-proprietary log tags,
  error codes, metadata definitions, or internal framework details — those
  belong in a user's local `--rules` file, never in this repo.
- The parser must not guess: if a dump does not state a facing or version,
  report it as not stated.
- Add or update a test in `tests/` for parser changes, using a synthetic
  fixture snippet that reproduces the format.

## Running tests

```bash
python3 -m unittest discover tests
python3 adb_camera_doctor.py --mock
```
