"""Mirror OntoSage accounts into Open WebUI, so one set of credentials works in both.

Open WebUI keeps its own user store. When an admin creates an OntoSage account, sets its
password or deletes it, the same is done here to the Open WebUI account with that email.
This is one-way: a password a person changes in Open WebUI is NOT copied back, because
Open WebUI's store is the only place that password lives.

Open WebUI's own admin is made by Open WebUI at its first start, from OPENWEBUI_ADMIN_EMAIL
and OPENWEBUI_ADMIN_PASSWORD (WEBUI_ADMIN_* in the compose file). Before that, whoever opened
the chat first became its admin.

Every failure is reported in the returned result and never raised: the OntoSage account
has already been created by the time this runs, and an Open WebUI outage must not undo it.

Endpoints relied on (read in the source of Open WebUI 0.8.3 and used against it):
  POST /api/v1/auths/signin   {email, password} -> {token, ...}    (admin token)
  GET  /api/v1/users/?query=&page=N -> {users: [...], total}        (admin only)
  POST /api/v1/auths/add      {name, email, password, role}        (admin only)
  POST /api/v1/users/{id}/update  {role, name, email, profile_image_url, password}
  DELETE /api/v1/users/{id}   the account and its chats; never the first admin
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Dict, List, Optional

import httpx

from shared.config import settings
from shared.utils import get_logger

logger = get_logger(__name__)

_TIMEOUT_SECONDS = 10.0
_MAX_USER_PAGES = 20


@dataclass(frozen=True)
class OpenWebUISyncResult:
    """Outcome of one account sync.

    ``status`` is created | exists | updated | removed | absent | skipped | failed.
    """

    status: str
    reason: str
    email: str = ""

    def as_dict(self) -> Dict[str, str]:
        """Serialisable form for an API response."""
        return {"status": self.status, "reason": self.reason, "email": self.email}


def _norm(email: str) -> str:
    return (email or "").strip().lower()


def _users_from(payload: Any) -> List[Dict[str, Any]]:
    """Open WebUI returns either a bare list or ``{"users": [...]}`` depending on version."""
    if isinstance(payload, dict):
        payload = payload.get("users", [])
    if not isinstance(payload, list):
        return []
    return [u for u in payload if isinstance(u, dict)]


async def _signin(client: httpx.AsyncClient, base: str, email: str, password: str) -> str:
    resp = await client.post(
        f"{base}/api/v1/auths/signin", json={"email": email, "password": password}
    )
    if resp.status_code != 200:
        raise PermissionError(f"admin sign-in returned HTTP {resp.status_code}")
    token = (resp.json() or {}).get("token")
    if not token:
        raise PermissionError("admin sign-in returned no token")
    return str(token)


async def _find_user(
    client: httpx.AsyncClient, base: str, headers: Dict[str, str], email: str
) -> Dict[str, Any]:
    """The Open WebUI account with this email (case-insensitive), or an empty dict."""
    for page in range(1, _MAX_USER_PAGES + 1):
        resp = await client.get(
            f"{base}/api/v1/users/",
            params={"query": email, "page": page},
            headers=headers,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"user listing returned HTTP {resp.status_code}")
        users = _users_from(resp.json())
        for user in users:
            if _norm(user.get("email", "")) == email:
                return user
        if not users:
            break
    return {}


#: What is done to one account: (client, base address, headers, email) to an outcome.
_Act = Callable[
    [httpx.AsyncClient, str, Dict[str, str], str], Coroutine[Any, Any, OpenWebUISyncResult]
]


async def _as_admin(
    email: str, act: _Act, transport: Optional[httpx.AsyncBaseTransport]
) -> OpenWebUISyncResult:
    """Sign in to Open WebUI as its admin and do one thing to one account. Never raises."""
    clean = _norm(email)
    admin_email = (settings.OPENWEBUI_ADMIN_EMAIL or "").strip()
    admin_password = settings.OPENWEBUI_ADMIN_PASSWORD or ""
    if not admin_email:
        return OpenWebUISyncResult("skipped", "OPENWEBUI_ADMIN_EMAIL is not set", clean)
    if not admin_password:
        return OpenWebUISyncResult("skipped", "OPENWEBUI_ADMIN_PASSWORD is not set", clean)
    if not clean or "@" not in clean:
        return OpenWebUISyncResult("skipped", "account has no email address", clean)
    try:
        base = (settings.OPENWEBUI_URL or "").rstrip("/")
        client_kwargs: Dict[str, Any] = {"timeout": _TIMEOUT_SECONDS}
        if transport is not None:
            client_kwargs["transport"] = transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            token = await _signin(client, base, admin_email, admin_password)
            return await act(client, base, {"Authorization": f"Bearer {token}"}, clean)
    except PermissionError as e:
        logger.warning(f"[openwebui_sync] {e} — check OPENWEBUI_ADMIN_EMAIL/PASSWORD")
        return OpenWebUISyncResult("failed", str(e), clean)
    except Exception as e:  # never let an Open WebUI problem reach the caller
        logger.warning(f"[openwebui_sync] failed for {clean}: {type(e).__name__}: {e}")
        return OpenWebUISyncResult("failed", f"{type(e).__name__}: {e}", clean)


async def _add(
    client: httpx.AsyncClient,
    base: str,
    headers: Dict[str, str],
    clean: str,
    name: str,
    password: str,
) -> OpenWebUISyncResult:
    """Make one Open WebUI account, an ordinary user of the chat."""
    resp = await client.post(
        f"{base}/api/v1/auths/add",
        json={"name": name or clean, "email": clean, "password": password, "role": "user"},
        headers=headers,
    )
    if resp.status_code == 200:
        logger.info(f"[openwebui_sync] created Open WebUI account for {clean}")
        return OpenWebUISyncResult("created", "account created", clean)
    # Another request created it between the check and the add.
    if resp.status_code == 400 and "already" in resp.text.lower():
        return OpenWebUISyncResult("exists", "account already exists", clean)
    return OpenWebUISyncResult("failed", f"Open WebUI add returned HTTP {resp.status_code}", clean)


async def ensure_openwebui_user(
    email: str,
    name: str,
    password: str,
    *,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> OpenWebUISyncResult:
    """Create the Open WebUI account for ``email`` if it does not exist. Never raises.

    ``transport`` is for tests (httpx.MockTransport); production leaves it None.
    """

    async def _create(
        client: httpx.AsyncClient, base: str, headers: Dict[str, str], clean: str
    ) -> OpenWebUISyncResult:
        if not password:
            return OpenWebUISyncResult("skipped", "no password supplied to sync", clean)
        if await _find_user(client, base, headers, clean):
            logger.info(f"[openwebui_sync] {clean} already exists in Open WebUI")
            return OpenWebUISyncResult("exists", "account already exists", clean)
        return await _add(client, base, headers, clean, name, password)

    return await _as_admin(email, _create, transport)


async def set_openwebui_password(
    email: str,
    name: str,
    password: str,
    *,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> OpenWebUISyncResult:
    """Give the chat account with this email the new password too. Never raises.

    An account from before the two were kept together has none there, and is given one: a new
    password is the only time its password is known here.

    For the account the chat is run with, the setting that holds its password has to change with
    it: see ``keep_admin_password``. Without that the next account could not be made there.
    """

    async def _set(
        client: httpx.AsyncClient, base: str, headers: Dict[str, str], clean: str
    ) -> OpenWebUISyncResult:
        user = await _find_user(client, base, headers, clean)
        if not user:
            return await _add(client, base, headers, clean, name, password)
        resp = await client.post(
            f"{base}/api/v1/users/{user['id']}/update",
            json={
                "role": user.get("role") or "user",
                "name": user.get("name") or clean,
                "email": clean,
                "profile_image_url": user.get("profile_image_url") or "/user.png",
                "password": password,
            },
            headers=headers,
        )
        if resp.status_code != 200:
            return OpenWebUISyncResult(
                "failed", f"Open WebUI update returned HTTP {resp.status_code}", clean
            )
        logger.info(f"[openwebui_sync] new password set in Open WebUI for {clean}")
        return OpenWebUISyncResult("updated", "password changed", clean)

    return await _as_admin(email, _set, transport)


async def remove_openwebui_user(
    email: str, *, transport: Optional[httpx.AsyncBaseTransport] = None
) -> OpenWebUISyncResult:
    """Remove the chat account with this email, and its chats with it. Never raises.

    An account left there after its removal here could still sign in, and was given a new
    read-only account by its next question.
    """

    async def _remove(
        client: httpx.AsyncClient, base: str, headers: Dict[str, str], clean: str
    ) -> OpenWebUISyncResult:
        if is_chat_admin(clean):
            return OpenWebUISyncResult("skipped", "the chat is run with this account", clean)
        user = await _find_user(client, base, headers, clean)
        if not user:
            return OpenWebUISyncResult("absent", "there is no such account in the chat", clean)
        resp = await client.delete(f"{base}/api/v1/users/{user['id']}", headers=headers)
        if resp.status_code != 200:
            return OpenWebUISyncResult(
                "failed", f"Open WebUI delete returned HTTP {resp.status_code}", clean
            )
        logger.info(f"[openwebui_sync] removed the Open WebUI account of {clean}")
        return OpenWebUISyncResult("removed", "account removed", clean)

    return await _as_admin(email, _remove, transport)


def in_words(done: OpenWebUISyncResult) -> str:
    """What happened to the chat account, for the person at the console."""
    if done.status == "skipped" and "is not set" in done.reason:
        return (
            "The chat's accounts are kept separately here, because OPENWEBUI_ADMIN_EMAIL and "
            "OPENWEBUI_ADMIN_PASSWORD are not set: change this person's account there too."
        )
    if done.status == "skipped" and "no email" in done.reason:
        return "This account has no email, so it is for the console only."
    if done.status == "failed":
        return f"The account in the chat was not changed: {done.reason}."
    return {
        "created": f"The same password opens the chat, with {done.email}.",
        "exists": f"The chat had an account with {done.email} already; it keeps its password.",
        "updated": "The chat takes the new password too.",
        "removed": "Their account in the chat, and their chats, are removed too.",
        "absent": "They have no account in the chat.",
    }.get(done.status, f"The account in the chat stays: {done.reason}.")


def is_chat_admin(email: str) -> bool:
    """Whether this is the account the chat was started with."""
    return bool(_norm(email)) and _norm(email) == _norm(settings.OPENWEBUI_ADMIN_EMAIL)


def keepable(password: str) -> bool:
    """Whether a password can be kept in the ``.env`` file as it is."""
    return password.isprintable() and "'" not in password


def keep_admin_password(password: str) -> None:
    """Keep the chat's own admin password, now changed, where the next start finds it."""
    from orchestrator.services import admin_config

    # In single quotes, or Docker Compose reads a "$" or a " #" in it as its own.
    admin_config.apply_env({"OPENWEBUI_ADMIN_PASSWORD": f"'{password}'"})
    settings.OPENWEBUI_ADMIN_PASSWORD = password
