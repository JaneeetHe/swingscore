# backend/overlay.py
"""
Per-swing overlay rendering (README section 3.5).

This is the user-facing overlay. `overlay_debug.py` is a different thing and
stays: it colours by MediaPipe visibility to answer "which landmarks were
guessed", and it renders the whole take. This one colours by deviation from the
reference and renders one clip per swing.

Two decisions, both taken deliberately and both recorded in DEVLOG's Next list
before any of this was written.

COLOUR IS DEVIATION, NOT AN ABSOLUTE ANGLE BAND. README section 3.5 originally
said green/yellow/red by whether an angle sits inside a biomechanical range.
That cannot be drawn honestly here: the reference itself fails those ranges —
trunk by about half — so a video coloured that way would mark the reference
stroke as faulty. Colour therefore comes from the same ladder the report uses,
`scorer.classify_joint`, called with the same per-joint noise floors and
reporting thresholds. The consequence is worth stating plainly: a joint drawn
red on the video is a joint listed in Layer 3, and a joint drawn green is one
the report is silent about. They cannot disagree, because there is one ladder.

ONE CLIP PER SWING, NOT THE WHOLE TAKE. On the two test clips about 74% of
frames belong to no swing at all. Rendering them costs encode time and gives a
viewer minutes of someone walking back to the baseline. The clips are written
as `{task_id}_swing{n}_overlay.mp4` and the URL is derived from that name at
read time, which is why no database column and no migration is needed
(DEVLOG design gap 6 — `create_all` cannot alter tables).

THE INDEX PROBLEM. `trajectory_aligner._dense` drops any frame where some joint
is unusable, so an index into the angle series is NOT a frame offset. The DTW
path, the deviation curve, `anchor.user_frame_offsets` and `anchor.peak_by_joint`
are all in that dense index space. Drawing them at the wrong frames is the exact
failure this module is meant to make visible, so it must not commit it itself:
`kept_offsets` carries the mapping. When it is absent the renderer falls back to
identity AND SAYS SO ON THE VIDEO, because a silent fallback here is
indistinguishable from correct output on the one clip where it happens to hold.

WHAT IS FILTERED AND WHAT IS NOT. The skeleton is drawn from the 2D normalised
landmarks, which are raw — the Kalman bank runs on the 3D world coordinates
only. The angle numbers come from `state_estimation["filtered_trajectories"]`,
which is the filtered series the report and DTW both consume. So the drawn
limbs jitter slightly more than the numbers beside them do. The footer says
this on every frame rather than leaving a viewer to assume the skeleton is what
was measured.

Usage from the pipeline:

    import overlay
    results = overlay.render_swing_overlays(
        video_path, filtered_frames, fps, swing_payloads, OUTPUT_DIR, task_id
    )

Standalone, against an already-analysed task:

    python backend/overlay.py --task <task_id>
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import cv2
import numpy as np

import scorer
from analyzer import analysis_resize, open_video
from swing_analysis import ContactAnchor

# --------------------------------------------------------------------------
# Naming
#
# The filename is a pure function of task id and swing index, which is what
# lets models.Swing.to_dict derive the URL at read time instead of storing it.
# Same argument as Task.summary_detail: a stored copy is a second source of
# truth that can fall out of step, and adding the column would need a migration.
# --------------------------------------------------------------------------

FILENAME = "{task_id}_swing{index}_overlay.mp4"


def overlay_filename(task_id: str, swing_index: int) -> str:
    return FILENAME.format(task_id=task_id, index=swing_index)


def overlay_path(output_dir: Path, task_id: str, swing_index: int) -> Path:
    return Path(output_dir) / overlay_filename(task_id, swing_index)


def overlay_url(task_id: str, swing_index: int) -> str:
    """URL under the /outputs StaticFiles mount declared in main.py."""
    return f"/outputs/{overlay_filename(task_id, swing_index)}"


# --------------------------------------------------------------------------
# Drawing constants
# --------------------------------------------------------------------------

FONT = cv2.FONT_HERSHEY_SIMPLEX

# BGR. One colour per verdict from scorer.classify_joint, including the two
# that are never published — a viewer needs to see that a joint was measured
# and withheld, otherwise silence reads as approval.
VERDICT_COLOUR = {
    "clear": (58, 58, 200),        # red    — reported as a fault
    "marginal": (30, 165, 220),    # amber  — reported, close to the noise
    "saturated": (150, 70, 150),   # violet — direction only
    "sub_threshold": (170, 140, 80),  # blue  — measured, withheld by policy
    "noise": (95, 170, 95),        # green  — indistinguishable from reference
}
VERDICT_WORD = {
    "clear": "off",
    "marginal": "maybe off",
    "saturated": "off, size unknown",
    "sub_threshold": "small, not reported",
    "noise": "matches",
}

INK = (32, 32, 32)
PAPER = (238, 240, 238)
FAINT = (140, 150, 145)

# The right-side chain the analysis uses. Not the full 33-point skeleton: the
# extra points carry no information here and make the colour harder to read.
BONES = [
    ("right_shoulder", "right_elbow"),
    ("right_elbow", "right_wrist"),
    ("right_shoulder", "right_hip"),
    ("right_hip", "right_knee"),
    ("right_knee", "right_ankle"),
]

# Where each measured angle gets labelled. trunk is a rotation between the hip
# and shoulder lines rather than a three-point chain, so it is anchored at the
# hip — the landmark it is most legible next to.
LABEL_AT = {
    "elbow": "right_elbow",
    "shoulder": "right_shoulder",
    "knee": "right_knee",
    "trunk": "right_hip",
}

STRIP_FRACTION = 0.055  # timeline strip height, as a fraction of frame height


# --------------------------------------------------------------------------
# Index mapping and per-frame deviation
# --------------------------------------------------------------------------


def frame_offset_map(
    kept_offsets: Optional[Sequence[int]], window_length: int
) -> List[int]:
    """
    Dense series index -> frame offset within the swing window.

    `kept_offsets` comes from trajectory_aligner and lists which frames of the
    window survived the all-joints-usable filter. Identity when it is missing,
    which is correct only for a window that lost no frames.
    """
    if kept_offsets:
        return [int(o) for o in kept_offsets]
    return list(range(window_length))


def deviation_by_frame(
    alignment_path: Sequence[Sequence[int]],
    deviation_curve: Dict[str, Sequence[float]],
    index_map: Sequence[int],
    window_length: int,
) -> Dict[str, List[Optional[float]]]:
    """
    Collapse the DTW path's per-step deviations onto video frames.

    A warping path can visit the same user index several times, so a frame can
    carry several deviation values. The signed extremum is kept, matching
    `swing_analysis.signed_extremum` — taking a mean here would smooth the peak the
    report quotes, and the video would then disagree with Layer 2 about how big
    the largest difference was.

    Frames that no path step maps onto, and frames dropped before alignment,
    get None. They are drawn in a neutral colour rather than being given a
    neighbour's value.
    """
    out: Dict[str, List[Optional[float]]] = {
        joint: [None] * window_length for joint in deviation_curve
    }
    for step, pair in enumerate(alignment_path):
        dense_index = int(pair[0])
        if dense_index >= len(index_map):
            continue
        frame_offset = index_map[dense_index]
        if not (0 <= frame_offset < window_length):
            continue
        for joint, curve in deviation_curve.items():
            if step >= len(curve):
                continue
            value = float(curve[step])
            current = out[joint][frame_offset]
            if current is None or abs(value) > abs(current):
                out[joint][frame_offset] = value
    return out


def verdict_for(joint: str, deviation: Optional[float]) -> Optional[str]:
    """
    The report's own ladder, called on a single frame's deviation.

    scorer.classify_joint is used rather than re-deriving the thresholds here.
    Duplicating them would let the video and the report drift apart on a
    threshold change, and the whole point of colouring by deviation is that
    they cannot.

    `saturated` is never produced from this path: saturation is a property of
    the MPC solution, not of a raw deviation, so a frame colour cannot claim it.
    """
    if deviation is None:
        return None
    return scorer.classify_joint(joint, {"current_deviation": float(deviation)})[
        "verdict"
    ]


def phase_at(offset: int, contact_window: Optional[Sequence[int]]) -> str:
    """
    Coarse phase label, derived from the contact window and nothing else.

    The reference file carries an `advisory_phases` field, but nothing reads it
    (DEVLOG design gap 15) and it has not been validated, so inventing three
    phase boundaries from it would be presenting a guess as a measurement. The
    contact window is the one piece of phase information the pipeline actually
    computes.
    """
    if not contact_window:
        return "phase not located"
    first, last = contact_window
    if offset < first:
        return "backswing"
    if offset > last:
        return "follow-through"
    return "CONTACT"


# --------------------------------------------------------------------------
# Primitives
# --------------------------------------------------------------------------


def _text(img, string, org, scale, colour, weight=2):
    """Outlined text — readable over both a bright court and a dark hall."""
    cv2.putText(img, string, org, FONT, scale, INK, weight + 4, cv2.LINE_AA)
    cv2.putText(img, string, org, FONT, scale, colour, weight, cv2.LINE_AA)


def _strip(
    width: int,
    height: int,
    window_length: int,
    contact_window: Optional[Sequence[int]],
    speed_peak_offset: Optional[int],
    joint_peaks: Dict[str, int],
    playhead: int,
) -> np.ndarray:
    """
    A timeline of the swing along the bottom of the frame.

    This exists for one reason. A contact window that has landed in the wrong
    phase produces confident, wrong corrections, and there is no other view in
    which that is visible — the numbers underneath look the same either way. On
    IMG_7704 swing 0 the window sat 46.5 frames from the swing's fastest frame
    and the report still published four recommendations. Here the shaded block
    and the white tick are drawn on the same axis, so the gap between them is
    the first thing a viewer sees.
    """
    strip = np.full((height, width, 3), 40, dtype=np.uint8)

    def to_x(offset: float) -> int:
        if window_length <= 1:
            return 0
        return int(round(offset / (window_length - 1) * (width - 1)))

    if contact_window:
        x0, x1 = to_x(contact_window[0]), to_x(contact_window[1])
        cv2.rectangle(strip, (x0, 0), (max(x1, x0 + 2), height), (90, 90, 90), -1)
        _text(strip, "contact window", (x0 + 6, height - 8), 0.42, PAPER, 1)

    # Each joint's own deviation peak, in that joint's verdict colour is not
    # available here, so they share one mark. Position is the information.
    for joint, offset in (joint_peaks or {}).items():
        x = to_x(offset)
        cv2.line(strip, (x, height - 10), (x, height), (200, 200, 200), 2)

    if speed_peak_offset is not None:
        x = to_x(speed_peak_offset)
        cv2.line(strip, (x, 0), (x, height), PAPER, 3)
        _text(strip, "fastest frame", (min(x + 8, width - 190), 18), 0.45, PAPER, 1)

    x = to_x(playhead)
    cv2.line(strip, (x, 0), (x, height), (60, 200, 255), 3)
    return strip


# --------------------------------------------------------------------------
# One frame
# --------------------------------------------------------------------------


def draw_frame(
    img: np.ndarray,
    record: dict,
    angles: Dict[str, Optional[float]],
    deviations: Dict[str, Optional[float]],
    hud: Sequence[str],
    footer: str,
    peaks_here: Sequence[str],
) -> np.ndarray:
    """Annotate one already-resized BGR frame. Returns a new image."""
    img = img.copy()
    h, w = img.shape[:2]
    s = h / 1080.0  # every size below is expressed at 1080p and scaled

    points = {}
    if record.get("detected") and record.get("joints"):
        for name, joint in record["joints"].items():
            # joints store x = x_norm * (w/h) and y = y_norm, so pixels come
            # back by multiplying BOTH by the frame height.
            points[name] = (int(joint["x"] * h), int(joint["y"] * h))

    for a, b in BONES:
        if a in points and b in points:
            cv2.line(img, points[a], points[b], INK, int(7 * s), cv2.LINE_AA)
            cv2.line(img, points[a], points[b], PAPER, int(3 * s), cv2.LINE_AA)

    for name, point in points.items():
        cv2.circle(img, point, int(7 * s), PAPER, -1, cv2.LINE_AA)
        cv2.circle(img, point, int(7 * s), INK, int(2 * s), cv2.LINE_AA)

    # The four measured angles, each at its own landmark.
    for joint, landmark in LABEL_AT.items():
        if landmark not in points:
            continue
        angle = angles.get(joint)
        deviation = deviations.get(joint)
        verdict = verdict_for(joint, deviation)
        colour = VERDICT_COLOUR.get(verdict, FAINT)

        x, y = points[landmark]
        cv2.circle(img, (x, y), int(13 * s), colour, -1, cv2.LINE_AA)
        cv2.circle(img, (x, y), int(13 * s), INK, int(2 * s), cv2.LINE_AA)

        label = f"{joint} {angle:.0f}" if angle is not None else f"{joint} --"
        if deviation is not None:
            label += f"  {deviation:+.1f} vs ref"
        _text(img, label, (x + int(22 * s), y - int(10 * s)), 0.72 * s, colour,
              max(1, int(2 * s)))

        if joint in peaks_here:
            cv2.circle(img, (x, y), int(26 * s), colour, int(3 * s), cv2.LINE_AA)
            _text(img, "largest difference", (x + int(22 * s), y + int(24 * s)),
                  0.58 * s, colour, max(1, int(2 * s)))

    y = int(52 * s)
    for line in hud:
        if not line:
            continue
        colour = VERDICT_COLOUR["clear"] if line.startswith("!") else PAPER
        _text(img, line.lstrip("! "), (int(28 * s), y), 0.85 * s, colour,
              max(1, int(2 * s)))
        y += int(46 * s)

    _text(img, footer, (int(28 * s), h - int(18 * s)), 0.52 * s, FAINT,
          max(1, int(1 * s)))
    return img


# --------------------------------------------------------------------------
# Encoding
#
# OpenCV's mp4v writes MPEG-4 Part 2, which browsers will not play in a <video>
# element — the file downloads fine and then shows a black box, which looks
# like a rendering bug and is not one. avc1 is tried first and is available
# only in some OpenCV builds, so the result is checked rather than assumed, and
# ffmpeg is used to transcode when it is on PATH.
# --------------------------------------------------------------------------

CODECS = ["avc1", "H264", "mp4v"]
BROWSER_SAFE = {"avc1", "H264"}


def probe_codec(fps: float, size) -> str:
    """
    Find a codec that actually encodes, by encoding.

    isOpened() IS NOT A RELIABLE TEST. On a Windows opencv-python build with no
    OpenH264 DLL present, requesting avc1 prints "[libopenh264] Unable to
    create encoder" to stderr, returns an opened writer, accepts every frame,
    and produces a file with no video in it. The return value and the log
    disagree, and only the log is right.

    So each candidate is given three real frames at the real output size and
    the resulting file is measured. A codec that encoded nothing leaves a bare
    container of a few hundred bytes; a codec that worked leaves several
    kilobytes even for black frames. The threshold is deliberately loose —
    this separates "nothing at all" from "something", not good from bad.

    Probing once per render rather than per swing: the answer depends on the
    build and the frame size, neither of which changes between swings.
    """
    # Noise, not black. Every codec compresses a black frame to almost
    # nothing, so a working encoder and a broken one produce files of similar
    # size and the probe cannot tell them apart.
    rng = np.random.default_rng(0)
    frame = rng.integers(0, 255, (size[1], size[0], 3), dtype=np.uint8)
    for codec in CODECS:
        temp = Path(tempfile.gettempdir()) / f"swingscore_probe_{codec}.mp4"
        temp.unlink(missing_ok=True)
        writer = cv2.VideoWriter(
            str(temp), cv2.VideoWriter_fourcc(*codec), fps or 30.0, size
        )
        opened = writer.isOpened()
        if opened:
            for _ in range(3):
                writer.write(frame)
        writer.release()
        produced = temp.stat().st_size if temp.exists() else 0
        temp.unlink(missing_ok=True)
        if opened and produced > 20000:
            return codec
    raise RuntimeError(
        f"No codec on this OpenCV build produced a file; tried {CODECS}"
    )


def _open_writer(path: Path, fps: float, size, codec: str) -> cv2.VideoWriter:
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*codec), fps or 30.0, size
    )
    if not writer.isOpened():
        writer.release()
        raise RuntimeError(f"Could not open writer for {path} with {codec}")
    return writer


# Sample-entry fourccs, in the order of preference they would appear.
SAMPLE_ENTRIES = [b"avc1", b"hvc1", b"hev1", b"mp4v", b"mjpg", b"MJPG"]


def actual_codec(path: Path) -> Optional[str]:
    """
    The codec written INTO the file, read from its sample description box.

    Not the same question as "which fourcc was requested", and the two can
    disagree. On a build without OpenH264, asking for avc1 fails to create the
    encoder, OpenCV falls back to something else without raising, and the
    requested value is still what a naive implementation reports. That is a
    report of an intention, not of a fact, and it was wrong here.

    Parsed rather than shelled out to ffprobe, because ffprobe is exactly the
    thing that may not be installed.
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(4 * 1024 * 1024)
    except OSError:
        return None
    at = head.find(b"stsd")
    if at == -1:
        return None
    window = head[at:at + 512]
    found = [
        (window.find(entry), entry.decode())
        for entry in SAMPLE_ENTRIES
        if window.find(entry) != -1
    ]
    if not found:
        return None
    return min(found)[1]


