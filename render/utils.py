from functools import wraps
from pathlib import Path
from threading import Lock
from uuid import uuid4

from matplotlib.figure import Figure

from ..algorithm.matching.matching import match_notes_and_presses
from ..algorithm.scoring.ruleset import build_default_rulesets, has_scorev2_mod
from ..parser.osr_file_parser import osr_file
from ..parser.osu_file_parser import osu_file

__all__ = [
    "safe_plot",
    "save_plot",
    "match_for_visualization",
    "build_default_rulesets",
    "has_scorev2_mod",
]

_plot_lock = Lock()


def safe_plot(func):
    """Matplotlib shares font and layout state even with independent Figures."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        with _plot_lock:
            return func(*args, **kwargs)

    return wrapper


def save_plot(fig: Figure, output_dir: str, kind: str) -> str:
    """Keep each plot alive until its own message has been sent and cleaned up."""
    path = Path(output_dir) / f"{uuid4().hex}_{kind}.png"
    try:
        fig.tight_layout()
        fig.savefig(path)
        return str(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    finally:
        fig.clear()


def match_for_visualization(
    osu_obj: osu_file, osr_obj: osr_file
) -> tuple[list[tuple[int, float]], list[tuple[int, float, float]]]:
    fallback_delta: list[tuple[int, float]] = []
    fallback_pairs: list[tuple[int, float, float]] = []

    for ruleset_obj in build_default_rulesets(osu_obj, osr_obj):
        for use_chart_time in (True, False):
            match_result = match_notes_and_presses(
                osu_obj, osr_obj, ruleset_obj, use_chart_time=use_chart_time
            )
            if match_result.get("status") != "OK":
                continue

            delta_list = list(match_result.get("delta_list", []))
            matched_pairs = list(match_result.get("matched_pairs", []))

            if delta_list and matched_pairs:
                return delta_list, matched_pairs

            if not fallback_delta and delta_list:
                fallback_delta = delta_list
            if not fallback_pairs and matched_pairs:
                fallback_pairs = matched_pairs

    return fallback_delta, fallback_pairs
