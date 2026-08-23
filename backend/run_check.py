"""
Upload one video, wait for the pipeline, print the consistency report.

Replaces the PowerShell upload/poll/inspect sequence, which was fragile: an
empty HTTP response there produced an unparseable object, a blank status line
and a loop with no exit, so a dead server looked like a slow one. Here a bad
response says so and stops.

Reads result.json from disk with --offline instead of re-running, so the same
formatting can be applied to a result already fetched.

Usage
-----
    python run_check.py                       # uploads ../IMG_7718.mov
    python run_check.py --video ../Roger.mp4
    python run_check.py --offline             # re-print the saved result.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Optional: this script is also run from outside backend/ to re-print a saved
# result, where the project modules are not importable. Without scorer the
# report simply omits the baseline note rather than asserting one.
try:
    import scorer
except ImportError:
    scorer = None

BASE = "http://localhost:8000"


def fail(message: str) -> "NoReturn":  # type: ignore[valid-type]
    print(f"\nSTOPPED: {message}", file=sys.stderr)
    raise SystemExit(1)


def get_json(url: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        fail(f"{url} returned HTTP {e.code}: {e.read().decode('utf-8')[:300]}")
    except urllib.error.URLError as e:
        fail(f"cannot reach {url} ({e.reason}). Is uvicorn running in the "
             f"other terminal, started from inside backend/?")


def upload(video: Path) -> str:
    """Multipart POST built by hand so the script needs no third-party deps."""
    if not video.exists():
        fail(f"no such file: {video.resolve()}")

    boundary = "----swingscore-run-check"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{video.name}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    body = head + video.read_bytes() + tail

    req = urllib.request.Request(
        f"{BASE}/api/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            payload = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        fail(f"upload returned HTTP {e.code}: {e.read().decode('utf-8')[:300]}\n"
             f"         The real traceback is in the uvicorn console, not here.")
    except urllib.error.URLError as e:
        fail(f"cannot reach {BASE} ({e.reason}). Is uvicorn running?")

    task_id = payload.get("task_id")
    if not task_id:
        fail(f"upload succeeded but returned no task_id: {payload}")
    return task_id


def wait(task_id: str, limit: int = 400) -> None:
    """Poll until terminal. A bounded loop, so a stuck task ends the run."""
    last = None
    for _ in range(limit):
        s = get_json(f"{BASE}/api/task/{task_id}")
        line = f"{s['status']} / {s['stage']} / {s['progress']}"
        if line != last:
            print(f"  {line}")
            last = line
        if s["status"] == "failed":
            fail(f"pipeline failed at [{s['stage']}]: {s.get('error_message')}")
        if s["status"] == "completed":
            return
        time.sleep(2)
    fail(f"still running after {limit} polls")


def num(value, places: int = 2) -> str:
    return "-" if value is None else f"{value:.{places}f}"


def report(result: dict) -> None:
    swings = result["swings"]
    consistency = result.get("consistency") or {}
    pairwise = consistency.get("pairwise", {})
    to_ref = consistency.get("to_reference", {})
    matrix = consistency.get("matrix", {})

    ref_ids = {s["error_analysis"].get("reference_id", "?") for s in swings}
    print("\n" + "=" * 72)
    print(f"reference   {', '.join(sorted(ref_ids))}")
    print(f"swings      {result['swing_count']}   "
          f"consistency_score {num(result.get('consistency_score'))}")
    print("=" * 72)

    print("\nPER SWING")
    print(f"  {'#':<3}{'frames':<14}{'peak':<7}{'to_ref':>9}{'kalman':>9}"
          f"   max deviation")
    for s in swings:
        e = s["error_analysis"]
        md = e.get("max_deviation") or {}
        st = s.get("state_estimation") or {}
        print(f"  {s['swing_index']:<3}"
              f"{str(s['frame_range']):<14}{str(s.get('peak_frame')):<7}"
              f"{num(e.get('dtw_distance')):>9}"
              f"{num(st.get('kalman_rmse'), 4):>9}"
              f"   {md.get('joint')} {num(md.get('value'))} "
              f"at path {md.get('path_index')}")

    if matrix:
        print("\nPAIRWISE MATRIX (swing to swing)")
        keys = sorted(matrix, key=int)
        print("      " + "".join(f"{k:>9}" for k in keys))
        for a in keys:
            row = matrix[a]
            cells = "".join(
                f"{'.':>9}" if b == a else f"{num(row.get(b)):>9}" for b in keys
            )
            print(f"  {a:<4}{cells}")

    print("\nTWO DIFFERENT QUESTIONS")
    print(f"  repeatability   pairwise    n={pairwise.get('n')}  "
          f"mean {num(pairwise.get('mean'))}  cv {num(pairwise.get('cv'), 4)}")
    print(f"  accuracy        to_ref      n={to_ref.get('n')}  "
          f"mean {num(to_ref.get('mean'))}  cv {num(to_ref.get('cv'), 4)}")
    print("\n  Repeatability holds regardless of the reference. Accuracy is only")
    print("  as good as the reference is, and the shipped reference is one")
    print("  recorded stroke that was never verified as correct technique.")

    source = (result.get("video_meta") or {}).get("original_filename")
    baseline = None
    if scorer is not None:
        for s in swings:
            frames = s.get("frame_range") or [None, None]
            if scorer.is_reference_swing(
                s.get("error_analysis"), source, frames[0], frames[1]
            ):
                baseline = s["swing_index"]
                break
    if baseline is not None:
        print(f"  Swing {baseline} is the stroke the reference was cut from, so its")
        print("  to_ref is near zero by construction and is not a score.")

    print("\nCONTROL OUTPUT")
    for s in swings:
        targets = (s.get("control_output") or {}).get("mpc_targets") or {}
        parts = [
            f"{j} {num(v.get('current_deviation'))}"
            f"->{num(v.get('recommended_correction'))}"
            for j, v in targets.items()
        ]
        print(f"  swing {s['swing_index']}: " + "   ".join(parts))
    print("=" * 72)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default="../IMG_7718.mov")
    ap.add_argument("--out", default="result.json")
    ap.add_argument("--offline", action="store_true",
                    help="Skip the run and re-print the saved result file.")
    args = ap.parse_args()

    out = Path(args.out)

    if not args.offline:
        health = get_json(f"{BASE}/health")
        print(f"server ok: {health}")

        task_id = upload(Path(args.video))
        print(f"task_id {task_id}")
        wait(task_id)

        result = get_json(f"{BASE}/api/result/{task_id}")
        out.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"saved {out} ({out.stat().st_size:,} bytes)")
    else:
        if not out.exists():
            fail(f"{out} does not exist; run without --offline first")
        result = json.loads(out.read_text(encoding="utf-8"))

    report(result)


if __name__ == "__main__":
    main()