# -*- coding: utf-8 -*-
"""The routes behind the console's AI & Models page: set a model up, try it, and change to it.

Keys go one way. A form sends one, ``.env`` keeps it, and no route gives it back: the page is told
that there is one. ``main.py`` holds the session check and lends it to ``router``.
"""

from dataclasses import replace
from typing import Any, Awaitable, Callable, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from orchestrator.llm_manager import llm_manager
from orchestrator.services import admin_config, model_check, saved_models
from orchestrator.services.saved_models import SavedModel
from shared.config import settings
from shared.models import APIResponse
from shared.utils import get_logger

logger = get_logger(__name__)


class ModelIn(BaseModel):
    """A model as the page's form has it. An empty key means the one that is kept."""

    number: int = Field(0, ge=0, le=999)
    name: str = Field("", max_length=80)
    service: str = Field(..., max_length=40)
    url: str = Field(..., max_length=300)
    model: str = Field("", max_length=200)
    api_key: str = Field("", max_length=600, repr=False)
    at_once: int = Field(2, ge=1, le=64)


class Which(BaseModel):
    """One of the saved models."""

    number: int = Field(..., ge=0, le=999)


def router(
    require_permission: Callable[[str], Any], forget_answers: Callable[[], Awaitable[Any]]
) -> APIRouter:
    """The routes, with main.py's session check and its way to drop answers that are kept."""
    routes = APIRouter(prefix="/api/v1/admin/models", tags=["admin models"])
    admin = Depends(require_permission("system:admin"))

    def held() -> Dict[str, str]:
        return admin_config.env_values()

    def one_of(number: int) -> Optional[SavedModel]:
        return next((m for m in saved_models.saved(held()) if m.number == number), None)

    def as_model(body: ModelIn) -> SavedModel:
        given = SavedModel(
            number=body.number,
            name=body.name.strip(),
            service=body.service,
            url=body.url.strip().rstrip("/"),
            model=body.model.strip(),
            api_key=body.api_key.strip(),
            at_once=body.at_once,
        )
        before = one_of(body.number) if body.number else saved_models.in_use(held())
        return saved_models.with_key_of(given, before)

    def said(problems: Any) -> APIResponse:
        return APIResponse(success=False, error="; ".join(problems), data={"ok": False})

    def kept(changes: Dict[str, str]) -> Optional[APIResponse]:
        refused = admin_config.apply_env(changes).get("refused") or []
        return said(refused) if refused else None

    @routes.get("", response_model=APIResponse)
    async def all_models(user: Any = admin) -> APIResponse:
        """What can answer, what does, and what will after a restart."""
        env = held()
        chosen, stand_in = saved_models.in_use(env), saved_models.stand_in(env)
        other = llm_manager.stand_in
        return APIResponse(
            success=True,
            data={
                "services": saved_models.services(),
                "saved": [m.shown() for m in saved_models.saved(env)],
                "chosen": chosen.shown(),
                "stand_in": stand_in.number if stand_in else 0,
                "runs": {
                    "model": llm_manager.config.get("model"),
                    "url": llm_manager.config.get("base_url") or "https://api.openai.com/v1",
                    "stand_in": other.config.get("model") if other else "",
                },
            },
        )

    @routes.post("/names", response_model=APIResponse)
    async def names(body: ModelIn, user: Any = admin) -> APIResponse:
        """The models a service has, for the form's list."""
        one = as_model(body)
        missing = [p for p in saved_models.problems(replace(one, model="any"))]
        if missing:
            return said(missing)
        try:
            return APIResponse(success=True, data={"models": await model_check.models_of(one)})
        except Exception as exc:
            return said([model_check.why(exc)])

    @routes.post("/check", response_model=APIResponse)
    async def check(body: ModelIn, user: Any = admin) -> APIResponse:
        """Try a model with a question that has to be looked up."""
        one = as_model(body)
        missing = saved_models.problems(one)
        if missing:
            return said(missing)
        return APIResponse(
            success=True, data=await model_check.check(one, settings.OPENAI_TEMPERATURE)
        )

    @routes.put("", response_model=APIResponse)
    async def save(body: ModelIn, user: Any = admin) -> APIResponse:
        """Keep a model, new or changed. The one in use is changed with it."""
        env, one = held(), as_model(body)
        missing = saved_models.problems(one)
        if missing:
            return said(missing)
        used = bool(body.number) and saved_models.in_use(env).number == body.number
        changes = saved_models.to_save(one, env)
        if used:
            changes.update(saved_models.to_use(one, {**env, **changes}))
        return kept(changes) or APIResponse(success=True, data={"restart_required": used})

    @routes.post("/use", response_model=APIResponse)
    async def use(body: Which, user: Any = admin) -> APIResponse:
        """Make a saved model the one that answers, from the next restart."""
        one = one_of(body.number)
        if one is None:
            return said(["there is no such model"])
        failed = kept(saved_models.to_use(one, held()))
        if failed:
            return failed
        await forget_answers()  # kept answers are the earlier model's
        logger.info(f"[model] {one.model} is chosen; a restart puts it to work")
        return APIResponse(success=True, data={"restart_required": True})

    @routes.post("/stand-in", response_model=APIResponse)
    async def stand_in(body: Which, user: Any = admin) -> APIResponse:
        """Name the model that answers while the chosen one cannot be reached; 0 for none."""
        if body.number and one_of(body.number) is None:
            return said(["there is no such model"])
        failed = kept({saved_models.STAND_IN: str(body.number or "")})
        return failed or APIResponse(success=True, data={"restart_required": True})

    @routes.delete("/{number}", response_model=APIResponse)
    async def remove(number: int, user: Any = admin) -> APIResponse:
        """Take a saved model away, and its key. Not the one that answers."""
        env = held()
        if saved_models.in_use(env).number == number:
            return said(["this model is in use: change to another one first"])
        return kept(saved_models.to_remove(number, env)) or APIResponse(success=True, data={})

    return routes
