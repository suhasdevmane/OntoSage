# -*- coding: utf-8 -*-
"""The routes behind the console's pages for a building's own material.

Files, the model as lists, registers, readings, opening hours, reports from people and the
questions that got no answer. Each route is thin: the work is in ``orchestrator/services``.

``main.py`` holds the session check and the parts that are told of a change, and gives both to
``router``. That is why this is a function and not a router made on import.
"""

import asyncio
import functools
import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field

from orchestrator.services import (
    admin_config,
    building_files,
    drawings_admin,
    model_admin,
    opening_admin,
    readings_admin,
    readings_file,
    register_tables,
    sheets,
    unanswered,
)
from orchestrator.services.agent import catalogue
from orchestrator.services.building_calendar import refresh_calendar
from orchestrator.services.deliberation.live import sparql_exec
from orchestrator.services.evidence.spatial_facts import default_run_select
from orchestrator.services.record_entity_links import PlaceIndex, load_place_index
from orchestrator.services.shared_looks import looks
from shared.config import settings
from shared.models import APIResponse
from shared.utils import get_logger

logger = get_logger(__name__)

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@dataclass
class Service:
    """What main.py lends to these routes."""

    require_permission: Callable[[str], Any]
    hooks: building_files.Hooks
    readings_changed: Callable[[], Awaitable[None]]
    pool: Callable[[], Any]


class FileText(BaseModel):
    """A new version of a file, typed in the browser."""

    name: str = Field(..., min_length=1, max_length=200)
    text: str = Field(..., max_length=building_files.MAX_TEXT)


class Version(BaseModel):
    """An earlier version to put back."""

    name: str = Field(..., min_length=1, max_length=200)
    version: str = Field(..., min_length=1, max_length=260)


class OneRow(BaseModel):
    """One row of a register, filled in on the page."""

    row: Dict[str, str]


class Hours(BaseModel):
    """The normal opening hours, in words."""

    hours: str = Field(..., min_length=3, max_length=400)


class ClosureIn(BaseModel):
    """A period in which the building, a floor or a room is shut. Times are the building's."""

    id: str = Field("", max_length=400)
    title: str = Field(..., min_length=1, max_length=200)
    start: str = Field(..., min_length=10, max_length=25)
    end: str = Field(..., min_length=10, max_length=25)
    reason: str = Field("", max_length=400)
    of: str = Field("", max_length=400)


class Again(BaseModel):
    """What the person said after looking at an export, and whether to load it now."""

    dates: Optional[str] = Field(None, pattern="^(|day-first|month-first)$")
    zone: Optional[str] = Field(None, max_length=60)
    names: Optional[Dict[str, str]] = None
    go: bool = False


class ReportChange(BaseModel):
    """What the person who looks after reports did with one."""

    status: Optional[str] = Field(None, max_length=24)
    assignee: Optional[str] = Field(None, max_length=200)
    admin_notes: Optional[str] = Field(None, max_length=4000)