def _transcode_h264(path: Path) -> bool:
    """Re-encode in place with ffmpeg. Returns True if it succeeded."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    temp = path.with_suffix(".h264.mp4")
    try:
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(path),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags",
             "+faststart", "-an", str(temp)],
            check=True,
        )
    except (subprocess.CalledProcessError, OSError):
        temp.unlink(missing_ok=True)
        return False
    temp.replace(path)
    return True


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def render_swing_overlays(
    video_path: str,
    frames: List[dict],
    fps: float,
    swings: List[dict],
    output_dir: Path,
    task_id: str,
) -> List[dict]:
    """
    Render one overlay clip per swing in a single decode pass.

    Args:
        video_path: the uploaded file. Decoded sequentially, never seeked —
            CAP_PROP_POS_FRAMES is unreliable on long-GOP phone footage and a
            wrong seek would silently shift every annotation by a few frames.
        frames: the filtered frame list, for the 2D landmarks.
        fps: clip frame rate.
        swings: one dict per swing, carrying what the analysis already computed.
            Required keys: swing_index, start, end. Optional and degraded
            gracefully when absent: peak_frame, angles, kept_offsets,
            alignment_path, deviation_curve, dtw_distance, anchor, score.
        output_dir, task_id: where the clips go and what they are called.

    Returns one dict per rendered clip: swing_index, path, url, frames, codec,
    browser_safe, and index_mapped. `index_mapped` is False when kept_offsets
    was missing and the identity fallback was used — the caller should record
    that, because the annotations are only correct if no frame was dropped.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    plans = []
    for swing in sorted(swings, key=lambda s: s["start"]):
        start, end = int(swing["start"]), int(swing["end"])
        length = end - start + 1
        anchor = swing.get("anchor") or {}
        index_map = frame_offset_map(swing.get("kept_offsets"), length)
        mapped = bool(swing.get("kept_offsets"))

        deviations = deviation_by_frame(
            swing.get("alignment_path") or [],
            swing.get("deviation_curve") or {},
            index_map,
            length,
        )

        # DEVLOG design gap 14: when the contact window landed away from the
        # swing's own contact, the alignment path is shifted and every frame's
        # deviation compares two different phases. The report withholds all
        # corrections for such a swing, so the video must not colour joints
        # from the same shifted curve: a joint drawn red here would be one the
        # report says nothing about, which is the disagreement this module
        # exists to rule out. Joints are drawn neutral; the contact window and
        # the fastest-frame mark stay, because their distance apart IS the
        # evidence of why.
        contact_unreliable = ContactAnchor.from_dict(anchor).unreliable
        if contact_unreliable:
            deviations = {joint: [None] * length for joint in deviations}

        # anchor's offsets and peaks are dense indices, so they go through the
        # same map as everything else.
        def to_frame(dense) -> Optional[int]:
            """Dense series index -> frame offset, or None if it is neither."""
            if dense is None:
                return None
            try:
                dense = int(dense)
            except (TypeError, ValueError):
                return None
            return index_map[dense] if 0 <= dense < len(index_map) else None

        contact = None
        if anchor.get("anchor") == "contact" and anchor.get("user_frame_offsets"):
            first = to_frame(anchor["user_frame_offsets"][0])
            last = to_frame(anchor["user_frame_offsets"][-1])
            if first is not None and last is not None:
                contact = (first, last)

        # peak_by_joint's VALUES ARE DICTS, not indices: swing_analysis.locate_contact
        # stores {path_step, user_frame_offset, reference_sample, raw} so the
        # report can show how much of a number came from smoothing. Only
        # user_frame_offset is a position in the dense series. The bare-int
        # branch is for a payload written before that dict existed.
        joint_peaks = {}
        for joint, peak in (anchor.get("peak_by_joint") or {}).items():
            dense = (
                peak.get("user_frame_offset")
                if isinstance(peak, dict)
                else peak
            )
            frame = to_frame(dense)
            if frame is not None:
                joint_peaks[joint] = frame

        angles_dense = swing.get("angles") or {}
        angles_by_frame = {joint: [None] * length for joint in LABEL_AT}
        for joint, series in angles_dense.items():
            if joint not in angles_by_frame:
                continue
            for dense, value in enumerate(series):
                frame = to_frame(dense)
                if frame is not None:
                    angles_by_frame[joint][frame] = float(value)

        peak_frame = swing.get("peak_frame")
        speed_peak_offset = (
            int(peak_frame) - start if peak_frame is not None else None
        )

        plans.append({
            "swing_index": int(swing["swing_index"]),
            "start": start,
            "end": end,
            "length": length,
            "angles": angles_by_frame,
            "deviations": deviations,
            "contact": contact,
            "joint_peaks": joint_peaks,
            "speed_peak_offset": speed_peak_offset,
            "dtw_distance": swing.get("dtw_distance"),
            "score": swing.get("score") or {},
            "index_mapped": mapped,
            "contact_unreliable": contact_unreliable,
            "writer": None,
            "codec": None,
            "written": 0,
        })

    total_swings = len(plans)
    # Resolved on the first frame, once the real output size is known.
    codec = None
    cap = open_video(video_path)
    try:
        index = 0
        last_end = max((p["end"] for p in plans), default=-1)
        while index <= last_end:
            ok, raw = cap.read()
            if not ok:
                break
            active = [p for p in plans if p["start"] <= index <= p["end"]]
            if active:
                image = analysis_resize(raw)
                record = frames[index] if index < len(frames) else {}
                for plan in active:
                    canvas = _compose(plan, image, record, index, fps, total_swings)
                    if plan["writer"] is None:
                        size = (canvas.shape[1], canvas.shape[0])
                        if codec is None:
                            codec = probe_codec(fps, size)
                        plan["codec"] = codec
                        plan["writer"] = _open_writer(
                            overlay_path(output_dir, task_id, plan["swing_index"]),
                            fps,
                            size,
                            codec,
                        )
                    plan["writer"].write(canvas)
                    plan["written"] += 1
            index += 1
    finally:
        cap.release()
        for plan in plans:
            if plan["writer"] is not None:
                plan["writer"].release()

    results = []
    for plan in plans:
        if plan["written"] == 0:
            continue
        path = overlay_path(output_dir, task_id, plan["swing_index"])
        written_codec = actual_codec(path) or plan["codec"]
        safe = written_codec in BROWSER_SAFE
        if not safe and _transcode_h264(path):
            written_codec, safe = actual_codec(path) or "libx264", True
        results.append({
            "swing_index": plan["swing_index"],
            "path": str(path),
            "url": overlay_url(task_id, plan["swing_index"]),
            "frames": plan["written"],
            # What is in the file. plan["codec"] is what was asked for, and it
            # is reported separately rather than silently standing in for this.
            "codec": written_codec,
            "codec_requested": plan["codec"],
            "size_mb": round(path.stat().st_size / (1024 * 1024), 1),
            "browser_safe": safe,
            "index_mapped": plan["index_mapped"],
        })
    return results


