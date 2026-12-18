"""
Shared test setup.

Tests run from backend/ (`python -m pytest`), where the project's flat imports
(`import scorer`) resolve. The path insert makes them resolve from anywhere.

These tests cover the pure analysis layer: swing_analysis, scorer, feedback.
They need no video, no MediaPipe and no database, so they give the same answer
on Windows and in the deployment image. Numbers that come from MediaPipe are
platform-dependent (DEVLOG Day 16) and are checked by the image regression
(run_check.py on IMG_7718 in the container), not here.
"""

import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(BACKEND))


@pytest.fixture(scope="session")
def img7718_result():
    """
    The full /api/result payload for IMG_7718, produced in the deployment
    image on Dec 15, 2026 (reference img7718-s0-linux_..._956ced5f). Holds
    every stage's input and output, so the analysis layer can be re-run from
    its inputs and compared with what production stored.
    """
    path = FIXTURES / "img7718_linux_result.json"
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)
