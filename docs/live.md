# Seer Live

A final screenshot can look right after a visible error. Live observes one exact on-screen window for a bounded interval. It reports what changed relative to the first frame, how much time elapsed between signals and when a rule first failed.

## Try it

On macOS 14 or later, use Xcode Command Line Tools with a macOS 14+ SDK. The first run builds the Swift helper in the project cache. Use a visible test window and a host with Screen Recording access. Live does not request permissions or operate the app.

```bash
# Run from your test project. For a clone, use its full skills/seer/scripts/seer path.
SEER="${CODEX_HOME:-$HOME/.codex}/skills/seer/scripts/seer"
python3 "$SEER" windows --json

# Replace 12345 with the returned ID. Observe changes without a pass/fail rule.
python3 "$SEER" live --window-id 12345 --duration 5 --events --json

# This region should stay unchanged, even while other parts of the window animate.
python3 "$SEER" live --window-id 12345 --duration 5 \
  --region 20,90,200,50 --fail-on-change --max-diff-percent 0.5 --json

# When the selected workspace changes, the previous list must not remain visible.
python3 "$SEER" live --window-id 12345 --duration 5 \
  --transition 16,40,180,36 16,100,360,180 --max-diff-percent 2 --json
```

1. Identify the exact window and start with the old state visible. Choose tightly bounded regions using window-local points from the top left, including the title bar. Do not reuse PNG pixel coordinates without accounting for display scale.
2. Wait for `seer live: observing window <id>` on stderr. Then make the change yourself or run your existing test driver. The observer never clicks, types, records audio or falls back to a display or another window. Ctrl-C cancels the CLI.
3. Read the single JSON result from stdout. `--events` adds change times and counts on stderr. `artifacts.report` points to the saved verdict and `artifacts.trace` to the underlying measurements. Use `seer report <report.json> --out <new-summary.md>` to summarize a run.

## What counts as a failure?

A region is changed when the share of pixels different from its first frame **exceeds** `--max-diff-percent` (default 0, range 0 to under 100). Each BGRA pixel counts once if any component differs. Live applies the percentage to each region separately. A small nonzero threshold may help with text antialiasing. Calibrate it with known good and bad examples before relying on a rule.

| Mode | Pass | Fail |
|---|---|---|
| No rule | `observed` means the stream met the coverage requirements. Changes are allowed. | No visual failure condition. |
| `--fail-on-change` | `unchanged` means every observed frame stayed within the threshold. | `change_detected` at the first threshold crossing, even after recovery. |
| `--transition TRIGGER CONTENT` | `transition_observed` requires both regions to finish changed and no witnessed stale pair. | `stale_content` if a frame has a changed trigger while the content still matches its initial pixels. Otherwise `transition_incomplete` if either region ends unchanged. |

For a transition, supply two disjoint `X,Y,W,H` rectangles as separate arguments. Use `--region` only with observation or `--fail-on-change`. An omitted region in those modes selects the whole window. Seer rounds rectangle edges outward onto the native pixel grid, then rejects overlaps and out-of-bounds regions.

**This is a pixel rule.** A loading placeholder can count as changed content. So can the wrong list, a hover effect or an animation. Choose regions that isolate the intended state. Check the final content separately using an Accessibility assertion or a fresh capture against an explicitly approved baseline. Live never creates, updates or looks up a baseline.

## Observation quality

- Observe one window at a time. Separate Live processes do not provide synchronized multi-window capture. For repeatable fixtures, replay the same sequence once per window.
- `--duration` accepts 0.25 to 30 seconds (default 5), rounded to milliseconds. The interval starts with the first complete frame and ends on the first stream signal at or beyond the duration. `--timeout` includes compilation, startup, observation and optional OCR. It defaults to 50 seconds and must exceed the duration, up to 120 seconds.
- ScreenCaptureKit is configured for up to 60 frames per second. Timing comes from the window server's display timestamps. An explicit idle signal carries the last image forward. Silence, blank/suspended frames, loss of the visible window, changes in scale or size and premature stops can invalidate coverage.
- `--max-gap-ms` is the maximum accepted interval between stream signals, including idle signals. It defaults to 150 ms and accepts 20–1000 ms. Shorter events may fall entirely between samples. A passing run applies only to the observed interval at the reported resolution.
- `coverage.complete` must be true to pass. If a violation was already observed, the verdict stays `fail` even if coverage later becomes incomplete. Otherwise insufficient coverage is `error` (exit 2). A setup or timeout error can occur before any trace is available. Check `coverage.issues` when present.
- The worker bounds window dimensions to 16,384 pixels per edge and 12 million pixels in total. Runs accept up to 4,096 signals. Summary events are capped at 128. The first violation is retained independently of this cap.

## Evidence and privacy

The default `.seer/live/run-*/` contains timing, pixel counts, geometry, an ephemeral window ID and the verdict. Use `SEER_OUT_DIR` to change the output root. The trace does not contain a continuous recording. Frame processing happens in memory, with only the selected initial, previous and optional event pixels retained for comparison and evidence.

- `--save-frames` explicitly saves the first and last crops and, if present, the first changed frame or stale pair. With two regions, each saved moment has two PNGs. Without a region the PNG contains the entire selected window. Requires Pillow for validation. See `images` for SHA-256, role, region index and sample index.
- `--ocr` requires `--save-frames`. After the stream stops, local Vision reads these exact images. OCR boxes are in window points. Results are limited to 32 observations per image and 256 characters per string. Read `ocr_truncated` and `ocr_error`. Cold Vision startup may require `--timeout 90`. Recognition can be wrong and does not alter the pixel verdict.
- `--ax-events` requests advisory Accessibility notifications on a uniquely matched window. The result lists successful registrations and up to 128 notification names and receipt times. No registrations means no usable subscription. Notifications may be delayed or absent. Their arrival times are independent of frame timestamps and never determine the verdict.
- Inspect evidence before sharing it. The [MCP adapter](mcp-integration.md) returns the JSON, including requested OCR text, to its caller. It does not stream the CLI's stderr events. ZIP export is reserved for comparison bundles.

See the [JSON contract](json-contract.md), [fixture measurements](v0.10-validation.md) and [roadmap](roadmap.md).
