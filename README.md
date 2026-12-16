# Seer

**Visual verification for coding agents on macOS.**

Seer gives Codex and Claude Code one machine-readable CLI for a repeatable native-UI feedback loop: check capabilities, find a window, capture it, inspect the visible result, wait for a stable frame when needed, and compare it with an explicitly approved baseline. Screenshots, diffs, recordings, and reports stay local under `.seer/`.

Your agent changes the code. Seer verifies what appeared on screen. [Seer Live](docs/live.md) can catch a temporary mismatch even when the final screenshot looks right.

[![release](https://img.shields.io/github/v/release/w00ing/seer-skill)](https://github.com/w00ing/seer-skill/releases)
[![license](https://img.shields.io/github/license/w00ing/seer-skill)](https://github.com/w00ing/seer-skill/blob/main/LICENSE)

> macOS only. No model API key or background daemon. Window capture requires Screen Recording and Accessibility permissions.

## Install

### Codex

Run `$skill-installer`, then ask:

```text
Install the `seer` skill from GitHub repository `w00ing/seer-skill` at path `skills/seer`.
```

This installs `main` by default. To pin this release, ask the installer to use `--ref v0.10.0`. Run Seer from the project you want to verify so its evidence stays there. Use Python to launch the installed CLI because ZIP installs can lack execute permissions.

```bash
SEER="${CODEX_HOME:-$HOME/.codex}/skills/seer/scripts/seer"
python3 "$SEER" diagnostics --json
python3 "$SEER" live --help
```

Check `seer_version` and `diagnostics.dependencies.pillow.available`. A successful diagnostics call only means the inventory was collected. See the [verification loop](#30-second-verification-loop) for Pillow setup.

**Updating an existing install.** The installer stops if the destination exists. Ask it to stage the new skill in a fresh directory with `--dest`. Check the staged CLI and any local changes, then move the old `seer` directory outside the skills directory as a backup before moving the staged `seer` into its place. Keep the project's `.seer/` and any custom baseline directory intact. Review [older baseline names](docs/releases/v0.9.0.md#upgrading) before comparing. If you use MCP, refresh its [virtual environment](docs/mcp-integration.md) and restart the server.

### Claude Code

```text
/plugin marketplace add https://github.com/w00ing/seer-skill.git
/plugin install seer-skill@seer
```

If the marketplace already exists, run `/plugin marketplace update seer` first.

### Optional local MCP

Seer 0.8 adds a stdio MCP adapter for Codex and Claude Code. `seer_run` invokes the same CLI and returns its JSON verdict and local evidence paths; `seer_help` exposes the CLI usage. The optional adapter requires Python 3.10+ and the official MCP SDK. See [MCP setup and evaluated workflows](docs/mcp-integration.md) for isolated installation and host configuration. The CLI remains usable without the SDK.

The adapter cannot create or replace baselines. After explicit user approval, use the CLI for those actions. It does not expose typing, clicking, or a remote server.

## Try it

Codex:

```text
$seer Capture the frontmost app, inspect the visible UI, and verify my latest change.
```

Claude Code plugin:

```text
/seer-skill:seer Capture the frontmost app, inspect the visible UI, and verify my latest change.
```

Or ask either agent:

```text
Use Seer to capture the Settings window and compare it with the approved `settings` baseline. If no baseline exists, report it and ask before creating one.
```

## 30-second verification loop

Capture validation, image verification, and annotation require Pillow in the active `python3` environment. If it is not already available:

```bash
python3 -m venv .local/venv
source .local/venv/bin/activate
python -m pip install pillow
```

Then run the CLI from the target project. For a clone, set `SEER` to the absolute path of its `skills/seer/scripts/seer` instead.

```bash
SEER="${CODEX_HOME:-$HOME/.codex}/skills/seer/scripts/seer"

python3 "$SEER" doctor --json
python3 "$SEER" windows --json
# Select a returned window_id; it identifies one exact window, even when the app has several.
python3 "$SEER" capture --window-id 12345 --out .seer/capture/current.png --json

# No baseline is silently approved. This returns needs_baseline (exit 3).
python3 "$SEER" verify .seer/capture/current.png settings --json

# Only after inspecting current.png and getting explicit approval, uncomment this command.
# python3 "$SEER" verify .seer/capture/current.png settings --create-baseline --json

# After a UI change, allow at most 0.5% changed pixels.
python3 "$SEER" capture --window-id 12345 --out .seer/capture/current.png --json
python3 "$SEER" verify .seer/capture/current.png settings --max-diff-percent 0.5 --json

# Ignore an explicitly dynamic region, measured in baseline PNG pixels.
python3 "$SEER" verify .seer/capture/current.png settings \
  --ignore-rect 0,0,240,64 --max-diff-percent 0.5 --json

# Wait for the exact window to remain visually stable before publishing a capture.
python3 "$SEER" wait --stable --window-id 12345 --timeout 10 --interval 0.25 \
  --stable-for 1 --max-diff-percent 0 --out .seer/capture/stable.png --json
```

Each CLI invocation emits one JSON result to stdout, including on operational errors; diagnostics go to stderr. `--help` prints ordinary help text. Capture paths are returned as `artifacts.current`. For a valid comparison or baseline creation, Seer writes history and a report under `.seer/loop/` and a reproducible bundle under `.seer/loop/runs/<unique>/`. The bundle snapshots the baseline image used for the comparison, current image, report, and manifest; a diff is present when pixel comparison succeeds. The manifest records relative paths, checksums, capture metadata, and comparison options. A dimension or scale mismatch still preserves the image snapshots and report, but has no diff. A missing baseline or invalid input that stops before comparison setup leaves the loop directory untouched. The snapshot preserves what was compared even when an explicitly approved baseline update occurs.

| Status | Exit | Meaning |
|---|---:|---|
| `pass` | 0 | The requested condition held or an observation completed. Read the operation and reason. |
| `fail` | 1 | A check failed, Live witnessed a rule violation, or a wait timed out. |
| `error` | 2 | A command, permission, dependency, or input failed. |
| `needs_baseline` | 3 | No approved baseline exists; Seer did not create one. |

The default threshold is 0%. Every operational error emits one JSON object on stdout and a human-readable diagnostic on stderr. Its common shape is `{"schema_version":1,"operation":"capture","status":"error","error":{"code":"subprocess_failed","message":"..."}}`; `operation` is the recognized subcommand or `null` when none could be identified. `doctor` errors also include the capability report and `frontmost_process`. The `--help` forms are the exception and print ordinary help text. Error codes include `invalid_arguments`, `platform_unsupported`, `dependency_missing`, `subprocess_failed`, `invalid_subprocess_output`, `accessibility_required`, `filesystem_error`, `not_ready`, `image_size_mismatch`, `image_scale_mismatch`, `image_not_found`, and `invalid_image`.

`verify` and `wait` accept repeated `--ignore-rect X,Y,WIDTH,HEIGHT` options. Rectangles are strictly validated, fully in-bounds, half-open regions measured in baseline PNG pixels. Overlap is excluded only once. Ignored pixels are removed from both the changed-pixel numerator and comparison denominator; malformed rectangles and a mask that excludes the whole image are errors. No mask is inferred automatically.

PNG dimensions and known DPI differences are reported. Seer does not silently resize for comparison. Use `verify --resize` to explicitly normalize to the baseline pixel grid; the current image is resized when its pixel dimensions differ, and `scale_evidence` records the opt-in. With matching dimensions, a known DPI mismatch returns `image_scale_mismatch` unless this flag is set; a pixel-dimension mismatch without the flag returns `image_size_mismatch`. When scale is unknown, Seer does not claim a verified scale match. Captures include a hash-bound `.seer.json` sidecar with available capture time, window ID, image dimensions, and DPI metadata; its path is returned as `artifacts.metadata`. For files without valid matching metadata, unavailable values remain null.

`wait --stable` samples the same exact `window_id` until frames meet the configured pixel-difference threshold for the stable interval. It compares each frame with the interval anchor and resets that interval after a change, so gradual pixel drift does not accumulate into a false stable result. At least two frames are compared. A successful result has `reason: "stable"`, a `condition` object (`stable_for`, `interval`, `timeout`, `max_diff_percent`, `ignore_rects`, and `reference: "interval_anchor"`), capture metadata under `capture` (`source: "seer.capture"`), and `artifacts.current` plus `artifacts.metadata`. Timeout returns `fail` with reason `timeout` (exit 1); capture or input errors return `error` (exit 2). The output is published only on success, so timeout preserves any existing `--out` file. A stable result establishes only the measured pixel condition, not semantic correctness of the UI.

## Seer Live

A workspace switch can briefly show the previous list under the new heading and still finish on the correct screen. Start Live before switching, and wait for the `observing window` message on stderr. Replace the example ID and rectangles with values for your test window.

```bash
python3 "$SEER" live --window-id 12345 --duration 5 \
  --transition 16,40,180,36 16,100,360,180 --max-diff-percent 2 --json
```

Live compares both regions to their initial pixels on each observed frame. It remembers a changed heading with a still-unchanged list, even if the list catches up. The rule requires both regions to finish changed. Verify actual content separately. Incomplete coverage cannot pass. The default trace stores timings and pixel counts. Saving selected images requires `--save-frames`.

Requires macOS 14+, Screen Recording access and the Swift toolchain. See the [Live guide](docs/live.md) and [validation results](docs/v0.10-validation.md).

## Demo

![Seer capturing and verifying a macOS app window](assets/seer-demo.gif)

[View the full demo video](assets/seer-demo.mov)

## Core commands

Paths below use a Git checkout. For a Codex install, replace `skills/seer/scripts/seer` with `python3 "$SEER"` as above.

| Task | Command |
|---|---|
| Check required capabilities | `skills/seer/scripts/seer doctor --json` |
| List visible app windows | `skills/seer/scripts/seer windows --json` |
| Capture an exact visible window | `skills/seer/scripts/seer capture --window-id <id> --json` |
| Inspect exposed UI text and controls | `skills/seer/scripts/seer inspect --window-id <id> --source ax --json` |
| Assert visible text or a control state | `skills/seer/scripts/seer assert --window-id <id> --text "Save" --json` |
| Verify against a named baseline | `skills/seer/scripts/seer verify <current.png> <name> --json` |
| Summarize saved verification evidence | `skills/seer/scripts/seer report <result.json-or-bundle> --out <summary.md> --json` |
| Collect minimal environment diagnostics | `skills/seer/scripts/seer diagnostics --json` |
| Wait for an exact window to become visually stable | `skills/seer/scripts/seer wait --stable --window-id <id> --timeout 10 --interval 0.25 --stable-for 1 --json` |
| Watch for a transient change | `skills/seer/scripts/seer live --window-id <id> --duration 5 --fail-on-change --json` |
| Record a short app flow | `bash skills/seer/scripts/record_app_window.sh --duration 3` |
| Summarize a recording | `bash skills/seer/scripts/summarize_video.sh <video.mov> --sheet --gif` |

Use `--help` on the CLI or a subcommand for complete options. `windows` returns a session-scoped native `window_id`; it survives window movement and reordering, but becomes stale when the window closes or is recreated. The 1-based `index` remains informational. `capture --process` remains a compatibility fallback that captures the process's first window. Capture validates a fresh temporary PNG with the active `python3` and Pillow before atomically replacing the requested output; a failed capture or validation leaves an existing output file unchanged. Pillow is required for capture validation, image comparison, and annotation; ffmpeg and ffprobe are optional unless you use video workflows.

`doctor` reports the frontmost process separately from the visible-window Accessibility probe: `frontmost_process` is its own field, while the probe result is reported by `capabilities.window_query.authorized`. A false result means Seer could not confirm accessible visible-window access; it does not by itself distinguish a permission denial from the absence of a visible window. Screen Recording permission is checked when capture runs.

Exact-ID capture checks that the window is on-screen before and after capture. This prevents macOS from returning cached pixels for a closed window as a successful new capture. Minimized or hidden windows must be made visible and rediscovered first.

### Semantic inspection

Seer 0.7 adds explicit Accessibility-tree queries and optional macOS Vision OCR. `inspect` and `assert` allow 30 seconds by default; semantic `wait` allows 10 seconds. Use `--source ocr` to opt in, and allow a longer budget such as `--timeout 60` for OCR or a cold helper build. Vision confidence is evidence strength, not a guarantee that recognized text is exact. See the [agent workflow](docs/seer-agent-loop.md) for examples and evidence limits.

## Advanced workflows

- `record_screen.sh`: full-display or region recording, including manual-stop ffmpeg capture.
- `capture_app_window.sh` and `loop_compare.sh`: lower-level capture and visual-loop commands used by the unified CLI.
- `extract_frames.sh`: fixed-FPS frame extraction.
- `mockup_ui.sh` and `annotate_image.py`: screenshot annotations; run `annotate_image.py --spec-help` for the JSON schema.
- `excalidraw_from_text.py`: natural-language-to-Excalidraw wireframes. See [Excalidraw wireframing](docs/excalidraw-wireframing.md).
- `type_into_app.sh`: explicit, state-changing typing through System Events.

### Excalidraw examples

| Generated sign-in wireframe | Explicit library components |
| --- | --- |
| ![Generated sign-in wireframe](assets/excalidraw-auth-sign-in.png) | ![Generated library components](assets/excalidraw-library-components.png) |

See [Visual loop internals](docs/visual-loop.md) for the underlying image metrics.

## Artifact layout

```text
.seer/
├── capture/      window screenshots
├── live/         per-run observations and optional selected PNGs
├── record/       recordings, frames, contact sheets, and GIFs
├── mockup/       annotated screenshots and specs
├── excalidraw/   generated .excalidraw scenes
└── loop/
    ├── baselines/
    ├── latest/
    ├── history/
    ├── diffs/
    ├── reports/
    └── runs/         per-run evidence bundles
```

Set `SEER_OUT_DIR` to change the output root or `SEER_LOOP_DIR` to change only visual-verification storage. Add `.seer/` to the target project's `.gitignore` unless you intentionally version its baselines.

Use `report` for a Markdown summary and add `--export <archive.zip>` to explicitly export a verified comparison bundle. A generated summary retains the original verdict; generating it does not make a failed verification pass. See [evidence management](docs/evidence-management.md) for exports, retention, cleanup, and privacy-minimal diagnostics, and the [JSON contract](docs/json-contract.md) for schemas and compatibility.

## Permissions and troubleshooting

- `error: window not found`: start the app, check its process name, and ensure it has a visible window.
- Empty or black capture: grant Screen Recording permission to the terminal running the agent.
- Wrong or stale window: rerun `windows --json`, then pass the returned `window_id` to `capture`.
- Typing fails: grant Accessibility and Automation → System Events permissions.
- Capture or diff reports missing Pillow: install it in the active `python3` environment used by Seer.

## v0.10 release and validation

See the [v0.10.0 release notes](docs/releases/v0.10.0.md), [Live validation record](docs/v0.10-validation.md), and [compatibility matrix](docs/compatibility.md) for installation and test coverage. The v0.9 [Codex installer and MCP checks](docs/v0.9-validation.md#codex-install-and-update-follow-up) and [Claude Code comparison task](docs/v0.9-validation.md#claude-code-host-follow-up) both verified baseline preservation. Prior [v0.8 MCP](docs/v0.8-validation.md), [v0.7 Accessibility/OCR](docs/v0.7-validation.md), [v0.6](docs/v0.6-validation.md), and [v0.5](docs/v0.5-validation.md) records retain their original scope.

## Roadmap

The [roadmap](docs/roadmap.md) starts with observing transient changes in Live. The next milestones turn a demonstrated problem into a repeatable check, compare fresh runs across builds and explore related user flows.

## Development

```bash
python3 -m venv .local/venv
source .local/venv/bin/activate
python3 -m pip install pillow
python3 -m unittest discover -s tests -v
python3 skills/seer/scripts/test_excalidraw.py
```

Keep the virtual environment active because tests also run standalone shell scripts that look up `python3` on `PATH`. A Pillow-only install skips JSON Schema and MCP tests. Add `jsonschema>=4,<5` for schema checks, or install `skills/seer/scripts/requirements-mcp.txt` in a Python 3.10+ environment for both suites. CI runs the base suite with schema checks on Python 3.9 and the full suite on Python 3.13.

Shell scripts are checked on macOS CI. Claude packaging can be validated locally with:

```bash
claude plugin validate --strict .
```

## License

MIT