def _plainly(route: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """A mistake in what was sent comes back as a sentence, and not as an error 500."""

    @functools.wraps(route)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return await route(*args, **kwargs)
        except FileNotFoundError as exc:
            return APIResponse(success=False, error=f"not found: {exc}", data={})
        except (ValueError, sheets.NotATable, readings_file.NotUnderstood) as exc:
            return APIResponse(success=False, error=str(exc), data={})

    return wrapped


def _download(name: str, content: bytes, kind: str = "application/octet-stream") -> Response:
    called = quote(name.rsplit("/", 1)[-1])
    return Response(
        content,
        media_type=kind,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{called}",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _sent(files: List[UploadFile]) -> List[tuple]:
    """What was uploaded, as (name, content), or ValueError when one is too large."""
    out = []
    for one in files:
        content = await one.read(building_files.MAX_BYTES + 1)
        if len(content) > building_files.MAX_BYTES:
            most = building_files.MAX_BYTES // 1048576
            raise ValueError(f"{one.filename} is larger than {most} MB")
        out.append((one.filename or "file", content))
    return out


async def _book() -> Any:
    return await catalogue.current(sparql_exec, settings.BUILDING_NAMESPACE)


async def _places() -> Optional[PlaceIndex]:
    """The rooms and floors of the model, or None when the graph cannot say."""
    return await looks.get(
        "places", lambda: load_place_index(settings.BUILDING_NAMESPACE, default_run_select)
    )


def _said(result: Dict[str, Any]) -> APIResponse:
    """A saved file, or why it was not saved."""
    ok = bool(result.get("ok", True))
    return APIResponse(
        success=ok, error=None if ok else "; ".join(result.get("wrong") or []), data=result
    )


def router(service: Service) -> APIRouter:
    """Every route of these pages, behind the permission that changing a building needs."""
    api = APIRouter(prefix="/api/v1/admin", tags=["building"])
    admin = Depends(service.require_permission("system:admin"))
    _files(api, admin, service)
    _model(api, admin, service)
    _registers(api, admin, service)
    _readings(api, admin, service)
    _opening(api, admin, service)
    _people(api, admin, service)
    return api


# ------------------------------------------------------------------ files
def _files(api: APIRouter, admin: Any, service: Service) -> None:
    @api.get("/files", response_model=APIResponse, dependencies=[admin])
    async def list_files() -> APIResponse:
        """Every file of the active building, by group, and what it has none of yet."""
        return APIResponse(success=True, data=building_files.listing())

    @api.get("/files/text", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def read_file(name: str) -> APIResponse:
        """One file as text, with its earlier versions."""
        return APIResponse(success=True, data=building_files.read(name))

    @api.get("/files/start", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def start_file(name: str) -> APIResponse:
        """A first version of a file the building does not have."""
        return APIResponse(
            success=True, data={"name": name, "text": building_files.start_text(name)}
        )

    @api.post("/files/check", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def check_file(body: FileText) -> APIResponse:
        """What the start-up would say of this version. Nothing is written."""
        loop = asyncio.get_event_loop()
        said = await loop.run_in_executor(
            None, building_files.check, body.name, body.text.encode("utf-8")
        )
        return APIResponse(
            success=True, data={"ok": said.ok, "wrong": said.wrong, "notes": said.notes}
        )

    @api.put("/files/text", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def save_file(body: FileText) -> APIResponse:
        """Check a version, keep the one before it, and put it to work."""
        return _said(await building_files.save(body.name, body.text.encode("utf-8"), service.hooks))

    @api.post("/files/upload", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def upload_files(
        files: List[UploadFile] = File(...),
        name: str = Form(""),
        floor: Optional[int] = Form(None),
    ) -> APIResponse:
        """Take files, or a zip of them. Each goes where its kind belongs, or is refused by name.

        ``name`` puts one file in the place of the one that has that name.
        """
        given = [f for sent in await _sent(files) for f in building_files.unpack(*sent)]
        if name and len(given) != 1:
            raise ValueError("send one file to take the place of another")
        out = []
        # building.yaml and the model come first: what is checked after them rests on them.
        for filename, content in sorted(given, key=lambda f: not f[0].endswith((".yaml", ".ttl"))):
            try:
                to = name or (
                    filename
                    if filename.startswith("documents/")
                    else building_files.place_for(filename, floor)
                )
                out.append(
                    {"sent": filename, **await building_files.save(to, content, service.hooks)}
                )
            except ValueError as exc:
                out.append({"sent": filename, "ok": False, "wrong": [str(exc)], "notes": []})
        bad = sum(1 for o in out if not o["ok"])
        return APIResponse(
            success=not bad,
            error=f"{bad} of {len(out)} files were not taken" if bad else None,
            data={"files": out},
        )

    @api.get("/drawings", response_model=APIResponse, dependencies=[admin])
    async def list_drawings() -> APIResponse:
        """What was read from each floor's drawings, and the rooms the model does not know."""
        return APIResponse(success=True, data={"floors": drawings_admin.floors()})

    @api.post("/drawings/read", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def read_drawings(floor: Optional[int] = None) -> APIResponse:
        """Read the drawings of one floor, or of all, once more."""
        return APIResponse(success=True, data={"floors": await drawings_admin.read_again(floor)})

    @api.get("/files/download", dependencies=[admin])
    @_plainly
    async def download_file(name: str, version: str = "") -> Any:
        """A file as it is, or as it was."""
        name = building_files.safe_name(name)
        if version:
            return _download(name, building_files.version_bytes(name, version))
        path = building_files.folder() / name
        if not path.is_file() or building_files.kind_of(name) is None:
            raise FileNotFoundError(name)
        return _download(name, path.read_bytes())

    @api.get("/files/zip", dependencies=[admin])
    async def download_all() -> Any:
        """The building's folder as one zip. The passwords are not in that folder."""
        content = await asyncio.get_event_loop().run_in_executor(None, building_files.pack)
        return _download(f"{settings.BUILDING_ID}.zip", content, "application/zip")

    @api.post("/files/restore", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def restore_file(body: Version) -> APIResponse:
        """Put an earlier version back. The present one is kept as the newest of the earlier ones."""
        content = building_files.version_bytes(body.name, body.version)
        return _said(await building_files.save(body.name, content, service.hooks))

    @api.delete("/files", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def remove_file(name: str) -> APIResponse:
        """Take a file away. It is kept among the earlier versions."""
        return _said(await building_files.remove(name, service.hooks))


# ------------------------------------------------------------------ the model as lists
def _model(api: APIRouter, admin: Any, service: Service) -> None:
    @api.get("/model-lists", response_model=APIResponse, dependencies=[admin])
    async def model_lists() -> APIResponse:
        """The rooms, equipment and sensors that were sent as lists, and the words for them."""
        return APIResponse(success=True, data=await model_admin.present())

    @api.get("/model-lists/form", dependencies=[admin])
    async def model_form() -> Any:
        """The three lists as one Excel file."""
        return _download(*await model_admin.form(), _XLSX)

    @api.post("/model-lists", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def take_model_lists(
        files: List[UploadFile] = File(...), save: bool = Form(False)
    ) -> APIResponse:
        """Make the model of the lists, say what is wrong in them, and save it when told to."""
        made = await model_admin.make(await _sent(files))
        data: Dict[str, Any] = {
            "ok": not made.wrong,
            "wrong": made.wrong[:200],
            "wrong_count": len(made.wrong),
            "notes": made.notes,
            "counts": made.counts,
            "file": model_admin.own_file().name,
            "text": made.ttl if len(made.ttl) < 200_000 else "",
            "saved": False,
        }
        if save and not made.wrong:
            done = await building_files.save(data["file"], made.ttl.encode("utf-8"), service.hooks)
            data.update(saved=bool(done["ok"]), ok=bool(done["ok"]), wrong=done["wrong"])
        return APIResponse(success=True, data=data)


# ------------------------------------------------------------------ registers
def _registers(api: APIRouter, admin: Any, service: Service) -> None:
    async def taken(
        kind: str,
        filename: str,
        content: bytes,
        add: bool,
        about: Dict[str, str],
        save: bool,
        dates: str = "",
    ) -> APIResponse:
        places = await _places()
        made = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: register_tables.take(
                kind, filename, content, add=add, about=about, dates=dates, places=places
            ),
        )
        data: Dict[str, Any] = {
            "ok": not made.wrong,
            "wrong": made.wrong[:200],
            "notes": made.notes,
            "document": made.name,
            "rows": len(made.rows),
            "new": made.new,
            "changed": made.changed,
            "gone": made.gone,
            "ask_dates": made.ask_dates,
            "saved": False,
        }
        if save and not made.wrong:
            done = await building_files.save(
                f"documents/{made.name}", made.text.encode("utf-8"), service.hooks
            )
            data.update(ok=done["ok"], saved=done["ok"], wrong=done["wrong"], job=done.get("job"))
        return APIResponse(success=True, data=data)

    @api.get("/registers", response_model=APIResponse, dependencies=[admin])
    async def list_registers() -> APIResponse:
        """Every kind of record, and how many the building has of it."""
        held = await asyncio.get_event_loop().run_in_executor(None, register_tables.listing)
        return APIResponse(success=True, data={"registers": held})

    @api.get("/registers/{kind}", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def one_register(kind: str) -> APIResponse:
        """One kind of record: its columns in words, and its rows."""
        return APIResponse(success=True, data=register_tables.described(kind))

    @api.get("/registers/{kind}/form", dependencies=[admin])
    @_plainly
    async def register_form(kind: str, as_what: str = "xlsx") -> Any:
        """The register as a form to fill in, with the rows it has."""
        name, content = register_tables.form(kind, "csv" if as_what == "csv" else "xlsx")
        return _download(name, content, "text/csv" if as_what == "csv" else _XLSX)

    @api.post("/registers/{kind}", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def take_register(
        kind: str,
        file: UploadFile = File(...),
        add: bool = Form(False),
        save: bool = Form(False),
        about: str = Form("{}"),
        dates: str = Form(""),
    ) -> APIResponse:
        """Take a filled-in form: check it, and save it as the building's register when told to."""
        name, content = (await _sent([file]))[0]
        said = {str(k): str(v) for k, v in dict(json.loads(about or "{}")).items() if v}
        return await taken(kind, name, content, add, said, save, dates)

    @api.post("/registers/{kind}/row", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def add_row(kind: str, body: OneRow) -> APIResponse:
        """Add one record, or change the one with the same first column."""
        row = {k: v.strip() for k, v in body.row.items() if v and v.strip()}
        if not row:
            raise ValueError("fill in at least the columns marked with a star")
        content = sheets.as_csv(list(row), [row])
        return await taken(kind, "row.csv", content, True, {}, True)


# ------------------------------------------------------------------ readings
def _readings(api: APIRouter, admin: Any, service: Service) -> None:
    async def started(job: readings_admin.Job, go: bool) -> APIResponse:
        points = list((await _book()).points.values())
        if not points:
            raise ValueError(
                "the building's model has no sensor that says where its readings are, so no "
                "reading can be placed; add the sensors on the Model page first"
            )
        loop = asyncio.get_event_loop()

        def loaded() -> None:
            asyncio.run_coroutine_threadsafe(service.readings_changed(), loop)

        readings_admin.run(job, points, admin_config.raw_databases(), go, loaded)
        return APIResponse(success=True, data=job.shown())

    @api.get("/readings/sensors", response_model=APIResponse, dependencies=[admin])
    async def sensor_names() -> APIResponse:
        """The names of the model's sensors, to choose from."""
        points = (await _book()).points.values()
        return APIResponse(
            success=True,
            data={
                "names": sorted({p.label or p.local for p in points}),
                "timezone": settings.BUILDING_TIMEZONE,
                "kinds": list(readings_file.SUFFIXES),
            },
        )

    @api.post("/readings", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def send_readings(
        files: List[UploadFile] = File(...), zone: str = Form(""), dates: str = Form("")
    ) -> APIResponse:
        """Take exports of readings and say what is in them. Nothing is loaded yet."""
        zone = (zone or settings.BUILDING_TIMEZONE or "").strip()
        _zone(zone)
        return await started(readings_admin.begin(await _sent(files), zone, dates), False)

    @api.get("/readings/{job_id}", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def readings_job(job_id: str) -> APIResponse:
        """How far it is, and what was understood."""
        return APIResponse(success=True, data=readings_admin.job(job_id).shown())

    @api.post("/readings/{job_id}", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def readings_again(job_id: str, body: Again) -> APIResponse:
        """Look again with what the person said, or load the readings."""
        job = readings_admin.job(job_id)
        if job.busy:
            raise ValueError("it is still being read")
        if body.zone:
            _zone(body.zone)
            job.zone = body.zone
        if body.dates is not None:
            job.dates = body.dates
        if body.names is not None:
            job.names = {k: v for k, v in body.names.items() if v.strip()}
        return await started(job, body.go)

    @api.get("/readings/{job_id}/names", dependencies=[admin])
    @_plainly
    async def names_to_fill_in(job_id: str) -> Any:
        """The names that no sensor has, as a list to complete."""
        points = list((await _book()).points.values())
        content = readings_admin.names_to_fill_in(readings_admin.job(job_id), points)
        return _download("names.csv", content, "text/csv")

    @api.post("/readings/{job_id}/names", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def names_filled_in(job_id: str, file: UploadFile = File(...)) -> APIResponse:
        """A completed list of names: the export is read again with it."""
        job = readings_admin.job(job_id)
        if job.busy:
            raise ValueError("it is still being read")
        name, content = (await _sent([file]))[0]
        job.names.update(readings_admin.names_from(name, content))
        return await started(job, False)


def _zone(said: str) -> None:
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(said)
    except Exception:
        raise ValueError(f"'{said}' is no timezone; write it as Europe/London") from None


# ------------------------------------------------------------------ opening hours
def _opening(api: APIRouter, admin: Any, service: Service) -> None:
    async def whole() -> str:
        found = opening_admin.whole_of(await _book())
        if not found:
            raise ValueError("the model has no building in it yet; add the model first")
        return found

    async def changed() -> APIResponse:
        await service.hooks.graph_changed("")
        try:
            await refresh_calendar(settings.BUILDING_ID, settings.BUILDING_NAMESPACE)
        except Exception as exc:  # the graph has it; the generator of readings reads it later
            logger.warning(f"[opening] calendar file not refreshed: {exc}")
        return APIResponse(success=True, data=opening_admin.read(await whole()))

    @api.get("/opening", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def opening() -> APIResponse:
        """The normal hours, every closure, and the places one can be for."""
        book = await _book()
        places = [
            {"iri": p.iri, "name": p.said, "kind": p.kind}
            for p in book.places.values()
            if p.kind in ("floor", "room")
        ]
        order = sorted(places, key=lambda p: (p["kind"], p["name"].lower()))
        return APIResponse(
            success=True, data={**opening_admin.read(await whole()), "places": order}
        )

    @api.get("/opening/understood", response_model=APIResponse, dependencies=[admin])
    async def understood(hours: str) -> APIResponse:
        """What these hours are read as, one line a day."""
        return APIResponse(success=True, data={"week": opening_admin.week_in_words(hours)})

    @api.put("/opening", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def set_hours(body: Hours) -> APIResponse:
        """Set the normal hours."""
        await opening_admin.set_hours(await whole(), body.hours)
        return await changed()

    @api.post("/opening/closures", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def save_closure(body: ClosureIn) -> APIResponse:
        """Add a closure, or change one made here."""
        given = opening_admin.Closure(**body.model_dump())
        await opening_admin.save_closure(await whole(), given)
        return await changed()

    @api.delete("/opening/closures", response_model=APIResponse, dependencies=[admin])
    @_plainly
    async def remove_closure(id: str) -> APIResponse:
        """Take away a closure made here."""
        await opening_admin.remove_closure(await whole(), id)
        return await changed()


# ------------------------------------------------------------------ what people sent and asked
def _people(api: APIRouter, admin: Any, service: Service) -> None:
    @api.get("/reports", response_model=APIResponse, dependencies=[admin])
    async def list_reports(
        status: str = "",
        category: str = "",
        sent_by: str = Query("people", pattern="^(people|rules)$"),
        limit: int = 200,
    ) -> APIResponse:
        """What people reported in the chat, or the alerts that the building's rules raised."""
        from orchestrator.services.report_intake_service import (
            VALID_STATUSES,
            get_report_intake_service,
        )

        held = await get_report_intake_service().list_admin_reports(
            status=status or None,
            category=category or None,
            building_id=settings.BUILDING_ID,
            sent_by=sent_by,
            limit=max(1, min(limit, 1000)),
        )
        shown = (
            "id category priority status title description location assignee admin_notes "
            "reporter_id created_at updated_at resolved_at"
        ).split()
        return APIResponse(
            success=True,
            data={
                "reports": [{k: r.get(k) for k in shown} for r in held],
                "statuses": list(VALID_STATUSES),
            },
        )

    @api.patch("/reports/{report_id}", response_model=APIResponse, dependencies=[admin])
    async def change_report(report_id: str, body: ReportChange) -> APIResponse:
        """Say what was done with a report. The person who sent it sees the status in the chat."""
        from orchestrator.services.report_intake_service import (
            get_report_intake_service,
        )

        done = await get_report_intake_service().update_status(
            report_id,
            status=body.status,
            assignee=body.assignee,
            admin_notes=body.admin_notes,
        )
        ok = bool(done.get("success"))
        return APIResponse(success=ok, error=None if ok else done.get("error"), data=done)

    @api.get("/unanswered", response_model=APIResponse, dependencies=[admin])
    async def not_answered(days: int = 30) -> APIResponse:
        """The questions that got no answer, or half of one. Never who asked them."""
        pool = service.pool()
        if pool is None:
            return APIResponse(success=False, error="the store of conversations is not up", data={})
        return APIResponse(
            success=True, data=await unanswered.questions(pool, max(1, min(days, 365)))
        )
