"""Whether a role may read a set of series, by the data source each series belongs to.

The console's table of roles and data sources (``input/role_datasource_access.yaml``) was applied
in one place: the routing step looks for a source's words in the QUESTION. "How many people are
in Room 12?" was locked for a role without the occupancy source; "and in the room next door?"
names no source, and a lookup the tool loop chose for itself names none either. Here the series
are asked, not the question: a series is a source's when it is stored in the source's table or is
of a class the source declares.

Only sources with ``match_keywords`` are gated, as in the routing step: the others are the
building's ordinary readings, and no role table has ever restricted them.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Sequence, Set

from shared.utils import get_logger

logger = get_logger(__name__)


def _local(name: Any) -> str:
    return re.split(r"[#/:]", str(name or ""))[-1]


def _is_of(spec: Any, point: Any) -> bool:
    if spec.ts_table and _local(point.store) == spec.ts_table:
        return True
    declared: Set[str] = {_local(p.brick_class) for p in spec.points or ()}
    return bool(declared & {_local(c) for c in point.classes or ()})


def source_not_open_to(
    role: Optional[str], points: Sequence[Any], building_id: str, registry: Any = None
) -> Optional[Any]:
    """The first gated source these series belong to that ``role`` may not use, or None.

    With no role the reader is ``readonly``, as everywhere else in the tool loop.
    """
    from orchestrator.services import admin_config
    from shared.config import settings

    if not points or not getattr(settings, "DATASOURCE_TOGGLES_ENABLED", False):
        return None
    who = role or "readonly"
    access = admin_config.read_role_access()
    if who == "admin" or access.get(who, "*") == "*":
        return None  # the usual case reads one small file and stops here
    if registry is None:
        from orchestrator.services.datasource_registry import DataSourceRegistry

        registry = DataSourceRegistry(building_id)
        registry.load()
    for spec in registry.list():
        if not spec.match_keywords or admin_config.is_source_allowed(who, spec.id, access):
            continue
        if any(_is_of(spec, p) for p in points):
            logger.info(f"[source_access] role '{who}' may not read '{spec.id}'")
            return spec
    return None
