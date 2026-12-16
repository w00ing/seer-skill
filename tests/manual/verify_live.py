#!/usr/bin/env python3
"""Opt-in single-window Live evaluation. No user windows, input events or baselines."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import select
import subprocess
import sys
import tempfile
import time

from PIL import Image
from verify_v07 import session_lock_state

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "skills/seer/scripts/seer"
CASES = ("clean", "stale-100", "stale-220", "stale-400", "interrupted")
RULE = ["--transition", "4,4,312,62", "4,74,312,62", "--max-diff-percent", "2",
        "--duration", "1.15", "--max-gap-ms", "150"]


def line(process, pipe, timeout):
    if not select.select([pipe], [], [], timeout)[0]:
        raise RuntimeError("timed out waiting for fixture or stream acknowledgement")
    text = pipe.readline().strip()
    if not text:
        raise RuntimeError("unexpected end of output from process " + str(process.pid))
    return text


def send(fixture, command):
    print(command, file=fixture.stdin, flush=True)
    return line(fixture, fixture.stdout, 5)


def validate_images(data):
    entries = {}
    for item in data["images"]:
        path = Path(item["path"])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
        with Image.open(path) as image:
            assert list(image.size) == data["regions_pixels"][item["region"]][2:]
            entries[item["role"], item["region"]] = image.tobytes()
    if data["reason"] == "stale_content":
        assert entries["event", 0] != entries["first", 0]
        # The fixture's antialiasing may vary across redraws. Check the same
        # threshold as the rule instead of requiring byte-identical glyphs.
        old, new = entries["first", 1], entries["event", 1]
        differences = sum(old[i:i + 4] != new[i:i + 4] for i in range(0, len(old), 4))
        assert differences * 100 <= len(old) // 4 * data["condition"]["max_diff_percent"]
        assert entries["last", 1] != entries["first", 1]


def trial(work, fixture, case, onset_ms, save):
    ready = send(fixture, "reset").split()
    assert len(ready) == 2 and ready[0] == "ready" and int(ready[1]) > 0
    window = ready[1]
    time.sleep(0.10)
    args = [sys.executable, str(CLI), "live", "--window-id", window, *RULE, "--json"]
    if save:
        args.append("--save-frames")
    env = os.environ.copy()
    for key in ("SEER_LOOP_DIR", "SEER_OUT_DIR", "SEER_TMP_DIR"):
        env.pop(key, None)
    with subprocess.Popen(args, cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as process:
        try:
            started = line(process, process.stderr, 55)
            if started != "seer live: observing window " + window:
                raise RuntimeError(started[:200])
            time.sleep(onset_ms / 1000)
            if case == "interrupted":
                assert send(fixture, "hide") == "hidden"
                update_ms = None
            else:
                command = "clean 220" if case == "clean" else case.replace("-", " ")
                update = send(fixture, command).split()
                assert update[0] == "updated"
                update_ms = float(update[1])
            stdout, _ = process.communicate(timeout=55)
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)
    data = json.loads(stdout)
    status = data["status"]
    assert data["operation"] == "live" and process.returncode == {"pass": 0, "fail": 1, "error": 2}[status]
    reason = data.get("reason")
    coverage = data.get("coverage", {})
    if "artifacts" in data:
        report = Path(data["artifacts"]["report"])
        assert report.is_relative_to(work) and json.loads(report.read_text()) == data
        assert data["window_id"] == int(window)
        if save:
            validate_images(data)
        else:
            assert not list(report.parent.glob("*.png"))
    if case == "clean":
        correct = status == "pass" and reason == "transition_observed" and coverage.get("complete") is True
    elif case == "interrupted":
        correct = status == "error" and coverage.get("complete") is False
    else:
        correct = (status == "fail" and reason == "stale_content"
                   and data["first_violation"]["changed"] == [True, False]
                   and data["final_changed"] == [True, True])
    return {"case": case, "onset_ms": onset_ms, "fixture_update_ms": update_ms, "status": status,
            "reason": reason, "correct": correct, "coverage": coverage, "size": data.get("size"),
            "first_violation": data.get("first_violation"), "artifacts": data.get("artifacts"),
            "error": data.get("error")}


async def mcp_smoke(work, fixture):
    from mcp import Client, StdioServerParameters

    env = {k: v for k, v in os.environ.items() if not k.startswith("SEER_")}
    server = StdioServerParameters(command=sys.executable, cwd=str(work), env=env,
        args=[str(CLI.with_name("seer_mcp.py")), "--project-root", str(work)])
    window = send(fixture, "reset").split()[1]
    args = ["live", "--window-id", window, "--fail-on-change", "--duration", "1"]
    async with Client(server, read_timeout_seconds=70) as client:
        help_result = await client.call_tool("seer_help", {"command": "live"})
        assert "--transition" in help_result.content[0].text

        async def check(expected):
            response = await client.call_tool("seer_run", {"arguments": args})
            body = response.structured_content
            assert json.loads(response.content[0].text) == body
            assert response.is_error == (expected == "error")
            assert body["operation"] == "live" and body["status"] == expected, body.get("reason")
            if expected != "error":
                assert json.loads(Path(body["artifacts"]["report"]).read_text()) == body
            return body

        await check("pass")
        # No application input. Change only the fixture via its private stdin.
        changing = asyncio.create_task(check("fail"))
        while not changing.done():
            await asyncio.to_thread(send, fixture, "stale 100")
            await asyncio.to_thread(send, fixture, "reset")
            await asyncio.sleep(0.12)
        assert (await changing)["reason"] == "change_detected"
        assert send(fixture, "hide") == "hidden"
        await asyncio.sleep(0.15)
        assert (await check("error"))["error"]["code"] == "window_unavailable"
    return ["pass", "fail", "error"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=30, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--output", type=Path, default=ROOT / ".seer/qa")
    parser.add_argument("--mcp", action="store_true", help="Also check Live through an isolated stdio MCP client")
    args = parser.parse_args()
    if sys.platform != "darwin" or session_lock_state()[0] == "locked":
        raise SystemExit("Requires an unlocked macOS desktop")
    args.output.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="live-", dir=args.output.resolve()))
    print(work, flush=True)
    binary = work / "SeerWindowFixture"
    subprocess.run(["xcrun", "swiftc", str(ROOT / "tests/manual/window_fixture.swift"), "-o", str(binary)],
                   check=True, timeout=60)
    rows = []
    rng = random.Random(10)
    report = {"macos": platform.mac_ver()[0], "arch": platform.machine(), "python": platform.python_version(),
              "rule": RULE, "repetitions": args.repetitions, "rows": rows}
    with subprocess.Popen([str(binary), "--live"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, cwd=work) as fixture:
        try:
            assert line(fixture, fixture.stdout, 10).startswith("ready ")
            for repeat in range(args.repetitions):
                for case in rng.sample(CASES, len(CASES)):
                    save = repeat == 0 and case in ("clean", "stale-220")
                    row = trial(work, fixture, case, rng.randint(140, 330), save)
                    rows.append(row)
                    with (work / "trials.jsonl").open("a") as output:
                        print(json.dumps(row), file=output)
                    if not row["correct"]:
                        print("Unexpected", case, row["status"], row["reason"], row["coverage"], flush=True)
                print(len(rows), "trials,", sum(r["correct"] for r in rows), "correct", flush=True)
            if args.mcp:
                report["mcp"] = asyncio.run(mcp_smoke(work, fixture))
        finally:
            try:
                fixture.communicate("quit\n", timeout=5)
            except subprocess.TimeoutExpired:
                fixture.kill()
                fixture.communicate()
    report["counts"] = {case: dict(Counter(r["status"] for r in rows if r["case"] == case)) for case in CASES}
    report["false_passes"] = sum(r["status"] == "pass" and r["case"] != "clean" for r in rows)
    report["correct"] = sum(r["correct"] for r in rows)
    (work / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}))
    return 0 if all(r["correct"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
