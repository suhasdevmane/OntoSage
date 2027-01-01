# -*- coding: utf-8 -*-
"""What a model service does not take, learnt from its own refusals.

Every service speaks the same protocol, and no two of them all of it. OpenAI's newer models refuse
``max_tokens`` and want ``max_completion_tokens``; Mistral wants it the other way round; many refuse
a temperature, or an effort to think with, and say so with HTTP 400 and the name of the setting. A
list of who takes what would be out of date within weeks, so none is kept: the refusal names the
setting, the request is sent again without it, and the next one is sent right the first time.

Only settings that shape an answer are left out. A refusal of anything else is an error, as before.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

#: A setting -> what it is called instead, or None to leave it out.
_OTHERWISE: Dict[str, Optional[str]] = {
    "max_tokens": "max_completion_tokens",
    "max_completion_tokens": "max_tokens",
    "temperature": None,
    "reasoning_effort": None,
    "response_format": None,
}
_NOT_TAKEN = re.compile(
    r"unsupported|not supported|unrecogni[sz]ed|unknown|not permitted|extra_forbidden|extra inputs"
    r"|does not support|unexpected|not allowed|only the default|invalid.{0,20}(?:argument|parameter)",
    re.IGNORECASE,
)
#: More refusals than there are settings to leave out is something else.
MOST = len(_OTHERWISE)

_learnt: Dict[Tuple[str, str], Dict[str, Optional[str]]] = {}


def _who(url: str, model: str) -> Tuple[str, str]:
    return re.sub(r"/chat/completions$", "", str(url or "").rstrip("/")), str(model or "")


def known(url: str, model: str) -> Dict[str, Optional[str]]:
    """What this model has refused so far."""
    return dict(_learnt.get(_who(url, model), {}))


def spoken(url: str, model: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The request as this model takes it. The same object when it takes everything."""
    refused = _learnt.get(_who(url, model))
    if not refused:
        return body
    out = {k: v for k, v in body.items() if k not in refused}
    for setting, instead in refused.items():
        if instead and setting in body and instead not in refused:
            out[instead] = body[setting]
    return out


def learn(url: str, model: str, status: int, said: str, body: Dict[str, Any]) -> bool:
    """Take in a refusal. True when it names a setting that can be sent otherwise."""
    if status not in (400, 422) or not _NOT_TAKEN.search(said or ""):
        return False
    who = _who(url, model)
    refused = _learnt.setdefault(who, {})
    named = [s for s in _OTHERWISE if s in body and re.search(rf"(?<!\w){s}(?!\w)", said)]
    # "Unsupported parameter: 'max_tokens' ... Use 'max_completion_tokens' instead" names two; only
    # the one that was sent can have been refused, and the first one named is the one meant.
    named.sort(key=lambda s: said.find(s))
    for setting in named:
        if setting not in refused:
            refused[setting] = _OTHERWISE[setting]
            logger.info(f"[model] {model} does not take {setting}; sent otherwise from now on")
            return True
    return False


def forget() -> None:
    """Start again, for a test."""
    _learnt.clear()
