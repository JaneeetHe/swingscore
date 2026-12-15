# backend/qualification.py
"""
Upload qualification: decide whether a clip can be analysed at all.

DEVLOG design gap 18. check_clip.py and check_gate.py held the only checks
that reject unusable footage, and nothing imported them, so a video of
someone walking produced a full, confident report. This module is now the
single home of both verdicts. The pipeline calls it, and the two scripts are
thin printers over it, so the script a developer runs and the check a user's
upload goes through cannot drift apart (the shape of gap 7).

Two checks, run at different points for a reason:

  check_container(path)        BEFORE MediaPipe. Container and pixel level:
                               fps, duration, orientation, duplicated frames.
                               Cheap, so a bad upload fails in seconds rather
                               than after minutes of pose extraction.

  check_landmarks(frames, fps) AFTER extraction and gap interpolation, BEFORE
                               segmentation. Reuses the frames the pipeline
                               already has, so MediaPipe never runs twice.

Both return a report whose `failures` are developer-facing text and whose
`user_reasons` are plain sentences for the person who uploaded the clip. The
pipeline raises ClipRejected with the latter.

check_container streams the video: it keeps only the previous frame and one
float per frame. The old check_clip.analyse held every frame, which for a 4K
clip at 60 fps is about a gigabyte once differenced, more than a small
server has. The arithmetic is unchanged, so verdicts are identical: same
0.3x INTER_LINEAR downscale, same int16 mean absolute difference. Day 11
showed this threshold is sensitive to the resize method, so neither may be
changed without re-deriving DUPLICATE_FRAME_MEAN_ABS_DIFF.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from config import (
    DUPLICATE_FRAME_MEAN_ABS_DIFF,
    GATE_MAX_CONTIGUOUS_GAP_SECONDS,
    GATE_MAX_OUT_OF_RANGE_RATE,
    GATE_MAX_SATURATED_RATE,
    GATE_MIN_USABLE_RATE,
    GATE_REQUIRED_JOINTS,
    MAX_DUPLICATE_FRAME_RATIO,
    MIN_CLIP_DURATION_SECONDS,
    MIN_CLIP_FPS,
    TARGET_CLIP_FPS,
    VISIBILITY_GATE,
    frames_from_seconds,
)

# Downscale used for the duplicate-frame comparison. Part of the measurement
# that set DUPLICATE_FRAME_MEAN_ABS_DIFF; see the module docstring.
DUPLICATE_SAMPLE_SCALE = 0.3

SHOOTING_HINT = (
    "Film in landscape at 1080p and 60 fps, from about 45 degrees in front of "
    "your hitting side, with your whole body in frame and good light."
)


class ClipRejected(Exception):
    """An upload that cannot be analysed, with reasons the uploader can act on.

    Distinct from every other pipeline exception: those are bugs or
    infrastructure failures and are reported with their stage and type. This
    one is a verdict on the footage, so its message is written for the user.
    """

    def __init__(self, user_reasons: List[str], detail: Optional[List[str]] = None):
        self.user_reasons = list(user_reasons)
        self.detail = list(detail or [])
        super().__init__("; ".join(self.detail or self.user_reasons))

    def user_message(self) -> str:
        lines = ["This video could not be analysed."]
        lines += self.user_reasons
        lines.append(SHOOTING_HINT)
        return " ".join(lines)


# ---------------------------------------------------------------------------
# Container and pixel check
# ---------------------------------------------------------------------------

@dataclass
class ContainerReport:
    path: str
    opened: bool = False
    fps: float = 0.0
    declared_frames: int = 0
    decoded_frames: int = 0
    width: int = 0
    height: int = 0
    orientation: float = 0.0
    duration: float = 0.0
    duplicate_ratio: float = 0.0
    unique_frames: int = 0
    effective_fps: float = 0.0
    longest_frozen_run: int = 0
    failures: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    user_reasons: List[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.opened and not self.failures

    def raise_if_failed(self) -> None:
        if not self.passed:
            raise ClipRejected(self.user_reasons, self.failures)


def check_container(path: str, sample_scale: float = DUPLICATE_SAMPLE_SCALE) -> ContainerReport:
    report = ContainerReport(path=str(path))

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        report.failures.append(f"could not open {path}")
        report.user_reasons.append(
            "The file could not be read as a video. Upload the original file "
            "from your camera, or export it as MP4."
        )
        return report
    report.opened = True

    report.fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    report.declared_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    report.width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    report.height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    report.orientation = float(cap.get(cv2.CAP_PROP_ORIENTATION_META) or 0.0)

    diffs: List[float] = []
    previous = None
    n = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            small = cv2.resize(frame, (0, 0), fx=sample_scale, fy=sample_scale)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.int16)
            if previous is not None:
                diffs.append(float(np.abs(gray - previous).mean()))
            previous = gray
            n += 1
    finally:
        cap.release()

    report.decoded_frames = n
    if n < 2:
        report.failures.append(f"only {n} frame(s) decoded")
        report.user_reasons.append(
            "No video frames could be decoded from the file. Upload the "
            "original file from your camera, or export it as MP4."
        )
        return report

    dup_mask = np.asarray(diffs) < DUPLICATE_FRAME_MEAN_ABS_DIFF
    report.duplicate_ratio = float(dup_mask.mean())
    report.unique_frames = int(n - dup_mask.sum())
    fps = report.fps
    report.duration = n / fps if fps > 0 else 0.0
    report.effective_fps = (
        report.unique_frames / report.duration if report.duration > 0 else 0.0
    )

    run = 0
    for is_dup in dup_mask:
        run = run + 1 if is_dup else 0
        report.longest_frozen_run = max(report.longest_frozen_run, run)

    if report.duplicate_ratio > MAX_DUPLICATE_FRAME_RATIO:
        report.failures.append(
            f"duplicate ratio {report.duplicate_ratio:.3f} exceeds "
            f"{MAX_DUPLICATE_FRAME_RATIO}. The clip has been time-stretched or "
            f"frame-rate converted: the container says {fps:.1f} fps but only "
            f"~{report.effective_fps:.1f} fps of unique content is present. "
            f"Every time-derived quantity is invalid."
        )
        report.user_reasons.append(
            f"The video repeats frames: it contains only about "
            f"{report.effective_fps:.0f} distinct frames per second, which "
            f"happens with slow-motion exports, screen recordings and copies "
            f"sent through messaging apps. Upload the original camera file."
        )
    if fps < MIN_CLIP_FPS:
        report.failures.append(f"fps {fps:.1f} below minimum {MIN_CLIP_FPS}")
        report.user_reasons.append(
            f"The frame rate is {fps:.0f} fps; at least {MIN_CLIP_FPS:.0f} is "
            f"needed and {TARGET_CLIP_FPS:.0f} is recommended."
        )
    if report.duration < MIN_CLIP_DURATION_SECONDS:
        report.failures.append(
            f"duration {report.duration:.2f}s below minimum "
            f"{MIN_CLIP_DURATION_SECONDS}s"
        )
        report.user_reasons.append(
            f"The video is {report.duration:.1f} s long; it needs at least "
            f"{MIN_CLIP_DURATION_SECONDS:.0f} s."
        )
    if report.width < report.height:
        report.failures.append("portrait orientation; shoot landscape")
        report.user_reasons.append(
            "The video is in portrait orientation. Hold the phone sideways."
        )

    if fps < TARGET_CLIP_FPS - 1:
        report.warnings.append(
            f"fps {fps:.1f} is below the {TARGET_CLIP_FPS:.0f} target. Not "
            f"fatal on its own, but 60 fps is the practical lever for a "
            f"shorter shutter, and shutter drives wrist landmark confidence."
        )
    mismatch = abs(report.declared_frames - n)
    if mismatch > 2:
        report.warnings.append(
            f"container frame count is off by {mismatch}; the index is "
            f"unreliable, so prefer decoded counts over seeks."
        )
    return report


# ---------------------------------------------------------------------------
# Landmark gate
# ---------------------------------------------------------------------------

@dataclass
class GateReport:
    fps: float
    side: str
    visibility_floor: float
    report: Dict[str, dict]
    runs: Dict[str, Tuple[int, int]]
    failures: List[str] = field(default_factory=list)
    user_reasons: List[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures

    @property
    def max_gap_frames(self) -> int:
        return frames_from_seconds(GATE_MAX_CONTIGUOUS_GAP_SECONDS, self.fps)

    def raise_if_failed(self) -> None:
        if not self.passed:
            raise ClipRejected(self.user_reasons, self.failures)


def longest_gated_run(samples) -> Tuple[int, int]:
    """Return (length, start_index) of the longest unbroken unusable run."""
    best = best_start = run = start = 0
    for i, s in enumerate(samples):
        if not getattr(s, "usable", False):
            if run == 0:
                start = i
            run += 1
            if run > best:
                best, best_start = run, start
        else:
            run = 0
    return best, best_start


def match_joint(report_keys, wanted: str) -> Optional[str]:
    """
    Resolve a gate joint name against whatever angles.py actually reports.

    The gate is configured with bare names ("elbow"), while angles.py may key
    its report by side ("right_elbow"). Matching on suffix keeps the two from
    having to agree on a naming convention, and makes a genuine mismatch
    visible as a missing joint rather than a silent pass.
    """
    if wanted in report_keys:
        return wanted
    matches = [k for k in report_keys if k == wanted or k.endswith("_" + wanted)]
    return matches[0] if len(matches) == 1 else None


def _plain_joint(key: str) -> str:
    return key.split("_")[-1]


def check_landmarks(
    frames: List[dict],
    fps: float,
    side: str = "right",
    visibility_floor: float = VISIBILITY_GATE,
) -> GateReport:
    """
    The Phase 3 admission gate on already-extracted, already-interpolated
    frames.

    Four criteria per required joint.

    Usable rate and longest unusable run, and the run is the one that matters.
    The usable-rate criterion alone passed a clip whose elbow scored 0.795.
    Its 86 gated frames were not scattered: motion blur peaks when the wrist
    is fastest, which is contact, so they formed a single 23-frame run that
    swallowed the contact phase. The gap limit is in seconds so it means the
    same thing at 29 and 60 fps.

    Saturated rate and out-of-range rate. Those frames count as usable, so the
    first two criteria are blind to them: without these a clip could pass at
    100% usable while its angles were geometric artefacts.
    """
    from analyzer import to_angle_frames
    from angles import compute_series, summarise

    series = compute_series(
        to_angle_frames(frames), side=side, visibility_floor=visibility_floor
    )
    report = summarise(series)
    runs = {name: longest_gated_run(s) for name, s in series.items()}
    gate = GateReport(
        fps=fps, side=side, visibility_floor=visibility_floor,
        report=report, runs=runs,
    )
    max_gap = gate.max_gap_frames

    for wanted in GATE_REQUIRED_JOINTS:
        key = match_joint(report.keys(), wanted)
        if key is None:
            gate.failures.append(
                f"{wanted}: not found in the angle report (reported: "
                f"{', '.join(sorted(report.keys())) or 'nothing'})"
            )
            gate.user_reasons.append(
                f"Your {wanted} could not be tracked at all."
            )
            continue
        name = _plain_joint(key)
        rate = report[key]["usable_rate"]
        if rate < GATE_MIN_USABLE_RATE:
            gate.failures.append(
                f"{key}: usable_rate {rate:.3f} below {GATE_MIN_USABLE_RATE}"
            )
            gate.user_reasons.append(
                f"Your {name} was hidden or unclear in {100 * (1 - rate):.0f}% "
                f"of the video."
            )
        run, at = runs.get(key, (0, 0))
        if run > max_gap:
            gate.failures.append(
                f"{key}: longest contiguous gated run {run} frames "
                f"({run / fps:.2f}s) exceeds {max_gap} "
                f"({GATE_MAX_CONTIGUOUS_GAP_SECONDS:.2f}s), starting at frame "
                f"{at}. A hole this long probably contains a whole contact phase."
            )
            gate.user_reasons.append(
                f"Your {name} was hidden for {run / fps:.1f} s in a row, "
                f"starting {at / fps:.1f} s into the video."
            )
        saturated = report[key]["saturated_rate"]
        if saturated > GATE_MAX_SATURATED_RATE:
            gate.failures.append(
                f"{key}: saturated_rate {saturated:.3f} above "
                f"{GATE_MAX_SATURATED_RATE} - collinear landmark geometry"
            )
            gate.user_reasons.append(
                f"Your {name} angle could not be measured from this camera "
                f"position in {100 * saturated:.0f}% of the video."
            )
        out_of_range = report[key]["out_of_range_rate"]
        if out_of_range > GATE_MAX_OUT_OF_RANGE_RATE:
            gate.failures.append(
                f"{key}: out_of_range_rate {out_of_range:.3f} above "
                f"{GATE_MAX_OUT_OF_RANGE_RATE} - anatomically impossible "
                f"angles, landmarks mis-tracked"
            )
            gate.user_reasons.append(
                f"Your {name} was tracked in impossible positions in "
                f"{100 * out_of_range:.0f}% of the video, usually because the "
                f"body was partly out of frame or overlapped by something."
            )
    return gate
