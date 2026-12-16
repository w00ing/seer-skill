"""Bounded single-window observations. Only the sampled pixels determine a verdict."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

import ui_inspect as native
from result_guidance import with_guidance
from ui_inspect import InspectionError

MAX_EVENTS = 128


def _condition(args):
    def require(ok, message):
        if not ok:
            raise InspectionError("invalid_arguments", message)

    require(0.25 <= args.duration <= 30, "--duration must be between 0.25 and 30 seconds")
    require(args.duration < args.timeout <= 120, "--timeout must exceed --duration and be at most 120 seconds")
    require(20 <= args.max_gap_ms <= 1000, "--max-gap-ms must be between 20 and 1000")
    require(0 <= args.max_diff_percent < 100, "--max-diff-percent must be finite and in [0, 100)")
    require(not (args.region and args.transition), "--region cannot be combined with --transition")
    require(not args.ocr or args.save_frames, "--ocr requires explicit --save-frames")
    regions = args.transition or ([args.region] if args.region else [])
    if args.transition:
        (x, y, w, h), (a, b, c, d) = regions
        require(x + w <= a or a + c <= x or y + h <= b or b + d <= y,
                "transition regions must not overlap")
    return {
        "mode": "transition" if args.transition else "unchanged" if args.fail_on_change else "observe",
        "duration_ms": round(args.duration * 1000),
        "max_diff_percent": args.max_diff_percent,
        "max_gap_ms": args.max_gap_ms,
        "regions_points": [list(rect) for rect in regions],
    }


def _require(valid):
    if not valid:
        raise InspectionError("invalid_subprocess_output", "inconsistent native live observations")


def _geometry(document, condition):
    width, height, scale = (document.get(k) for k in ("width", "height", "scale"))
    _require(all(type(v) is int and 0 < v <= 16384 for v in (width, height))
             and width * height <= 12_000_000 and type(scale) in (int, float) and 1 <= scale <= 4)
    pixels = []
    for x, y, w, h in condition["regions_points"]:
        left, top = math.floor(x * scale), math.floor(y * scale)
        right, bottom = math.ceil((x + w) * scale), math.ceil((y + h) * scale)
        _require(0 <= left < right <= width and 0 <= top < bottom <= height)
        pixels.append([left, top, right - left, bottom - top])
    if not pixels:
        pixels = [[0, 0, width, height]]
    _require(document.get("regions") == pixels)
    return pixels


def evaluate(document, window_id, condition):
    """Check the worker trace and retain the first violation even after recovery."""
    _require(document.get("source") == "ScreenCaptureKit" and type(document.get("window_id")) is int
             and document["window_id"] == window_id)
    regions = _geometry(document, condition)
    areas = [w * h for _, _, w, h in regions]
    limits = [condition["max_diff_percent"] * area for area in areas]
    rows = document.get("samples")
    _require(isinstance(rows, list) and 0 < len(rows) <= 4096)
    issue = document.get("issue")
    _require(issue is None or isinstance(issue, str) and bool(issue))
    previous_us = -1
    max_gap = frames = event_count = last_index = 0
    state = [False] * len(areas)
    prior = [0] * len(areas)
    events = []
    focus = None
    for index, row in enumerate(rows):
        # Times are monotonic display times relative to the first complete frame.
        # [us] is an explicit idle signal. A frame adds (initial, previous) counts per region.
        _require(isinstance(row, list) and len(row) in (1, 1 + 2 * len(areas))
                 and all(type(v) is int and v >= 0 for v in row))
        stamp = row[0]
        _require(previous_us < stamp <= 120_000_000 and previous_us < condition["duration_ms"] * 1000)
        if index == 0:
            _require(len(row) > 1 and not any(row))
        else:
            max_gap = max(max_gap, stamp - previous_us)
        previous_us = stamp
        if len(row) == 1:
            continue
        frames += 1
        last_index = index
        changes, deltas = row[1::2], row[2::2]
        _require(all(c <= area and abs(c - old) <= d <= min(area, c + old)
                     for c, d, old, area in zip(changes, deltas, prior, areas)))
        prior = changes
        changed = [n * 100 > limit for n, limit in zip(changes, limits)]
        if changed != state or any(n * 100 > limit for n, limit in zip(deltas, limits)):
            item = {"sample": index, "at_ms": stamp / 1000, "changed": changed,
                    "pixels_from_first": changes, "pixels_from_previous": deltas}
            if focus is None and changed[0] and not any(changed[1:]):
                focus = item
            if len(events) < MAX_EVENTS:
                events.append(item)
            event_count += 1
        state = changed

    expected_focus = None if focus is None else focus["sample"]
    _require(document.get("focus_index") == expected_focus
             and (expected_focus is None or type(document["focus_index"]) is int))
    issues = [issue] if issue else []
    if previous_us < condition["duration_ms"] * 1000:
        issues.append("short_observation")
    if max_gap > condition["max_gap_ms"] * 1000:
        issues.append("observation_gap")
    mode = condition["mode"]
    violation = focus if mode != "observe" else None
    result = {
        "schema_version": 1, "operation": "live", "source": "ScreenCaptureKit", "window_id": window_id,
        "condition": condition, "regions_pixels": regions, "scale": document["scale"],
        "size": {"width": document["width"], "height": document["height"]},
        "coverage": {"complete": not issues, "issues": issues, "frames": frames,
                     "idle_signals": len(rows) - frames, "elapsed_ms": previous_us / 1000,
                     "max_gap_ms": max_gap / 1000},
        "events": events, "event_count": event_count, "events_truncated": event_count > len(events),
        "first_violation": violation, "final_changed": state,
        "key_samples": {"first": 0, "event": expected_focus, "last": last_index},
    }
    if "accessibility" in document:
        hints = document["accessibility"]
        _require(isinstance(hints, dict) and isinstance(hints.get("registered"), list)
                 and isinstance(hints.get("events"), list) and len(hints["events"]) <= 128
                 and type(hints.get("truncated")) is bool)
        for event in hints["events"]:
            _require(isinstance(event, dict) and event.get("notification") in hints["registered"]
                     and type(event.get("received_ms")) in (float, int) and 0 <= event["received_ms"] <= 120_000)
        result["accessibility"] = hints
    if violation:
        result.update(status="fail", reason="stale_content" if mode == "transition" else "change_detected")
    elif issues:
        code = "window_unavailable" if issue == "window_unavailable" else "insufficient_evidence"
        result.update(status="error", reason="incomplete_observation",
                      error={"code": code, "message": "Live observation incomplete: " + ", ".join(issues)})
    elif mode == "transition" and not all(state):
        result.update(status="fail", reason="transition_incomplete")
    else:
        result.update(status="pass", reason={"observe": "observed", "transition": "transition_observed",
                                            "unchanged": "unchanged"}[mode])
    return with_guidance(result)


def _evidence(stage, destination, result):
    from PIL import Image
    images = []
    for role, index in result["key_samples"].items():
        if index is None:
            continue
        for i, (_, _, width, height) in enumerate(result["regions_pixels"]):
            path = stage / f"{role}-{i}.png"
            _require(not path.is_symlink() and path.is_file())
            try:
                with Image.open(path) as image:
                    _require(image.format == "PNG" and image.size == (width, height))
                    image.verify()
            except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
                raise InspectionError("invalid_subprocess_output", "invalid live evidence PNG") from exc
            images.append({"role": role, "region": i, "sample": index, "path": str(destination / path.name),
                           "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    return images


def _read_text(stage, binary, result, deadline):
    """Run Vision only after capture, against the exact saved pixels."""
    for image in result["images"]:
        path = stage / Path(image["path"]).name
        x, y, width, height = result["regions_pixels"][image["region"]]
        doc = native._run_native(binary, ["ocr", "--image", str(path)], deadline)
        _require(doc.get("source") == "ocr" and doc.get("complete") is True)
        elements = native._normalize_ocr_elements(doc, {
            "scale_x": result["scale"], "scale_y": result["scale"],
            "crop_origin": {"x": x, "y": y}, "ocr_image_size": {"width": width, "height": height},
        })
        image["ocr"] = [{"text": el["value"][:256], "confidence": el["confidence"], "bounds": el["bounds"]}
                        for el in elements[:32]]
        image["ocr_truncated"] = len(elements) > 32 or any(len(el["value"]) > 256 for el in elements)


def observe(args):
    condition = _condition(args)
    if sys.platform != "darwin":
        raise InspectionError("platform_unsupported", "live observation requires macOS 14 or later")
    if args.save_frames:
        try:
            import PIL
        except ImportError as exc:
            raise InspectionError("dependency_missing", "Pillow is required to validate saved live images") from exc

    deadline = time.monotonic() + args.timeout
    root = native._output_root()
    binary = native._get_native_binary(deadline, root)
    config = {"windowID": args.window_id, "durationMS": condition["duration_ms"],
              "threshold": args.max_diff_percent, "regions": condition["regions_points"],
              "saveFrames": args.save_frames, "events": args.events, "axEvents": args.ax_events}
    parent = root / "live"
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / f"run-{uuid.uuid4().hex}"
    with tempfile.TemporaryDirectory(prefix=".live-", dir=parent) as temp:
        stage = Path(temp)
        worker = native._run_process([str(binary), "live", json.dumps(config, allow_nan=False)],
                                     deadline, cwd=stage, forward_stderr=True)
        document = native._parse_worker_result(worker, "live")
        _require(("accessibility" in document) == args.ax_events)
        result = evaluate(document, args.window_id, condition)
        if args.save_frames:
            result["images"] = _evidence(stage, destination, result)
        if args.ocr:
            try:
                _read_text(stage, binary, result, deadline)
            except InspectionError as exc:
                # Optional labels cannot turn a witnessed pixel failure into a success.
                result["ocr_error"] = {"code": exc.code, "message": exc.message}
        result["artifacts"] = {"trace": str(destination / "trace.json"),
                               "report": str(destination / "report.json")}
        # The worker status only describes transport. Persist the actual verdict.
        native._atomic_json(stage / "trace.json", {
            "schema_version": 1, "condition": condition, "verdict": result["status"],
            **{key: document[key] for key in ("window_id", "source", "width", "height", "scale",
                                               "regions", "samples", "focus_index", "issue", "accessibility")
               if key in document},
        })
        native._atomic_json(stage / "report.json", result)
        os.rename(stage, destination)
    return result
