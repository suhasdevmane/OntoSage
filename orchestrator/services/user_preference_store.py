"""
T35 — Per-user comfort preference store.

Stores explicit user-stated preferences ('I prefer 22–24°C') in Redis keyed
by user_id + category. Preferences overlay comfort recipe thresholds in the
analytics node so answers reference the user's personal range, not just ASHRAE.

Key format:  user:pref:{user_id}:{category}
TTL: 365 days (refreshed on update).
Privacy: scan only matches the requesting user's own prefix.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_KEY_PREFIX = "user:pref"
_TTL_SECONDS = 60 * 60 * 24 * 365  # 1 year

# Known preference categories and their canonical units
_CATEGORY_META: Dict[str, Dict[str, str]] = {
    "temperature_comfort": {"unit": "°C", "label": "Temperature comfort range"},
    "humidity_comfort": {"unit": "%RH", "label": "Humidity comfort range"},
    "co2_comfort": {"unit": "ppm", "label": "CO2 comfort threshold"},
    "noise_comfort": {"unit": "dB", "label": "Noise comfort level"},
    "illuminance_comfort": {"unit": "lux", "label": "Lighting comfort level"},
}

# Natural-language → category mapping (used for detection in dialogue node)
CATEGORY_KEYWORDS: Dict[str, str] = {
    "temperature": "temperature_comfort",
    "warm": "temperature_comfort",
    "warmer": "temperature_comfort",
    "cooler": "temperature_comfort",
    "thermal": "temperature_comfort",
    "hot": "temperature_comfort",
    "cold": "temperature_comfort",
    "humid": "humidity_comfort",
    "humidity": "humidity_comfort",
    "damp": "humidity_comfort",
    "co2": "co2_comfort",
    "air quality": "co2_comfort",
    "stuffy": "co2_comfort",
    "noise": "noise_comfort",
    "quiet": "noise_comfort",
    "loud": "noise_comfort",
    "light": "illuminance_comfort",
    "bright": "illuminance_comfort",
    "dark": "illuminance_comfort",
    "lux": "illuminance_comfort",
}


#: Every request nobody is named on runs as this one account (``main._SHARED_FALLBACK_USER``).
_SHARED_ACCOUNT = "openwebui_user"


def _document(raw: Any) -> Optional[Dict[str, Any]]:
    """A stored preference as a dict, however many times it was encoded on the way in.

    ``set_cache`` encodes what it is given and was given text that was already JSON. The reader
    by key undid both; the listing undid one, failed on the text it was left with, and told
    everyone who asked that nothing was saved for them (BUG-1829).
    """
    for _ in range(3):
        if not isinstance(raw, (str, bytes)):
            break
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def identified(user_id: str, role: str = "") -> bool:
    """Whether something may be kept for this reader: a guest, or nobody in particular, may not.

    A range saved by one unidentified reader was applied to every other (BUG-1828).
    """
    return bool(user_id) and user_id != _SHARED_ACCOUNT and role not in ("guest", "anonymous")


_NUMBER = r"(\d{1,5}(?:\.\d+)?)"
_UNIT = r"(?:\s*(?:°\s*c?|degrees?(?:\s+c(?:elsius)?)?|c\b|%\s*(?:rh)?|percent|ppm|db(?:a)?|decibels?|lux|lx))?"
_SPAN_RE = re.compile(rf"\b{_NUMBER}{_UNIT}\s*(?:and|to|-|–)\s*{_NUMBER}\b", re.IGNORECASE)
_AT_MOST_RE = re.compile(
    r"\b(?:below|under|less\s+than|no\s+more\s+than|not\s+(?:above|over)|at\s+most|up\s+to|"
    rf"maximum(?:\s+of)?|max)\s+{_NUMBER}",
    re.IGNORECASE,
)
_AT_LEAST_RE = re.compile(
    r"\b(?:above|over|more\s+than|no\s+less\s+than|not\s+(?:below|under)|at\s+least|"
    rf"minimum(?:\s+of)?|min)\s+{_NUMBER}",
    re.IGNORECASE,
)
_ONE_RE = re.compile(rf"\b{_NUMBER}\b")

#: A direction with no figure, and the range it stands for. The words are read in this order.
_DIRECTIONS: Tuple[Tuple[str, str, Optional[float], Optional[float]], ...] = (
    (r"warmer|hotter", "temperature_comfort", 23.0, 26.0),
    (r"cooler|colder", "temperature_comfort", 19.0, 22.0),
    (r"quieter", "noise_comfort", None, 45.0),
    (r"brighter", "illuminance_comfort", 400.0, None),
    (r"darker", "illuminance_comfort", None, 300.0),
)


def category_in(text: str) -> Optional[str]:
    """The comfort quantity the words name, matched on whole words."""
    for word, category in CATEGORY_KEYWORDS.items():
        if re.search(rf"\b{re.escape(word)}(?:s|er|y)?\b", text or "", re.IGNORECASE):
            return category
    return None


def read_range(text: str) -> Tuple[str, Optional[float], Optional[float]]:
    """The (category, lowest, highest) a statement of preference gives; None where it gives none.

    A single figure is a target, held to one unit either side as "around 23" always was. That is
    only right for a temperature: for another quantity it is read as the most that suits, except
    light, where it is the least.
    """
    said = str(text or "")
    category = category_in(said) or "temperature_comfort"
    low: Optional[float] = None
    high: Optional[float] = None
    span = _SPAN_RE.search(said)
    if span:
        low, high = sorted((float(span.group(1)), float(span.group(2))))
        return category, low, high
    most, least = _AT_MOST_RE.search(said), _AT_LEAST_RE.search(said)
    if most or least:
        return (
            category,
            float(least.group(1)) if least else None,
            float(most.group(1)) if most else None,
        )
    one = _ONE_RE.search(said)
    if one:
        value = float(one.group(1))
        if category == "temperature_comfort":
            return category, value - 1, value + 1
        return (
            (category, value, None)
            if category == "illuminance_comfort"
            else (category, None, value)
        )
    for words, named, low, high in _DIRECTIONS:
        if re.search(rf"\b(?:{words})\b", said, re.IGNORECASE):
            return named, low, high
    return category, None, None


def range_in_words(doc: Dict[str, Any]) -> str:
    """A saved range as it is shown to the person who saved it, or ""."""
    low, high, unit = doc.get("pref_min"), doc.get("pref_max"), str(doc.get("unit") or "")
    if low is not None and high is not None:
        return f"{low}–{high} {unit}".strip()
    if low is not None:
        return f"≥{low} {unit}".strip()
    if high is not None:
        return f"≤{high} {unit}".strip()
    return ""


class UserPreferenceStore:
    """Redis-backed per-user comfort preference store."""

    async def set_preference(
        self,
        user_id: str,
        category: str,
        *,
        pref_min: Optional[float] = None,
        pref_max: Optional[float] = None,
        raw: str = "",
    ) -> bool:
        """Store or update a preference. Returns True on success."""
        try:
            from orchestrator.redis_manager import redis_manager

            key = f"{_KEY_PREFIX}:{user_id}:{category}"
            meta = _CATEGORY_META.get(category, {"unit": "", "label": category})
            doc = {
                "user_id": user_id,
                "category": category,
                "label": meta["label"],
                "unit": meta["unit"],
                "pref_min": pref_min,
                "pref_max": pref_max,
                "raw": raw,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if not await redis_manager.set_cache(key, doc, ttl=_TTL_SECONDS):
                return False
            logger.info(
                f"[user_pref] stored: user={user_id} category={category} "
                f"min={pref_min} max={pref_max}"
            )
            return True
        except Exception as exc:
            logger.warning(f"[user_pref] set_preference failed: {exc}")
            return False

    async def set_place(self, user_id: str, category: str, **what: Any) -> bool:
        """Keep the place a person asked to be remembered as theirs (services/usual_place)."""
        try:
            from orchestrator.redis_manager import redis_manager

            doc = {
                "user_id": user_id,
                "category": category,
                "label": "Usual place",
                **what,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            key = f"{_KEY_PREFIX}:{user_id}:{category}"
            if not await redis_manager.set_cache(key, doc, ttl=_TTL_SECONDS):
                return False
            logger.info(f"[user_pref] stored: user={user_id} category={category}")
            return True
        except Exception as exc:
            logger.warning(f"[user_pref] set_place failed: {exc}")
            return False

    async def get_preference(self, user_id: str, category: str) -> Optional[Dict[str, Any]]:
        """Retrieve a single preference. Returns None if not set."""
        try:
            from orchestrator.redis_manager import redis_manager

            key = f"{_KEY_PREFIX}:{user_id}:{category}"
            return _document(await redis_manager.get_cache(key))
        except Exception as exc:
            logger.warning(f"[user_pref] get_preference failed: {exc}")
            return None

    async def stated_ranges(self, user_id: str) -> List[Dict[str, Any]]:
        """The ranges this person has stated. Read by key: a scan walks every key in Redis."""
        held = [await self.get_preference(user_id, category) for category in _CATEGORY_META]
        return [
            p
            for p in held
            if p and (p.get("pref_min") is not None or p.get("pref_max") is not None)
        ]

    async def list_preferences(self, user_id: str) -> List[Dict[str, Any]]:
        """List all preferences for a user."""
        try:
            from orchestrator.redis_manager import redis_manager

            pattern = f"{_KEY_PREFIX}:{user_id}:*"
            results = []
            _client = await redis_manager._ensure_client()
            async for key in _client.scan_iter(match=pattern):
                doc = _document(await _client.get(key))
                if doc:
                    results.append(doc)
            return sorted(results, key=lambda d: d.get("category", ""))
        except Exception as exc:
            logger.warning(f"[user_pref] list_preferences failed: {exc}")
            return []

    async def delete_preference(self, user_id: str, category: str) -> bool:
        """Delete a specific preference. Returns True if it existed."""
        try:
            from orchestrator.redis_manager import redis_manager

            key = f"{_KEY_PREFIX}:{user_id}:{category}"
            # The count, not `delete_cache`, which says True for a key that was never there.
            _client = await redis_manager._ensure_client()
            deleted = int(await _client.delete(key) or 0)
            logger.info(
                f"[user_pref] deleted: user={user_id} category={category} existed={deleted}"
            )
            return bool(deleted)
        except Exception as exc:
            logger.warning(f"[user_pref] delete_preference failed: {exc}")
            return False

    async def delete_all_preferences(self, user_id: str) -> int:
        """Delete ALL preferences for a user. Returns count deleted."""
        try:
            from orchestrator.redis_manager import redis_manager

            pattern = f"{_KEY_PREFIX}:{user_id}:*"
            count = 0
            _client = await redis_manager._ensure_client()
            async for key in _client.scan_iter(match=pattern):
                await _client.delete(key)
                count += 1
            logger.info(f"[user_pref] deleted all: user={user_id} count={count}")
            return count
        except Exception as exc:
            logger.warning(f"[user_pref] delete_all_preferences failed: {exc}")
            return 0


# ── Module-level singleton ────────────────────────────────────────────────────

_store: Optional[UserPreferenceStore] = None


def get_user_preference_store() -> UserPreferenceStore:
    global _store
    if _store is None:
        _store = UserPreferenceStore()
    return _store
