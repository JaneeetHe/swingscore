"""
Path helpers shared by modules that must not import each other.

No project imports and no third-party imports, so scorer.py (which models.py
loads at read time) can use it without pulling in opencv via the aligner.
"""

from typing import Any


def basename_any(path_like: Any) -> str:
    """
    Filename from a path recorded on any platform.

    Paths stored in a reference file or a task row are written by whichever
    machine produced them, so they can carry Windows separators while the
    reader runs on POSIX, or the reverse. pathlib only splits the separator of
    the platform it runs on, so both are split by hand. Empty input gives "".
    """
    if not path_like:
        return ""
    text = str(path_like)
    for separator in ("\\", "/"):
        text = text.rsplit(separator, 1)[-1]
    return text
