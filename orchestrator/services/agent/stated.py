"""What a building's own model states about its places, in the standard's own words.

Brick and RealEstateCore write an area or a capacity as a small description of its own (a value
beside a unit, or a net and a gross figure), and every lookup here read only what hangs on the
place itself: the area of a kitchen came back as the word "kitchen_area". Nothing in the project's
own three buildings is written that way, so no test could show it. It was found by running the
lookups over three models written by other people (BUG-2171).

Building-agnostic: only the vocabulary of the two standards is read here.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

#: Square metres in one of each unit an area is given in. REC gives a bare number, in square metres.
_IN_M2 = {"": 1.0, "m2": 1.0, "m²": 1.0, "ft2": 0.09290304, "ft²": 0.09290304, "sqft": 0.09290304}

#: Which figure is meant when a place has several: what can be used, before what is built.
_ORDER = ("netarea", "area", "rentablearea", "grossarea")

_AREAS = """PREFIX brick: <https://brickschema.org/schema/Brick#>
PREFIX rec: <https://w3id.org/rec#>
SELECT ?s ?which ?v ?u WHERE {
  { VALUES ?which { brick:area brick:netArea brick:grossArea }
    ?s ?which ?a . ?a brick:value ?v . OPTIONAL { ?a brick:hasUnit ?u } }
  UNION
  { VALUES ?which { rec:netArea rec:rentableArea rec:grossArea } ?s rec:area ?a . ?a ?which ?v }
}"""


#: How each unit is written beside a figure.
_SAID = {"ft2": "ft²", "ft²": "ft²", "sqft": "ft²"}


async def areas(
    run: Callable[[str], Awaitable[Dict[str, Any]]]
) -> Tuple[Dict[str, float], Dict[str, str]]:
    """The stated area of each place in square metres, and as the model writes those in feet.

    "Suite 201 covers 223 m²", of a building whose model says 2,400 ft² and whose people do too.
    """
    from .catalogue import bindings, local_name

    try:
        rows = bindings(await run(_AREAS))
    except Exception as exc:  # an extra: a map without areas still finds every place
        logger.debug(f"[agent.stated] no areas: {type(exc).__name__}: {exc}")
        return {}, {}
    best: Dict[str, Tuple[int, float, str]] = {}
    for r in rows:
        try:
            unit = local_name(r.get("u", "")).lower()
            size = float(r["v"]) * _IN_M2[unit]
        except (KeyError, ValueError):  # no figure, or a unit nobody has met: not guessed at
            continue
        which = local_name(r.get("which", "")).lower()
        rank = _ORDER.index(which) if which in _ORDER else len(_ORDER)
        if size > 0 and (r["s"] not in best or rank < best[r["s"]][0]):
            said = f"{float(r['v']):,.10g} {_SAID[unit]}" if unit in _SAID else ""
            best[r["s"]] = (rank, round(size, 1), said)
    return (
        {iri: size for iri, (_rank, size, _said) in best.items()},
        {iri: said for iri, (_rank, _size, said) in best.items() if said},
    )