def _compose(plan, image, record, index, fps, total_swings):
    """Build one finished frame: annotated image stacked on the timeline."""
    offset = index - plan["start"]
    angles = {j: plan["angles"][j][offset] for j in plan["angles"]}
    deviations = {
        j: plan["deviations"][j][offset] for j in plan["deviations"]
    }
    peaks_here = [j for j, f in plan["joint_peaks"].items() if f == offset]

    score = plan["score"]
    phase = phase_at(offset, plan["contact"])
    hud = [
        f"swing {plan['swing_index'] + 1} of {total_swings}"
        f"   frame {index}   t={offset / (fps or 30):.2f}s into the swing",
        phase,
    ]
    if plan["dtw_distance"] is not None:
        line = f"distance from reference {plan['dtw_distance']:.1f}"
        if score.get("total") is not None:
            line += f"   score {score['total']}/100"
        hud.append(line)
    if score.get("is_reference_swing"):
        hud.append("! this swing IS the reference - compared against itself")
    if not plan["index_mapped"]:
        hud.append("! frame mapping unavailable - marks may be offset")
    if plan.get("contact_unreliable"):
        hud.append("! contact not located - no colours, no corrections")

    annotated = draw_frame(
        image,
        record,
        angles,
        deviations,
        hud,
        "skeleton: measured 2D landmarks (unfiltered).  "
        "angles and colour: Kalman-filtered, same values as the report.",
        peaks_here,
    )

    h, w = annotated.shape[:2]
    strip_h = max(28, int(h * STRIP_FRACTION))
    strip = _strip(
        w,
        strip_h,
        plan["length"],
        plan["contact"],
        plan["speed_peak_offset"],
        plan["joint_peaks"],
        offset,
    )
    return np.vstack([annotated, strip])


