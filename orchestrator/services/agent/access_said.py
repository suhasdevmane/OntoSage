"""Why a reader may not be given some readings, in words a reader can use.

The policy engine's own reasons are written for the log: "resolution clamped to 900s for data
85272.7 min old" was put before an occupant who had asked for a month's electricity.
"""

from __future__ import annotations

from typing import Any, Optional


class Because(str):
    """The reason for a refusal; with ``one_value_each_s`` when coarser figures may be given."""

    one_value_each_s: float = 0.0


def span_said(seconds: float) -> str:
    """A length of time as "every 15 minutes" says it."""
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        if seconds >= size:
            n = seconds / size
            return f"every {name}" if n == 1 else f"every {n:g} {name}s"
    return "every second"


def why(verdict: Any, n_sensors: int, n_spaces: Optional[int], presence: bool) -> Because:
    """The reason a verdict other than "allow" gives, as a sentence's second half."""
    if verdict.decision != "restrict":
        said = str(verdict.reason or "a policy restricts these readings")
        if "no access policy" in said:
            said = "your role has not been given access to readings. An administrator can add it"
        return Because(said)
    few = presence and n_sensors < verdict.min_sensors
    narrow = presence and n_spaces is not None and n_spaces < verdict.min_spaces
    if few or narrow:
        least = [f"{verdict.min_sensors} sensors"] if verdict.min_sensors > 1 else []
        least += [f"{verdict.min_spaces} rooms"] if verdict.min_spaces > 1 else []
        return Because(
            "for your role, a figure that shows whether people are there must come from at least "
            f"{' and '.join(least)}. Ask about a larger part of the building"
        )
    if verdict.resolution_s:
        reason = Because(
            f"for your role, readings of that age are given as one value for "
            f"{span_said(verdict.resolution_s)}. Ask for an average over that time or longer"
        )
        reason.one_value_each_s = float(verdict.resolution_s)
        return reason
    return Because(verdict.reason or "a policy restricts these readings")