# --------------------------------------------------------------------------
# CLI — render from an analysed task without re-running the pipeline
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    import config
    from database import SessionLocal
    from models import Task

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, help="task id to render")
    args = parser.parse_args()

    import analyzer
    import kalman_filter

    db = SessionLocal()
    try:
        task = db.get(Task, args.task)
        if task is None:
            raise SystemExit(f"No task {args.task}")

        raw_frames, meta = analyzer.extract_landmarks(task.video_path)
        raw_frames = analyzer.interpolate_missing(raw_frames, meta["fps"])
        filtered, _ = kalman_filter.filter_trajectories(raw_frames, meta["fps"])

        payload = []
        for swing in task.swings:
            state = swing.state_estimation or {}
            error = swing.error_analysis or {}
            payload.append({
                "swing_index": swing.swing_index,
                "start": swing.start_frame,
                "end": swing.end_frame,
                "peak_frame": swing.peak_frame,
                "angles": state.get("filtered_trajectories") or {},
                "kept_offsets": state.get("kept_frame_offsets"),
                "alignment_path": error.get("alignment_path") or [],
                "deviation_curve": error.get("deviation_curve") or {},
                "dtw_distance": error.get("dtw_distance"),
                "anchor": (swing.control_output or {}).get("anchor") or {},
                "score": swing.score or {},
            })

        for result in render_swing_overlays(
            task.video_path, filtered, meta["fps"], payload,
            config.OUTPUT_DIR, task.id,
        ):
            flags = []
            if not result["browser_safe"]:
                flags.append("NOT BROWSER PLAYABLE - install ffmpeg")
            if not result["index_mapped"]:
                flags.append("identity index fallback")
            codec = result["codec"]
            if codec != result["codec_requested"]:
                codec += f" (asked for {result['codec_requested']})"
            print(f"swing {result['swing_index']}: {result['frames']} frames, "
                  f"{codec}, {result['size_mb']} MB, {result['url']}"
                  + ("  [" + "; ".join(flags) + "]" if flags else ""))
    finally:
        db.close()