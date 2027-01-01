"""The retrieval tools of the product's tool-calling loop (plan of 24 December 2026, v3, S1).

LINEAGE
-------
These began as the seven tools of the comparison assistant (``scripts/instructed_baseline``).
That package is a measuring instrument, so it stays as the study used it; this is the
product's copy. The first version kept the instrument's shape: find a point, copy its id, read
its rows. Measured on the keyed benchmark and on the other two buildings' files, that shape was
the source of most of the loop's remaining errors, so the tools now take a PLACE and a QUANTITY
by name and do the joining themselves:

* an id copied by a model is garbled about one time in ten, and a comparison then had one side
  (BUG-1761 family). No tool asks for an id any more;
* a room and the zone with its name are one place (``catalogue``), so nothing depends on which
  of the two the graph lists first;
* the series that answers is chosen by the building's own stated order, and any other series in
  the place is returned beside it;
* a comparison and a ranking are computed here, and say so when a side has no readings;
* a record is found by its name in every register (``registers``);
* statistics are reduced in the store (``readings``).

EVERY RESULT HAS A STATUS from one closed set, because what the model should do next, and what
kind of answer the turn can give, depend on WHICH nothing it was (lesson: four kinds of nothing):

    ok                  something was found and is in the result
    nothing_matched     the lookup ran and nothing in the model or register matches
    not_found           a place or record the call NAMED is not in the building model
    no_rows_in_window   the series exists and holds no reading in the window asked about
    ambiguous           the name fits several different places; they are listed
    lookup_failed       the lookup did not run to an answer; says nothing about the building
    bad_arguments       the call could not be read; says nothing about the building
    not_permitted       the reader may not be given it; says nothing about the building

ACCESS. Every readings call consults the same policy decision point as the pipeline's readings
lane before any store is read (``_refused_by_policy``), with the reader's role from the RBAC
session. The registers are the ones the register lane already serves to every role.

Building-agnostic: the namespace, the building id and the timezone are the active building's,
and every external service is injected so the tools are tested with fakes and over each
building's own files.
"""

from __future__ import annotations

import asyncio
import bisect
import inspect
import json
import os
import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

from orchestrator.services import units
from orchestrator.services.privacy.enforcement import about_people
from shared.utils import get_logger

from . import access_said, another_period
from . import arguments as args
from . import arrivals_air_alerts, booked_empty, by_meaning
from . import catalogue as cat
from . import (
    closures,
    everyday_names,
    free_times,
    full,
    instruments,
    judgement,
    measured,
    metered,
    next_to,
    one_use,
    open_days,
    opening,
    out_of_hours,
    question_notes,
)
from . import registers as reg
from . import running_total, should_be, suitable, tariffs, upstairs, what_if
from .complete import asks_only_what_is_free
from .readings import Bucket, StoreReader

logger = get_logger(__name__)

OK = "ok"
NOTHING_MATCHED = "nothing_matched"
NOT_FOUND = "not_found"
NO_ROWS = "no_rows_in_window"
AMBIGUOUS = "ambiguous"
FAILED = "lookup_failed"
BAD_ARGUMENTS = "bad_arguments"
#: The reader may not be given it. About the READER, not the building: the data may well exist.
NOT_PERMITTED = "not_permitted"
STATUSES = (
    OK, NOTHING_MATCHED, NOT_FOUND, NO_ROWS, AMBIGUOUS, FAILED, BAD_ARGUMENTS, NOT_PERMITTED,
)  # fmt: skip
#: Statuses that say something about the BUILDING. The others say the lookup did not happen,
#: or that the question was not specific enough for it to.
ABOUT_THE_BUILDING = (OK, NOTHING_MATCHED, NOT_FOUND, NO_ROWS)

RESULT_BUDGET = 6000  # characters of JSON per tool result shown to the model
LATEST_WITHIN_HOURS = 24
MAX_ROWS = 40
#: A list of logged events longer than the first is given as the second, with the rest counted.
LONG_LIST, SHORT_LIST = 24, 12

_STATISTICS = {
    "average": "average", "mean": "average", "avg": "average", "typical": "average",
    "highest": "highest", "max": "highest", "maximum": "highest", "peak": "highest",
    "lowest": "lowest", "min": "lowest", "minimum": "lowest",
    "latest": "latest", "now": "latest", "current": "latest", "newest": "latest",
    # A meter's figure is a total whatever is asked for, and nothing else has one: the result
    # says which it is.
    "total": "average", "sum": "average", "cumulative": "average",
}  # fmt: skip
#: Other words for the values of an argument that takes one of a few. Anything else is
#: refused: "asc" was read as "highest first", so a lowest-first question got the highest room.
_SAME_VALUE = {
    "order": {
        "asc": "lowest first", "ascending": "lowest first", "lowest": "lowest first",
        "low": "lowest first", "min": "lowest first", "smallest first": "lowest first",
        "desc": "highest first", "descending": "highest first", "highest": "highest first",
        "high": "highest first", "max": "highest first", "largest first": "highest first",
        "swing": "highest first", "most": "highest first", "least": "lowest first",
    },
    "statistic": _STATISTICS,
    "every": {"hourly": "hour", "hours": "hour", "1h": "hour", "daily": "day", "days": "day",
              "1d": "day"},
}  # fmt: skip
#: How a quantity's unit is printed when the graph and the label do not say.
_UNIT_OF = {
    "temperature": "°C", "supply_air_temperature": "°C", "return_air_temperature": "°C",
    "leaving_water_temperature": "°C", "entering_water_temperature": "°C", "humidity": "%",
    "co2": "ppm", "noise": "dB", "illuminance": "lux", "occupancy": "people", "pm25": "µg/m³",
    "pm10": "µg/m³", "pm1": "µg/m³", "tvoc": "ppb", "lighting_cct": "K",
}  # fmt: skip
_UNIT_SPELLING = {
    "deg_c": "°C", "degc": "°C", "degrees-celsius": "°C", "percent": "%", "decibel": "dB",
    "db": "dB", "ppm": "ppm", "lux": "lux", "persons": "people",
    "num": "",
    "count": "", "number": "", "unitless": "",
}  # fmt: skip

_STR = {"type": "string"}
_NUM = {"type": "number"}
_WHEN = "in the building's LOCAL time, YYYY-MM-DDTHH:MM"
_PLACE = {
    "type": "string",
    "description": "a room, zone, floor or piece of equipment by the name the person used, "
    "or 'the building' for all of it, or 'outside' for the weather",
}
_QUANTITY = {
    "type": "string",
    "description": "what is measured, in plain words: temperature, CO2, humidity, noise, "
    "light level, people, PM2.5, electricity, water, ...",
}
_STATISTIC = {"type": "string", "enum": ["average", "highest", "lowest", "latest"]}
#: Of a name that fits so many places each is read, and no question is asked back.
#: Machines named in the description of a place; the rest are counted.
_MOST_EQUIPMENT = 30
_FEW_ENOUGH_TO_READ = 4
#: For "which rooms have the most complete data?": a room is ranked by its readings' number.
_HOW_MANY_READ = "number of readings"
_KILOWATTS = {"W": 0.001, "kW": 1.0}
_BY_THE_LAST_HOUR = "the average of the last hour: what the meter counted in it"
#: What a figure of power is read as when the sensors of it cover only a part of the place.
BY_THE_METERS = "what the electricity meters counted, as an average power"


def _disagree(figure: Any, unit: Any, by_the_meter: Optional[float]) -> bool:
    """Whether a power reading is less than half, or more than twice, what the meter counted."""
    if figure is None or not by_the_meter or str(unit) not in _KILOWATTS:
        return False
    times = float(figure) * _KILOWATTS[str(unit)] / float(by_the_meter)
    return not 0.5 <= times <= 2.0


#: For "which room swings the most?": the highest less the lowest reading of each room.
_SWING = "swing"
#: "The average humidity on each floor": answered for the two floors that were read one by one.
#: "Which rooms on floor 5 were too stuffy?" The floor's own sensor cannot say (BUG-2457).
_ASKS_OF_ROOMS_RE = re.compile(
    r"\b(?:which|what|any|how\s+many)\s+(?:(?:of\s+)?(?:the|our|these|those)\s+)?(?:other\s+)?"
    r"(?:rooms?|spaces?)\b(?!\s+(?:temperature|humidity|co2|noise|air)\b)",
    re.IGNORECASE,
)
_EACH_FLOOR_RE = re.compile(
    r"\b(?:each|every|all\s+(?:the\s+|our\s+)?)\s*(?:of\s+the\s+)?floors?\b|"
    r"\b(?:by|per)\s+floor\b|\bfloor\s+by\s+floor\b",
    re.IGNORECASE,
)


def _spec(name: str, description: str, properties: Dict[str, Any], required: List[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


#: The tools as an OpenAI-compatible ``tools`` parameter.
TOOL_SPECS: List[Dict[str, Any]] = [
    _spec(
        "read_now",
        "The newest reading of a quantity in a place: the value, its time and its age. Use it for "
        "'now', 'currently', 'at the moment'. For a floor or the building it reads every room.",
        {"place": _PLACE, "quantity": _QUANTITY},
        ["place", "quantity"],
    ),
    _spec(
        "read_period",
        "Average, highest and lowest of a quantity in a place over one period, and the total of "
        "what a meter counts (electricity, water; its cost and emissions when asked). Give 'above' or "
        "'below' to learn whether, and for how much of the period, a limit was passed. For a "
        "floor or the building it reads every room in one call, names the highest and lowest, and "
        "lists the rooms past the limit: use that for 'which rooms were above ...'.",
        {
            "place": _PLACE,
            "quantity": _QUANTITY,
            "start": {"type": "string", "description": _WHEN},
            "end": {"type": "string", "description": _WHEN},
            "above": {**_NUM, "description": "a limit the question names; else leave out"},
            "below": {**_NUM, "description": "a limit the question names; else leave out"},
        },
        ["place", "quantity", "start", "end"],
    ),
    _spec(
        "compare",
        "Which of two or more places, or periods, is higher or lower: computed here, with every "
        "side's figure and the difference. Each side has a place and a period; to compare two "
        "periods of one place give the same place twice. Leave start and end out to compare now. "
        "For which floor changed the most between two periods give of='floors' and two sides.",
        {
            "quantity": _QUANTITY,
            "statistic": _STATISTIC,
            "sides": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"place": _PLACE, "start": _STR, "end": _STR},
                    "required": ["place"],
                },
            },
            "of": {"type": "string", "enum": ["floors"]},
        },
        ["quantity", "sides"],
    ),
    _spec(
        "rank_places",
        "The rooms of a floor or of the building, or its floors, in order of a quantity: 'which "
        "room is warmest', 'the three quietest rooms on floor 2', 'which floor used the most "
        "electricity'. For occupancy it also gives how full each is and the places left: 'which "
        "floor has the most free desks or seats now', 'which room is fullest', 'is any meeting room "
        "over its capacity'. Leave start and end out for now.",
        {
            "quantity": _QUANTITY,
            "of": {"type": "string", "enum": ["rooms", "floors"]},
            "statistic": {
                "type": "string",
                "enum": [*_STATISTIC["enum"], _HOW_MANY_READ, _SWING],
                "description": f"'{_HOW_MANY_READ}' for which room has the most complete data; "
                f"'{_SWING}' (highest less lowest) for which room varies most or is steadiest",
            },
            "kind": {
                "type": "string",
                "description": "only when the person names a kind of room: meeting room, laboratory",
            },
            "floor": {"type": "string", "description": "e.g. 'floor 3'; leave out for all"},
            "start": _STR,
            "end": _STR,
            "above": {**_NUM, "description": "for the rooms longest above a limit"},
            "order": {"type": "string", "enum": ["highest first", "lowest first"]},
            "top": {"type": "integer"},
        },
        ["quantity", "order"],
    ),
    _spec(
        "read_over_time",
        "How a quantity in a place moved through a period, as one average per hour or per day, "
        "with the highest and lowest of them and the change from start to end. Use it for "
        "'which day', 'what time', 'is it rising', 'the daily average', 'a table of each day'.",
        {
            "place": _PLACE,
            "quantity": _QUANTITY,
            "start": _STR,
            "end": _STR,
            "every": {"type": "string", "enum": ["hour", "day"]},
        },
        ["place", "quantity", "start", "end", "every"],
    ),
    _spec(
        "compare_with_usual",
        "Whether a quantity in a place is normal for it: the period's average beside the same "
        "hours on the same weekday of the weeks before. Use it for 'is that normal', 'unusually "
        "high', 'busier than usual'. Leave start and end out for the last hour.",
        {"place": _PLACE, "quantity": _QUANTITY, "start": _STR, "end": _STR},
        ["place", "quantity"],
    ),
    _spec(
        "what_is_usual",
        "What a quantity NORMALLY is, averaged over the last few days of a kind: 'on a normal "
        "Wednesday', 'usually at night', 'typically at weekends', 'when is it busiest'. For one "
        "place give 'place': its usual figure and its hours. For which room or floor has the most "
        "or least, leave 'place' out and give 'of'. Never answer what is usual from one day.",
        {
            "quantity": _QUANTITY,
            "days": {
                "type": "string",
                "description": "a weekday ('Wednesday'), 'weekdays', 'weekends' or 'every day'",
            },
            "from_time": {"type": "string", "description": "HH:MM, e.g. 22:00 for the night"},
            "to_time": {"type": "string", "description": "HH:MM, e.g. 06:00, the next morning"},
            "place": _PLACE,
            "of": {"type": "string", "enum": ["rooms", "floors"]},
            "kind": {"type": "string", "description": "rooms of one kind only: 'computer lab'"},
            "lowest": {"type": "boolean", "description": "true to put the lowest first"},
            "top": {"type": "integer"},
        },
        ["quantity", "days"],
    ),
    _spec(
        "find_spikes",
        "Sudden rises of a quantity: 'any spikes in noise', 'has water use jumped', 'sudden CO2 "
        "peaks'. Holds each room or floor against what it usually reads at that hour and says "
        "where, when and how high, or that there was none. Without start and end: the last 24 hours.",
        {
            "quantity": _QUANTITY,
            "place": _PLACE,
            "start": {"type": "string", "description": _WHEN},
            "end": {"type": "string", "description": _WHEN},
        },
        ["quantity"],
    ),
    _spec(
        "is_it_running",
        "Whether machines run at this moment: 'is the boiler on', 'are the fans running', 'is the "
        "air conditioning active'. Worked out from what is measured on each: its on/off status, the "
        "water going in and out, the power it draws, or the flow. A service plan says nothing of it.",
        {
            "what": {
                "type": "string",
                "description": "The machine or kind of machine, with its floor if one is meant: "
                "'boilers', 'air handling units on floor 3', 'heat pump'",
            }
        },
        ["what"],
    ),
    _spec(
        "about_this_building",
        "What the building itself is: its size, age, owner, architect, purpose, opening hours and "
        "capacity as recorded, with its floors and rooms counted. Use it for 'how big is this "
        "building', 'how old is it', 'who owns it', 'how many floors'.",
        {},
        [],
    ),
    _spec(
        "find_rooms",
        "The rooms that meet SEVERAL needs at once: 'a quiet room for six that is free at 2pm', "
        "'a bookable room with a projector below 23 degrees'. Give every need the question names "
        "in one call; each is checked for every room, and one nothing is recorded about is named.",
        {
            "readings": {
                "type": "array",
                "description": "limits on the newest reading; for 'quiet' or 'coolest' with no "
                "figure give 'best'; for an empty room give people below 1",
                "items": {
                    "type": "object",
                    "properties": {
                        "quantity": _QUANTITY,
                        "above": _NUM,
                        "below": _NUM,
                        "best": {"type": "string", "enum": ["lowest", "highest"]},
                    },
                    "required": ["quantity"],
                },
            },
            "seats": {
                "type": "integer",
                "description": "the least number of people it must hold; 1 lists the rooms by "
                "how many they hold, biggest first",
            },
            "free_from": {"type": "string", "description": "no booking or class from; " + _WHEN},
            "free_to": {"type": "string", "description": _WHEN},
            "features": {
                "type": "array",
                "items": _STR,
                "description": "what the room must have or be, in the person's words, one each: "
                "projector, bookable, step-free, suitable for calls",
            },
            "kind": {
                "type": "string",
                "description": "only when the person names one: meeting room, office. "
                "'A room to work in' names none: leave out",
            },
            "floor": {"type": "string", "description": "e.g. 'floor 3'; leave out for all"},
        },
        [],
    ),
    _spec(
        "find_places",
        "Rooms, zones, floors and equipment by name or kind, with their floor and the facts the "
        "building model records (type, capacity, ...). Also lists the equipment that stands in a "
        "place or serves it (give the place's name), what a place measures, and "
        "which rooms have a sensor, and how many sensors there are: 'CO2 sensor', 'sensors'.",
        {"text": _STR, "floor": _STR},
        ["text"],
    ),
    _spec(
        "find_record",
        "One record by its name or id, wherever it is held: an asset, a permit, a contract, a "
        "check, a booking. Returns every field, its dates included, and the records linked to "
        "it. Use this FIRST when the question names a particular thing.",
        {"name": _STR},
        ["name"],
    ),
    _spec(
        "query_records",
        "Rows of one register, filtered and counted here. 'where' keeps rows whose field has a "
        "value; 'date_from' and 'date_to' keep rows dated inside them; 'count_by' counts rows "
        "per value of a field. The total is in 'matched'. With no register that fits, lists the "
        "registers the building holds.",
        {
            "register": _STR,
            "where": {"type": "object", "description": "field name -> value it must have"},
            "date_from": _STR,
            "date_to": _STR,
            "date_field": _STR,
            "count_by": _STR,
            "sort_by": _STR,
            "newest_first": {"type": "boolean"},
        },
        ["register"],
    ),
    _spec(
        "query_events",
        "The building's live log for a period: room bookings, maintenance work orders, arrivals "
        "at the entrance, or equipment outages. Gives the total, the count per status, the rows "
        "and how long the finished ones took ('how long do plumbing jobs take': a few months). For "
        "a period that includes now, also what is not finished now, whenever it began. "
        "Bookings of one named room also say whether it is free for the whole period.",
        {
            "kind": {"type": "string", "enum": ["booking", "work order", "arrivals", "outage"]},
            "start": {"type": "string", "description": _WHEN},
            "end": {"type": "string", "description": _WHEN},
            "place": {
                "type": "string",
                "description": "a room or a floor by name, a kind of room ('meeting rooms'), or "
                "'the building'",
            },
            "where": {
                "type": "object",
                "description": 'only those with, e.g. {"priority": "high"} or {"trade": "plumbing"}',
            },
            "count_by": {
                "type": "string",
                "description": "e.g. 'trade', 'priority', 'status', 'room', 'floor'. 'room' for "
                "'which rooms have ...'",
            },
        },
        ["kind", "start", "end"],
    ),
    _spec(
        "query_tables",
        "One SQL SELECT over the building's records, for what the other lookups cannot put: "
        "comparing two fields of a row (stock below its minimum), the oldest or longest of "
        "something, the same thing happening again (group by two columns), what ended in a period, "
        "joining two registers, sums and shares. Tables: every register, named in snake case "
        "(stock_item, work_order); the live logs work_order_log, booking_log, outage_log and "
        "arrivals_log with place, floor, started, ended, hours, status, finished; and rooms with "
        "room, name, kind, floor, holds_people, area_m2. Prefer a log to the register of the same "
        "name. A wrong column or value is answered with the right ones.",
        {
            "sql": {
                "type": "string",
                "description": "SQLite; dates are text like '2026-05-31 14:00:00'; select the "
                "columns that name a row as well as its figures",
            }
        },
        ["sql"],
    ),
    _spec(
        "do_they_move_together",
        "Whether two quantities of a place rise and fall together over a period: 'is CO2 related "
        "to the number of people', 'does noise go up with occupancy'. Works the relation out from "
        "the hourly averages. Take a week or more when no period is named.",
        {
            "place": _PLACE,
            "quantity": _QUANTITY,
            "other_quantity": _QUANTITY,
            "start": {"type": "string", "description": _WHEN},
            "end": {"type": "string", "description": _WHEN},
        },
        ["place", "quantity", "other_quantity", "start", "end"],
    ),
    _spec(
        "what_else_changed",
        "For 'why' a reading is so, or changed: the people, the outside temperature and the "
        "bookings of a period beside another period (compare_start, compare_end) or, without "
        "one, beside what is usual. Says which of them differ. Leave start and end out for now.",
        {
            "place": _PLACE,
            "quantity": {**_QUANTITY, "description": "the reading to be explained"},
            "start": _STR,
            "end": _STR,
            "compare_start": _STR,
            "compare_end": _STR,
        },
        ["place", "quantity"],
    ),
    _spec(
        "what_is_wrong_now",
        "Everything the building's records say is wrong at this moment, in one call: equipment "
        "out of service, alarms not cleared, open incidents, unfinished work orders, whatever a "
        "register marks as defective, and faulty sensors, with counts and the most urgent of "
        "each. Use it for 'any problems', 'what needs attention', 'is anything broken', 'are any "
        "doors faulty', and for how the building is doing. It holds no readings.",
        {
            "about": {
                "type": "string",
                "description": "one kind of thing, e.g. 'doors' or 'fire'; 'sensors', or 'CO2 "
                "sensors on floor 2', names those that are stuck or silent; leave out for the "
                "whole building",
            }
        },
        [],
    ),
    _spec(
        "what_is_due",
        "What is overdue and what is due in the next days, over every register that holds due "
        "dates (tests, inspections, servicing, reviews, cleaning, stock), with the unfinished "
        "work orders. Use it for 'what needs doing this week', 'is anything overdue', 'what is "
        "coming up'. 'about' keeps one subject, e.g. 'fire'.",
        {
            "days_ahead": {"type": "integer", "description": "7 when no period is named"},
            "about": _STR,
        },
        [],
    ),
    _spec(
        "what_changed",
        "What began, ended, was raised or fell due since a moment, over every log and register: "
        "closures, equipment outages, work orders, alarms and dated records. Use it for 'what "
        "changed since Monday', 'what happened while I was away', 'did anything go wrong "
        "overnight'. It compares no readings.",
        {
            "since": {"type": "string", "description": _WHEN},
            "until": {"type": "string", "description": "leave out for now"},
        },
        ["since"],
    ),
    _spec(
        "what_can_be_done",
        "What this assistant and its alerts can and cannot do in this building: whether anybody is "
        "warned and by which rules, whether anything can be controlled, what it remembers, and "
        "what its sensors cannot tell. For 'can you', 'will I be told', 'can I change'.",
        {},
        [],
    ),
    _spec(
        "what_is_measured",
        "Which quantities this building has readings of, with the number of sensors and rooms, "
        "the floors, and the first day of readings: 'what data do you have', 'how far back does "
        "it go', 'how often is it recorded'. Also what is known of the sensors themselves: how "
        "accurate, when calibrated, which calibrations are overdue. 'about' keeps one kind, e.g. "
        "'air quality'; 'place' keeps one room or floor. It gives no readings.",
        {"about": _STR, "place": _STR},
        [],
    ),
    _spec(
        "find_facility_or_topic",
        "Facilities (toilets, kitchens, first aid, printers, parking, ...), where they are and "
        "how many per floor, and how-to topics (opening hours, who to contact, how to report or "
        "book) the building describes. Give 'floor' only when the question names one.",
        {"text": _STR, "floor": {"type": "string", "description": "e.g. 'floor 3'"}},
        ["text"],
    ),
    _spec(
        "search_documents",
        "Passages from the building's uploaded documents, with document names. Use it for "
        "policies and procedures, and not for a fact a register or a sensor holds.",
        {"query": _STR},
        ["query"],
    ),
]

#: Offered, and made before the model is asked, with AGENT_SEARCH_BY_MEANING.
SEARCH = "search_everything"
SEARCH_SPEC = _spec(
    SEARCH,
    "Everything the building holds, searched at once by meaning: how-to topics, facilities, every "
    "register and its rows, and the live logs of jobs, outages, bookings and arrivals. Use it "
    "when you do not know which of them holds a thing, or when a lookup did not find it. It gives "
    "the nearest few rows, each with the lookup that reads more. It holds no sensor readings.",
    {"text": {"type": "string", "description": "the thing, in a few words"}},
    ["text"],
)

TOOL_NAMES = tuple(s["function"]["name"] for s in TOOL_SPECS) + (SEARCH,)


#: What ``rank_places`` puts in order.
_RANKED_RE = re.compile(r"\s*(?:room|zone|space|floor|level|store?y)", re.IGNORECASE)


def _takes(name: str) -> List[str]:
    """The arguments a lookup takes."""
    return [p for p in inspect.signature(getattr(Toolbox, name)).parameters if p != "self"]


def by_meaning_on() -> bool:
    """Whether what the building holds is also searched by meaning."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_SEARCH_BY_MEANING", False))


def tools_offered() -> List[Dict[str, Any]]:
    """The lookups the model may choose from."""
    return [*TOOL_SPECS, SEARCH_SPEC] if by_meaning_on() else TOOL_SPECS


_EVENT_KINDS = {
    "booking": "booking",
    "work order": "workorder",
    "arrivals": "access",
    "outage": "asset_outage",
}


def _event_kind(said: Any) -> str:
    """The one kind of logged event a phrase names, or "".

    "Room booking" and "maintenance work orders" are how a register and a person put it; only
    the bare kind was read, and the question then went to a document that lists sixteen of them.
    """

    def singular(text: Any) -> set:
        spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text or "")).replace("_", " ").lower()
        return {w[:-1] if w.endswith("s") else w for w in re.findall(r"[a-z]+", spaced)}

    have = singular(said)
    named = [kind for kind in _EVENT_KINDS if singular(kind) <= have]
    return named[0] if len(named) == 1 else ""


#: What a model puts in "kind" of the live log for one of the four. Not used for a register's
#: name, where "asset" and "maintenance" are other things.
_KIND_MEANT = (
    (re.compile(r"\b(?:out\s+of\s+(?:service|order|action)|lifts?|elevators?|plant|equipment|assets?|"
                r"faults?|failures?|breakdowns?|downtime|wi-?fi|network)\b", re.I), "outage"),
    (re.compile(r"\b(?:maintenance|repairs?|jobs?|tickets?)\b", re.I), "work order"),
    (re.compile(r"\b(?:reservations?|meetings?)\b", re.I), "booking"),
    (re.compile(r"\b(?:visitors?|entries|entrance|footfall|people)\b", re.I), "arrivals"),
)  # fmt: skip


def _kind_meant(said: Any) -> str:
    """The kind of logged event asked for in other words: "out of service" is an outage.

    Refused, it was not asked again, and the answer said that no lift is out of service.
    """
    return next((kind for reads, kind in _KIND_MEANT if reads.search(str(said or ""))), "")


#: "Outside temperature" asked of a room was the room's own, given as the outside's: 23.6 °C in
#: December (BUG-1909). "Outside" is a place, with a sensor of its own or with none.
_OF_THE_OUTSIDE_RE = re.compile(
    r"^\s*(?:the\s+)?(?:outside|outdoors?|external|exterior)[\s_]+(?:air[\s_]+)?(?P<a>(?:air\s+)?"
    r"(?:temperature|(?:relative\s+)?humidity|co2|noise|light|pressure))\s*$|"
    r"^\s*(?P<b>temperature|(?:relative\s+)?humidity|co2|noise|light)\s+(?:outside|outdoors)\s*$",
    re.IGNORECASE,
)


def _of_the_outside(tool: str, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Read a quantity said to be the outside's there; a refusal where a tool ranks rooms."""
    said = _OF_THE_OUTSIDE_RE.match(str(given.get("quantity") or ""))
    if not said or tool == "do_they_move_together":  # it reads its two quantities one by one
        return None
    if tool == "rank_places":
        return {
            "status": BAD_ARGUMENTS,
            "error": "the outside is one place and not a room's: use read_now with place 'outside'",
        }
    given["quantity"] = said.group("a") or said.group("b")
    sides = given.get("sides")
    if isinstance(sides, list):
        # "The room beside the outside" names it already; two periods of the outside do not.
        named = any(cat.is_outside(s.get("place")) for s in sides if isinstance(s, dict))
        if not named:
            given["sides"] = [
                {**s, "place": "outside"} if isinstance(s, dict) else s for s in sides
            ]
    elif "place" in given:
        given["place"] = "outside"
    return None


_GROUND_FLOOR_RE = re.compile(r"\bground[\s-]+floor\b", re.IGNORECASE)

_ONE_OF = {
    (s["function"]["name"], name): list(p["enum"])
    for s in TOOL_SPECS
    for name, p in s["function"]["parameters"]["properties"].items()
    if p.get("enum") and name in _SAME_VALUE
}


def _one_of(tool: str, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Put each closed-list argument in its listed form; a refusal when one has no such form."""
    for name, value in given.items():
        listed = _ONE_OF.get((tool, name))
        if listed is None or value in listed:
            continue
        said = " ".join(str(value).lower().replace("_", " ").split())
        known = said if said in listed else _SAME_VALUE[name].get(said)
        if known is None:
            return {"status": BAD_ARGUMENTS, "error": f"{name} is one of {listed}, not '{value}'"}
        given[name] = known
    return None


#: The tools that read one quantity, and what is said once when several are read together.
_ENERGY_ASKED_RE = re.compile(r"\b(?:energy|electric\w*|consum\w+|kwh)\b", re.IGNORECASE)
_READS_ONE_QUANTITY = frozenset(
    {"read_now", "read_period", "read_over_time", "compare", "compare_with_usual", "rank_places"}
)
_SAID_ONCE = frozenset({"status", "place", "note", "other_sensors_there", "records_about_it"})


def _area_of(book: cat.Catalogue, room: cat.Place) -> str:
    """A room's stated area, in the unit its model gives it in, or ""."""
    size = book.area_m2.get(room.iri)
    return book.area_said.get(room.iri) or (f"{size:g} m²" if size else "")


#: What a floor's figure of people is, when its rooms are added up.
_PEOPLE_ON_A_FLOOR = (
    "the people on the floor at one time, its rooms added up, on average through the whole period "
    "with its nights: which floor is used most is told by it, and no floor's figure is of one room"
)
_PEOPLE_AT_ONCE = (
    "the people here at one time, {n} rooms added up, on average through the whole period with its "
    "nights and closed days: say 'on average at any one time'"
)
#: "the second floor", "floor 2", "on level 3".
_A_FLOOR_SAID_RE = re.compile(
    r"\b(?:floor|level|storey)\s*-?\d{1,2}\b|\b(?:ground|first|second|third|fourth|fifth|sixth|seventh|"
    r"eighth|ninth|tenth|top|\d{1,2}(?:st|nd|rd|th))\s+(?:floor|level|storey)\b",
    re.IGNORECASE,
)


def _what_the_end_is(stat: str, have: Sequence["_Read"]) -> Dict[str, str]:
    """What a floor's highest or lowest is: one reading of one room, and no average.

    "Floor 4 had an average CO2 level of 1,149 ppm" was said of the highest single reading in it.
    """
    if stat not in ("highest", "lowest") or all(r.is_total for r in have):
        return {}
    return {"each_value_is": f"the {stat} single reading in any room of the floor, not an average"}


def _none_stands_out(values: Sequence[float], unit: str, of: str) -> Dict[str, str]:
    """That places in an order all have one figure, so that none is the most.

    "The Ground Floor had the most people yesterday, with 0.0": the building was shut that day.
    """
    if len(values) < 2 or len({_figure(v) for v in values}) > 1:
        return {}
    same = _figure(values[0])
    none = "nobody was counted in any of them" if unit == full.PEOPLE and not same else ""
    return {
        "none_stands_out": f"all {len(values)} {of} have the same figure, {same} {unit or ''}".rstrip()
        + f": say {none or 'that'}, and name none as the most or the least"
    }


def _age_in_words(age: timedelta) -> str:
    """ "6 hours 34 minutes", where the answer said "393.8 minutes old"."""
    minutes = max(0, round(age.total_seconds() / 60))
    if minutes < 1:
        return "less than a minute"
    hours, left = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = [(days, "day"), (hours, "hour"), (0 if days else left, "minute")]
    return " ".join(f"{n} {unit}{'s' * (n != 1)}" for n, unit in parts if n)


#: A code or a dotted number standing alone, as people write a room: "3.08", "RM731", "B-12".
_BARE_NAME_RE = re.compile(
    r"(?<![\w.:/-])(?<!room )(?<!zone )(?<!Room )(?<!Zone )"
    r"(?P<name>[A-Za-z]{0,4}-?\d+(?:[.\-]\d+)*[A-Za-z]?)"
    r"(?![\w:/%°-])(?!\.\d)(?!\s*(?:%|°|(?:degrees?|celsius|ppm|lux|db|kwh?|m2|hours?|hrs?|minutes?|"
    r"mins?|am|pm|people|persons?|percent|metres?|meters?)\b))",
)


#: Rooms in the plural, by what they are for.
_ROOMS_OF_A_KIND_RE = re.compile(
    r"\b(?:rooms|spaces|labs|laboratories|offices|studios|theatres|kitchens|toilets|classrooms|"
    r"boardrooms|workshops|libraries|stores)\b",
    re.IGNORECASE,
)

#: Words beside a quantity that say how, where or when it is read, and not another quantity.
_SAYS_HOW_READ = by_meaning.stems(
    "level levels reading readings sensor sensors meter meters metered value values average mean "
    "total sum maximum minimum highest lowest peak latest current newest live recent hourly daily "
    "weekly monthly usage used use consumption consumed demand load draw amount quantity rate "
    "percentage percent relative absolute ambient indoor inside outdoor outside external internal "
    "room rooms zone zones floor floors office lab space air supply return zone mean intensity "
    "state states status radiation concentration ppm degrees celsius lux db decibels kwh kw litres index quality comfort"
)


#: What a quantity is called to people, where the quantity map has a name of its own for it.
_MAP_NAMES = {
    "energy_submeter": "the electricity used",
    "energy_consumption": "the energy used",
    "water_flow": "the water used",
    "unexpected_open_window": "whether it is open",
}
#: Words that make another quantity of the one they stand beside, whatever that is called here:
#: "reactive power" was read from the electricity meters, whose map calls them "energy submeter".
_MAKES_ANOTHER = by_meaning.stems(
    "reactive apparent factor frequency pitch price tariff cost bill efficiency saving saved wasted "
    "lost loss leak colour color spectrum harmonic harmonics quality forecast predicted target limit"
)
#: Words of a quantity that name no quantity and no part of one.
_FILLER = frozenset("the a an of in on at for is are and to its our this that what how".split())


def _said_beyond(quantity: str, specs: Sequence[Any]) -> set:
    """The words of a quantity that go beyond what the specs found for it measure."""
    if not quantity or any(isinstance(s, _Words) for s in specs):
        return set()
    named = " ".join(
        str(x).replace("_", " ") for s in specs for x in (s.name, getattr(s, "label", ""))
    )
    said, measured = by_meaning.stems(quantity), by_meaning.stems(named)
    if not said & measured:  # the quantity by another name: "stuffiness" is CO2
        return (said & _MAKES_ANOTHER) - measured if len(said) > 1 else set()
    return said - measured - _SAYS_HOW_READ


def _closest(said: str, specs: Sequence[Any]) -> List[Any]:
    """The quantities named in full by a phrase, without those another of them already includes.

    "Supply air temperature" was read as that and as temperature, so any air temperature could
    answer it; "chilled water flow" as any water flow (BUG-1859).
    """
    words = set(re.findall(r"[a-z0-9.]+", said.lower()))
    labels = [str(getattr(s, "label", "") or s.name).lower() for s in specs]
    named = [(s, set(re.findall(r"[a-z0-9.]+", label))) for s, label in zip(specs, labels)]
    whole = [(s, w) for s, w in named if w and w <= words]
    return [s for s, w in whole if not any(w < other for _, other in whole)] or list(specs)


#: The same wherever it stands, also after "room": the building's own names decide which it is.
_ANY_NAME_RE = re.compile(
    r"(?<![\w.:/-])([A-Za-z]{0,4}-?\d+[.\-]\d+[A-Za-z]?|[A-Za-z]{1,4}\d+[A-Za-z]?)\b"
)
#: Words that stand for a place said before.
_POINTS_BACK_RE = re.compile(
    r"\b(?:there|it|both|either|that\s+(?:room|place|one|space|lab|office)|those|these|them)\b",
    re.IGNORECASE,
)

#: A register field that says when something is to happen.
_NEXT_FIELD_RE = re.compile(r"next|due|expir|renew|review|until", re.IGNORECASE)


#: Any word that could say when. Wide on purpose: only a question with none of them has left
#: the time out.
_SAYS_WHEN_RE = re.compile(
    r"\d|\b(?:to(?:day|night|morrow)|yesterday|now|current\w*|recent\w*|latest|newest|oldest|last|"
    r"past|previous\w*|next|coming|upcoming|forthcoming|future|since|until|till|before|after|"
    r"during|between|within|ago|ever|yet|still|over ?due|due|expir\w*|planned|scheduled?|when|"
    r"dates?|times?|now|soon|early|earlier|late|later|minutes?|hours?|days?|daily|weeks?|"
    r"weekly|weekends?|months?|monthly|quarters?|terms?|semesters?|seasons?|years?|yearly|annual\w*|"
    r"mornings?|afternoons?|evenings?|nights?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"winter|spring|summer|autumn|christmas|easter|holidays?)\b",
    re.IGNORECASE,
)


_ASKS_HOW_OLD_RE = re.compile(
    r"\bhow\s+old\b|\bwhat\s+age\b|\bhow\s+long\s+(?:have|has|had)\b|\bsince\s+when\b",
    re.IGNORECASE,
)

#: "Which floor is warmest?", and no room in the question that could be meant in its place.
_ASKS_WHICH_FLOOR_RE = re.compile(
    r"^(?!.*\b(?:rooms?|zones?|labs?|laborator(?:y|ies)|offices?|spaces?|areas?)\b).*"
    r"\b(?:which|what)\s+(?:of\s+the\s+)?(?:floors?|levels?|store?ys?)\b"
    r"(?!\s+(?:is|are)\s+(?:it|that|this|they|the)\b)"
    r"|^(?!.*\b(?:rooms?|zones?|labs?|laborator(?:y|ies)|offices?|spaces?|areas?)\b).*"
    r"\b(?:(?!near|low|high)[a-z]+est|(?:most|least)\s+[a-z]+)\s+(?:floors?|store?ys?)\b",
    re.IGNORECASE | re.DOTALL,
)

#: The highest reading of a meter is a peak, and the question says so when it wants one.
_ASKS_A_PEAK_RE = re.compile(
    r"\b(?:peak\w*|spik\w+|maximum|max|demand|highest\s+(?:single\s+)?(?:reading|value|load|point)|"
    r"at\s+(?:its|their)\s+(?:highest|most|worst|lowest))\b",
    re.IGNORECASE,
)

#: "Which rooms had the most people in them yesterday?": how many were there together, and not the
#: average of a day and a night.
_HAD_THE_MOST_PEOPLE_RE = re.compile(
    r"\b(?:ha[dsv]e?|held|saw|got|with)\s+(?:the\s+)?(?:most|largest\s+number\s+of|highest\s+number\s+of)"
    r"\s+(?:people|students|staff|visitors|users|occupants)\b",
    re.IGNORECASE,
)

#: "Floor 3" or "the ground floor" and no more, which says where and not what kind of room.
_ONLY_A_FLOOR_RE = re.compile(
    r"^\W*(?:the\s+)?(?:(?:floor|level|store?y)\s*-?\d{1,2}|(?:ground|top|lowest|highest|first|second|third|"
    r"fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d{1,2}(?:st|nd|rd|th))\s+(?:floor|level|store?y))\W*$",
    re.IGNORECASE,
)

#: What is ending, or has ended: a contract, a warranty, a certificate.
_ASKS_WHAT_ENDS_RE = re.compile(
    r"\b(?:end(?:s|ed|ing)?|expir\w*|run(?:s|ning)?\s+out|renew\w*|laps\w*|finish\w*|"
    r"out\s+of\s+(?:warranty|contract|date|cover))\b",
    re.IGNORECASE,
)

#: "When do they end?" asks for a date and gives none. Read as a period, the model's own guess of
#: two years stood, and two of nine contracts were left out (BUG-2024).
_ASKS_WHEN_RE = re.compile(
    r"\bwhen\s+(?:do|does|did|is|are|was|were|will|has|have|can|should)\b", re.IGNORECASE
)


#: "Is anything unusual late at night?": the hours of every night, and no period.
_OF_EVERY_DAY_RE = re.compile(
    r"\b(?:(?:late|early)\s+)?at\s+nights?\b|\bin\s+the\s+(?:evenings|mornings|afternoons|nights)\b"
    r"|\bat\s+weekends\b|\bafter\s+dark\b|\bout\s+of\s+hours\b",
    re.IGNORECASE,
)


_TOP_FLOOR_RE = re.compile(
    r"\b(?:the\s+)?(?:top|topmost|uppermost|highest)\s+(?:floor|level|storey)\b", re.IGNORECASE
)
#: So few that an answer can name them all.
_FEW_TO_NAME = 5
#: The question is of a time behind us.
_GONE_BY_RE = re.compile(
    r"\b(?:was|were|had|did|last|yesterday|ago|previous(?:ly)?|earlier)\b", re.IGNORECASE
)
#: A day is given by its date, or by another word than the name of the day.
_A_DATE_RE = re.compile(
    r"\d{4}-\d\d|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d|\d/\d|\b(?:today|tomorrow|tonight)\b",
    re.IGNORECASE,
)
_SAY_THE_NEAREST = (
    ": say so first, then name the rooms with the nearest numbers and ask whether one of them is "
    "meant"
)


def _numbered_near(asked: str, names: Sequence[str]) -> List[str]:
    """The names whose number is nearest to one that no place has: 3.46 and 3.48 for 3.47."""
    said = re.search(r"\b([A-Za-z]{0,4}-?(?:\d+[.\-])?)(\d{1,4})[A-Za-z]?\s*$", str(asked or ""))
    if not said:
        return []
    start, number = said.group(1).lower(), int(said.group(2))

    def _near(before: str) -> List[Tuple[int, str]]:
        found = []
        for name in names:
            for m in re.finditer(rf"(?<![\w.]){before}(\d{{1,4}})[A-Za-z]?\b(?!\.\d)", name, re.I):
                away = abs(int(m.group(1)) - number)
                if 0 < away <= 3:
                    found.append((away, name))
                    break
        return found

    # "Room 105", in a building whose rooms are RM104 and RM107.
    near = _near(re.escape(start)) or ([] if start else _near(r"[A-Za-z]{1,4}[-. ]?"))
    return [name for _, name in sorted(set(near))[:4]]


def _names_no_period(question: str) -> bool:
    """Whether a question says nothing of when: no date, no "last week", no "still"."""
    left = _OF_EVERY_DAY_RE.sub(" ", _ASKS_WHEN_RE.sub(" ", question or ""))
    return bool(question) and not _SAYS_WHEN_RE.search(left)


def _any_time_is_no_period(start: str, end: str) -> Tuple[str, str]:
    """A period of a lifetime is how a model fills in "at any time"; it filters nothing.

    "Count the service schedules" came with 1970 to 2100, which left out the eight that hold no
    date: 17 of 25.
    """
    years = [int(m.group()) for m in (re.match(r"\d{4}", str(x or "")) for x in (start, end)) if m]
    return ("", "") if len(years) == 2 and years[1] - years[0] >= 50 else (start, end)


#: Lookups that start from a register or a passage the model chose, and can so pass by the one
#: record the question names.
_MAY_MISS_A_RECORD = frozenset({"query_records", "search_documents"})

#: How pressing a logged thing is, by the words logs use for it.
_PRESSING = {
    "critical": 0,
    "emergency": 0,
    "urgent": 0,
    "high": 1,
    "medium": 2,
    "normal": 2,
    "low": 3,
}
#: A question whose answer changes when the day something was due has gone by.
#: Groups of a register whose sums are given each on its own line.
_GROUPS_ADDED_UP = 12
_ASKS_IF_DUE_RE = re.compile(
    r"\b(?:due|over ?due|late|missed|outstanding|laps\w+|expir\w+|out[- ]of[- ]date|up[- ]to[- ]date|"
    r"current(?:ly)?|valid|incomplete|compl(?:y|iant|iance|ete|eted)|inspect\w*|test(?:s|ed|ing)?|"
    r"check(?:s|ed)?|audit\w*|review\w*|servic(?:ed|ing)|maint\w+|when|next|still|evidence\w*)\b",
    re.IGNORECASE,
)
#: Rooms, trades or floors a count is given for, each with its number.
_COUNTED = 60
#: A record that waits for somebody, by the words registers use for it.
_OPEN_RE = re.compile(
    r"^(?:open|new|raised|reported|detected|active|assigned|in[ _-]?progress|pending|outstanding|"
    r"overdue|unresolved|on[ _-]hold|awaiting.*)$",
    re.IGNORECASE,
)
_FINISHED_RE = re.compile(r"^(?:done|closed|completed?|resolved|finished|cancel\w*)$", re.I)


def _most_urgent(rows: Sequence[Dict[str, Any]], show: int = 5) -> Dict[str, Any]:
    """The unfinished rows by priority, and the first few, longest open first.

    "What needs attention first?" is asked of 250 open work orders, of which ten were shown in
    the order they were raised.
    """
    unfinished = [
        r
        for r in rows
        if str(r.get("priority") or "").lower() in _PRESSING
        and not _FINISHED_RE.match(str(r.get("status") or ""))
    ]
    if not unfinished:
        return {}
    unfinished.sort(key=lambda r: (_PRESSING[str(r["priority"]).lower()], str(r.get("start"))))
    counts = Counter(str(r["priority"]).lower() for r in unfinished)
    return {
        "unfinished_by_priority": dict(sorted(counts.items(), key=lambda kv: _PRESSING[kv[0]])),
        "most_urgent_unfinished": unfinished[:show],
    }


def _listed(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The rows of a log as a list that a person can read, and how many it leaves out.

    Given 36 of 129 open work orders the model wrote out all 36, for 25 seconds, and then again
    because "93 more" stood in nothing it had been given (BUG-1931).
    """
    out: Dict[str, Any] = {"rows": list(rows), "rows_shown": len(rows), "rows_in_all": len(rows)}
    if len(rows) > LONG_LIST:
        urgent = _most_urgent(rows, SHORT_LIST).get("most_urgent_unfinished") or []
        out["rows"] = urgent if len(urgent) == SHORT_LIST else list(rows)[:SHORT_LIST]
        out["rows_shown"], out["rows_not_shown"] = SHORT_LIST, len(rows) - SHORT_LIST
        order = "the most urgent" if out["rows"] is urgent else "the first to begin"
        out["rows_are"] = (
            f"{order} {SHORT_LIST}; give the number of all of them, these, and how many more "
            "there are, and offer to narrow it down by floor, trade or priority"
        )
    return out


def _not_finished_now(
    rows: Sequence[Dict[str, Any]], now: str, show: int = 12, by_room: bool = False
) -> Dict[str, Any]:
    """What is unfinished at this moment, whatever day it began, one line for each asset.

    Of fifteen open outages, listed by date, two were of the main lift. The summary of the
    building said that no lift is out of service (BUG-1900).
    """
    still = [
        r
        for r in rows
        if not _FINISHED_RE.match(str(r.get("status") or "")) and str(r.get("start") or "") <= now
    ]
    if not still:
        return {}
    out: Dict[str, Any] = {
        "in_all": len(still),
        "by_status": dict(Counter(str(r.get("status") or "") for r in still)),
    }
    first = min(still, key=lambda r: str(r.get("start") or "9"))
    if re.match(r"\d{4}-\d\d-\d\d", str(first.get("start") or "")):
        # "How long has the oldest one been open?" was answered with one that was completed after
        # 98 hours, because only the most urgent were given with their dates (BUG-2383).
        begun = datetime.fromisoformat(str(first["start"])[:10])
        out["open_the_longest"] = {
            **{k: v for k, v in first.items() if v and k != "end"},
            "open_for_days": (datetime.fromisoformat(now[:10]) - begun).days,
        }
    rooms = Counter(str(r.get("place") or "(not recorded)") for r in still)
    if by_room and 1 < len(rooms) <= _COUNTED:
        # "Which rooms have open high-priority jobs?": the five longest open were all it said.
        out["how_many_in_each_room"] = dict(rooms.most_common())
    assets: Dict[str, Dict[str, Any]] = {}
    for r in sorted(still, key=lambda r: str(r.get("start"))):
        if not r.get("asset"):
            continue
        one = assets.setdefault(
            str(r["asset"]),
            {"asset": r["asset"], "kind": r.get("asset_kind", ""), "since": r["start"], "why": []},
        )
        if r.get("reason") and r["reason"] not in one["why"]:
            one["why"].append(r["reason"])
    if assets:
        kinds = Counter(str(a["kind"]) for a in assets.values())
        out["assets_by_kind"] = dict(sorted(kinds.items(), key=lambda kv: (kv[1], kv[0])))
        # A kind with one asset first: the lift is not to be the ninth line after eight screens.
        out["out_of_service"] = sorted(
            assets.values(), key=lambda a: (kinds[str(a["kind"])], str(a["kind"]), a["since"])
        )[:show]
    return {"not_finished_now_whenever_it_began": out}


def _open_from_before(
    book: Any, rows: Sequence[Any], dated_by: str, date_from: str, show: int = 5
) -> Dict[str, Any]:
    """The records still open that began before a period which holds none.

    "What is wrong at the moment?" is looked up as the records dated today. There were none, and
    the answer was that the building has no problems, with 18 of them open (BUG-1893).
    """
    field = book.field_named(rows, "status")
    if not field:
        return {}
    still = [
        r
        for r in rows
        if _OPEN_RE.match(r.value(field).strip())
        and (not date_from or str(r.fields.get(dated_by, "")) < str(date_from))
    ]
    if not still:
        return {}
    still.sort(key=lambda r: r.value(dated_by), reverse=True)
    return {
        "open_from_before_this_period": {
            "matched": len(still),
            "rows": [r.shown() for r in still[:show]],
        }
    }


#: A room is wanted that can be booked. The model gave the seats, the hour and the noise of
#: "a quiet room we can book for six", and left this out in one run of two (BUG-1895).
#: Words that ask whether a room can be had at a time, and not only what it is like.
_WHEN_FREE_RE = re.compile(
    r"\b(?:free|available|fit|book|reserve|hold|host|use|space\s+for|room\s+for)\b", re.IGNORECASE
)
_TO_BOOK_RE = re.compile(
    r"\b(?:(?:can|could|to|and)\s+(?:i\s+|we\s+)?(?:book|reserve)|bookable|"
    r"(?:book|reserve)\s+(?:a|one))\b",
    re.IGNORECASE,
)

#: Asked where to sit "for a long reading session", the model searched the offices only and sent
#: the person to somebody's. A short text may go on from a question that did name one.
_AN_OFFICE_RE = re.compile(r"\b(?:offices?|desks?|workstations?|workplaces?)\b", re.IGNORECASE)


def _guessed_an_office(kind: str, question: str) -> bool:
    """Whether a room search was narrowed to offices that the question does not mention."""
    return (
        bool(_AN_OFFICE_RE.search(kind or ""))
        and len((question or "").split()) >= 6
        and not _AN_OFFICE_RE.search(question)
    )


#: Words by which a question may mean one floor, or a place that stands on one, without its number.
_MAY_MEAN_A_FLOOR_RE = re.compile(
    r"\b(?:floors?|levels?|store?ys?|basement|ground|upstairs|downstairs|top|bottom|up|down|here|"
    r"there|where|my|our|near(?:by|est|er)?|next\s+(?:to|door)|close|closest|around|beside|same|"
    r"(?:this|that|these|those)(?!\s+(?:past\s+|last\s+)?(?:week|month|year|quarter|term|"
    r"weekend|day|time|hour|minute|moment|morning|afternoon|evening|night|spring|summer|autumn|"
    r"winter)))\b",
    re.IGNORECASE,
)
#: The lookups that search every floor unless they are told of one.
_SEARCHES_FLOORS = frozenset({"rank_places", "find_rooms"})


def _names_a_place(book: cat.Catalogue, question: str) -> bool:
    """Whether a room, a zone or a machine of the building is named in a question."""
    said = f" {' '.join(cat.tokens(question))} "
    places = (p for p in book.places.values() if p.kind not in ("floor", "building"))
    return any(name and f" {' '.join(name)} " in said for p in places for name in p.names)


_A_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}$")

#: A longer register is a log (every arrival, every alarm), and what holds now is not in it.
_HOLD_ROWS = 300

#: A register field that says where a row is.
_PLACE_FIELD_RE = re.compile(r"place|room|space|location|where|area", re.IGNORECASE)

#: A period shorter than this is one moment: what is open at it is asked, not what began in it.
_A_MOMENT = timedelta(minutes=2)
#: So many days without one entry are a gap in a log, when as many days beside them hold this many.
_A_GAP_DAYS = 13
_KEPT_BESIDE_A_GAP = 10

#: A register field that says how far a row has come.
_STATUS_FIELD_RE = re.compile(r"status|state", re.IGNORECASE)

#: What the live log also holds of a booking or a work order, by a register's field name. A
#: model asked to count fills these in at random ("id", "date"); they ask nothing more of it.
_LOGGED_FIELD_RE = re.compile(
    r"^(name|label|reference|date|day|time)$|(^|[_a-z])id$|place|room|location|start|begin"
    r"|raised|created"
    r"|booked_?(at|on|for)|opened|status|effective|priority|trade",
    re.IGNORECASE,
)

_CONDITION_RE = re.compile(
    r"^\s*([A-Za-z][\w \-]*?)\s*(?:==?|:|\bis\b)\s*['\"]?(.+?)['\"]?\s*$", re.I
)


def _attrs_of(row: Dict[str, Any]) -> Dict[str, Any]:
    """What the log says of one event besides its place, times and status."""
    attrs = row.get("attrs") or {}
    if isinstance(attrs, str):
        try:
            attrs = json.loads(attrs)
        except ValueError:
            attrs = {}
    attrs = attrs if isinstance(attrs, dict) else {}
    return {k: v for k, v in attrs.items() if k not in ("ghost", "seed")}


#: Where a logged thing is, which the log gives as a key and the model as a name.
_OF_ITS_PLACE = {
    "room": "_room", "rooms": "_room", "place": "_room", "location": "_room", "space": "_room",
    "floor": "_floor", "floors": "_floor", "level": "_floor",
}  # fmt: skip


#: The days of a period that are listed one by one; a longer one is told by its averages.
_DAYS_LISTED = 14
#: Fewer than this many arrivals say little about the usual hour.
_ENOUGH_TO_TIME = 20
#: What is read of a log when no period is given.
_DAYS_OF_A_LOG = 28


def _per_day(counted: Sequence[Tuple[str, int]], now: str, since: str = "") -> Dict[str, Any]:
    """How many came on each day of a period, and on the average day, from (local time, how many).

    "How many people enter the building each day?" was answered with 641 for the second of two
    days: the log gave one total for both, and another for the first. Today is not over, so it is
    told apart and left out of the averages. A log that begins inside the period (from ``since``)
    is told with its first day: "between 30 November and today" was said of eleven days.
    """
    days: Dict[str, int] = {}
    for at, how_many in counted:
        days[at[:10]] = days.get(at[:10], 0) + how_many
    if len(days) < 2:
        return {}
    today, out = now[:10], {}
    over = {d: n for d, n in sorted(days.items()) if d < today}
    if today in days:
        out["today_so_far"] = days[today]
    week = {d: date.fromisoformat(d).weekday() for d in over}
    for name, kept in (
        ("average_on_a_weekday", [n for d, n in over.items() if week[d] < 5]),
        ("average_at_the_weekend", [n for d, n in over.items() if week[d] >= 5]),
    ):
        if kept:
            out[name] = round(sum(kept) / len(kept))
            out[f"{name}_is_of_days"] = len(kept)
    shown = dict(list(over.items())[-_DAYS_LISTED:])
    out["on_each_day"] = {f"{date.fromisoformat(d):%a %d %b %Y}": n for d, n in shown.items()}
    if len(over) > len(shown):
        out["on_each_day_is_of"] = f"the last {len(shown)} of {len(over)} days"
    if over:
        most = max(over, key=lambda d: over[d])
        out["most_on_one_day"] = {
            "day": f"{date.fromisoformat(most):%a %d %b %Y}",
            "how_many": over[most],
        }
    first = min(days)
    if since and first > since[:10]:
        out["the_log_begins"] = (
            f"{date.fromisoformat(first):%a %d %b %Y}: nothing is logged for the days of this "
            "period before it, so give the figures from that day"
        )
    return out


def _without_a_limit(one: Dict[str, Any]) -> Dict[str, Any]:
    """A need of a reading as an order and no limit: the lowest first where it had to be below."""
    best = one.get("best") or ("highest" if one.get("above") is not None else "lowest")
    return {**{k: v for k, v in one.items() if k not in ("above", "below")}, "best": best}


def _times_of_day(counted: Sequence[Tuple[str, int]]) -> Dict[str, Any]:
    """At what time of the day they came, from (local time, how many): the average, the middle
    and the hours with the most.

    "What is the average time people arrive?" was told that the log gives totals and no time of
    day, by a log with a time in every line of it (30 December 2026).
    """
    by_hour: Counter = Counter()
    at_minute = []
    of_a_day: Dict[str, Dict[str, List[Tuple[int, int]]]] = {}
    for at, how_many in counted:
        hour, minute = int(at[11:13]), int(at[14:16])
        by_hour[hour] += how_many
        at_minute.append((60 * hour + minute, how_many))
        name = datetime.fromisoformat(at[:10]).strftime("%A")
        of_a_day.setdefault(name, {}).setdefault(at[:10], []).append(at_minute[-1])
    total = sum(by_hour.values())
    if total < _ENOUGH_TO_TIME or len({at[:10] for at, _ in counted}) < 2:
        return {}

    def _said(h: int) -> Dict[str, Any]:
        return {
            "hour": f"{h:02d}:00 to {h + 1:02d}:00",
            "percent_of_all": round(100 * by_hour[h] / total),
        }

    average = round(sum(m * n for m, n in at_minute) / total)
    of_the_morning = [h for h, _ in by_hour.most_common() if h < 12]
    found: Dict[str, Any] = {
        "half_had_come_by": _half_by(at_minute),
        "average_time": f"{average // 60:02d}:{average % 60:02d}",
        "average_time_is": "of everyone counted in a day, with those who come back after a break; "
        "it is not the time at which most come",
        "busiest_hours": [_said(h) for h, _ in by_hour.most_common(3)],
    }
    if of_the_morning:
        # "When do most people get here in the morning?" was told the average, 11:07.
        found = {"busiest_hour_of_the_morning": _said(of_the_morning[0]), **found}
    by_name = {
        name: {
            "half_had_come_by": _half_by([x for day in days.values() for x in day]),
            "people_a_day": round(sum(n for day in days.values() for _, n in day) / len(days)),
            "days": len(days),
        }
        for name, days in of_a_day.items()
        if sum(n for day in days.values() for _, n in day) >= _ENOUGH_TO_TIME
    }
    if len(by_name) > 1:
        found["by_day_of_the_week"] = {d: by_name[d] for d in opening.DAYS if d in by_name}
    return {"time_of_day": found}


def _half_by(at_minute: Sequence[Tuple[int, int]]) -> str:
    """The time by which half of them had come, from (minute of the day, how many)."""
    total, passed, middle = sum(n for _, n in at_minute), 0, 0
    for minute, how_many in sorted(at_minute):
        passed, middle = passed + how_many, minute
        if 2 * passed >= total:
            break
    return f"{middle // 60:02d}:{middle % 60:02d}"


def _how_long(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """How long the finished ones took, from the start and the end each of them has.

    "How long do plumbing jobs usually take?" was answered "not recorded", from a log that
    holds the start, the end and the trade of every one of them.
    """
    took = []
    for r in rows:
        if not _FINISHED_RE.match(str(r.get("status") or "")):
            continue
        ends = [r.get("start_dt"), r.get("end_dt")]
        if not all(ends):
            continue
        begun, over = (
            datetime.fromisoformat(x.replace(" ", "T")) if isinstance(x, str) else x for x in ends
        )
        if over > begun and not re.match(r"cancel", str(r.get("status")), re.I):
            took.append((over - begun).total_seconds() / 3600.0)
    if len(took) < 3:
        return {}
    took.sort()
    out = {
        "finished": len(took),
        "median_hours": round(statistics.median(took), 1),
        "shortest_hours": round(took[0], 1),
        "longest_hours": round(took[-1], 1),
    }
    if out["median_hours"] >= 48:
        out["median_days"] = round(statistics.median(took) / 24.0, 1)
        out["longest_days"] = round(took[-1] / 24.0, 1)
    return {"how_long_the_finished_ones_took": out}


def _unreadable(conditions: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What is wrong with a condition no lookup can apply; None when every one can be read."""
    try:
        for value in conditions.values():
            reg.tests_of(value)
    except ValueError as exc:
        return {"status": BAD_ARGUMENTS, "error": str(exc)}
    return None


def _in_part(value: str, asked: str) -> bool:
    """Whether a logged value has what was asked for among its parts: "Wi-Fi" in "wifi_Floor0"."""
    parts = re.findall(r"[a-z]+|\d+(?:\.\d+)*", value.lower())
    wanted = re.sub(r"[^a-z0-9.]+", "", asked.lower()).strip(".")
    return bool(wanted) and any(
        "".join(parts[i:j]) == wanted
        for i in range(len(parts))
        for j in range(i + 1, len(parts) + 1)
    )


def _kept_as(
    rows: List[Dict[str, Any]], field_name: str, value: Any, asked: str
) -> List[Dict[str, Any]]:
    """The logged rows that meet one condition: a value, a comparison, or a word for finished."""
    tests = reg.tests_of(value)
    if tests:
        return [
            r
            for r in rows
            if all(reg.passes(_logged_value(r, field_name), how, x) for how, x in tests)
        ]
    kept = [r for r in rows if _logged_as(r, field_name, asked)]
    if not kept and field_name not in ("status", "_floor", "_room"):
        # The outages of asset "wifi" were none, with wifi_Floor0 and wifi_Rooftop open.
        kept = [r for r in rows if _in_part(_logged_value(r, field_name), asked)]
    if kept or field_name != "status" or not _FINISHED_RE.match(asked):
        return kept
    # "How many did we close?" of a log that says "done": none was closed, it was answered.
    called_off = asked.startswith("cancel")
    return [
        r
        for r in rows
        if _FINISHED_RE.match(str(r.get("status") or ""))
        and str(r.get("status")).lower().startswith("cancel") == called_off
    ]


#: Logged things that are closed at some time after they began.
_ENDS = frozenset({"workorder", "asset_outage"})
#: A period in the words. "Now" and "today" are none: what is open now began at any time.
_SINCE_WHEN_RE = re.compile(
    r"\b(?:yesterday|last|past|since|during|between|from|this\s+(?:week|month|year|quarter|term)|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|20\d\d)\b",
    re.IGNORECASE,
)


def _means_finished(asked: str) -> bool:
    """Whether a status asked for is that of finished things. Called off is not finished."""
    return bool(_FINISHED_RE.match(asked)) and not asked.startswith("cancel")


def _finished_in(
    rows: Sequence[Dict[str, Any]], window: Tuple[datetime, datetime]
) -> List[Dict[str, Any]]:
    """The rows whose work ended in a period, whenever it began. Called off is not finished."""
    out = []
    for r in rows:
        state, over = str(r.get("status") or ""), r.get("end_dt")
        if isinstance(over, str):
            over = datetime.fromisoformat(over.replace(" ", "T"))
        if over and window[0] <= over <= window[1] and _FINISHED_RE.match(state):
            if not state.lower().startswith("cancel"):
                out.append(r)
    return out


def _logged_as(row: Dict[str, Any], field_name: str, asked: str) -> bool:
    """Whether a logged thing has a value; a room may be asked for by its number alone."""
    held = _logged_value(row, field_name).lower()
    return held == asked or (field_name == "_room" and held.endswith(f" {asked}"))


def _logged_field(rows: Sequence[Dict[str, Any]], asked: Any) -> str:
    """The log's own name for a field, or "": a register's "recordStatus" is its "status"."""
    key = re.sub(r"[\s_]+", "", str(asked or "").lower())
    if key in _OF_ITS_PLACE and any(r.get(_OF_ITS_PLACE[key]) for r in rows):
        return _OF_ITS_PLACE[key]
    held = {k for r in rows for k in _attrs_of(r)} | {"status"}
    for name in sorted(held, key=lambda n: (-len(n), n)):
        if key.endswith(re.sub(r"[\s_]+", "", name.lower())):
            return name
    return ""


def _logged_value(row: Dict[str, Any], field: str) -> str:
    if field.startswith("_"):
        return str(row.get(field) or "")
    value = row.get("status") if field == "status" else _attrs_of(row).get(field)
    return " ".join(str("" if value is None else value).lower().split())


#: The fields of a register of routes that hold its two ends.
_AN_END_RE = re.compile(r"(?:from|to)_?(?:floor|level)", re.IGNORECASE)


#: What a model writes for a value it does not know.
_NO_VALUE_RE = re.compile(r"^\s*(?:\?+|\*|any|all|<[^>]*>|\.\.\.)?\s*$", re.I)


def _conditions(where: Any) -> Optional[Dict[str, Any]]:
    """A register filter as field -> value, or None when it cannot be read as one.

    A filter that was not an object used to be dropped without a word, and every row of the
    register then came back as matching it (BUG-1787).
    """
    if where in (None, "", [], {}):
        return {}
    if isinstance(where, dict):
        if set(where) == {"field", "value"}:  # one condition, spelled out
            return {str(where["field"]): where["value"]}
        return where
    parts = where if isinstance(where, list) else re.split(r"\s+and\s+|;", str(where))
    out: Dict[str, Any] = {}
    for part in parts:
        if isinstance(part, dict):
            read = _conditions(part)
        else:
            m = _CONDITION_RE.match(str(part))
            read = {m.group(1): m.group(2)} if m else None
        if not read:
            return None
        out.update(read)
    return out


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def compact(result: Dict[str, Any], budget: int = RESULT_BUDGET) -> str:
    """JSON for the model, within the budget.

    A long list is shortened by WHOLE rows, and the result says how many are shown and names the
    rest. Until 25 December 2026 the text was cut wherever the budget ended, while the result
    still said "rows_shown: 40": every register of about 24 rows or more was cut inside a row,
    and a list read from it was short with nothing to say so (BUG-1798).
    """
    text = _json(result)
    if len(text) <= budget:
        return text
    lists = [
        k
        for k, v in result.items()
        if isinstance(v, list) and len(v) > 1 and all(isinstance(r, dict) for r in v)
    ]
    if lists:
        shorter = _whole_rows(result, max(lists, key=lambda k: len(_json(result[k]))), budget)
        if shorter:
            return shorter
    return text[:budget] + f" ... [TRUNCATED: {len(text) - budget} more characters not shown]"


def _whole_rows(result: Dict[str, Any], key: str, budget: int) -> str:
    """The result with as many whole rows of one list as fit, or "" when not even one does."""
    rows = result[key]
    held = max(len(rows), int(result.get("matched") or result.get("rows_in_all") or 0))
    same = {f: v for f, v in rows[0].items() if all(f in r and r[f] == v for r in rows[1:])}
    slim = [{f: v for f, v in r.items() if f not in same} for r in rows]
    names = [str(r.get("name") or r.get("room") or r.get("id") or "")[:60] for r in rows]
    rest = {k: v for k, v in result.items() if k not in (key, "rows_shown")}

    def shown(count: int, with_names: bool) -> str:
        out = dict(rest)
        if same:
            out["same_in_every_row"] = same
        out["rows_shown"] = count
        if count < held:
            out["rows_not_shown"] = held - count
            if with_names:
                out["names_of_rows_not_shown"] = [n for n in names[count:] if n]
        out[key] = slim[:count]
        return _json(out)

    for with_names in (True, False):
        low, high = 0, len(rows)
        while low < high:
            middle = (low + high + 1) // 2
            if len(shown(middle, with_names)) <= budget:
                low = middle
            else:
                high = middle - 1
        if low:
            return shown(low, with_names)
    return ""


def _limit_or_best(given: Any, best: str) -> Tuple[Optional[float], str]:
    """A limit as a number ("60 dB" too), or, for a word, which end is best.

    ``below: "best"`` for a quiet room was refused, and the model then made up 30 dB and told the
    person that they had asked for it (BUG-1876).
    """
    number = re.match(r"\s*-?\d+(?:\.\d+)?", str(given if given is not None else ""))
    if number:
        return float(number.group(0)), ""
    return None, best if re.search(r"[a-z]", str(given or ""), re.IGNORECASE) else ""


def _figure(value: float) -> float:
    """A figure as a tool states it: two decimals, which is finer than any sensor here."""
    return round(float(value), 2)


_LEFT_OUT_ROOMS = "readings that are physically impossible were left out in "


def _range(point: cat.Point, unit: str) -> str:
    low, high = point.band or (0.0, 0.0)
    return f"{low:g} to {high:g}{(' ' + unit) if unit else ''}"


def _left_out(count: int, point: cat.Point, unit: str) -> str:
    return (
        f"{count} readings outside the physically possible range ({_range(point, unit)}) are in "
        "none of these figures; say so when it matters to the answer"
    )


def _faulty(match: cat.Match, name: str, point: cat.Point) -> str:
    return (
        f"the newest reading for {name} in {match.said} is outside the physically possible range "
        f"({_range(point, '')}), so it is not a measurement and there is no current value"
    )


@dataclass(frozen=True)
class _Words:
    """A quantity the modality map does not know, matched by its words in a class or label."""

    name: str
    wanted: Tuple[str, ...]
    #: It was asked for by the name of the point itself: what a unit is set to, its supply air.
    by_name: bool = True

    def matches(self, classes: Sequence[str], text: str) -> bool:
        """True when every word asked for is in the point's class names or its own name."""
        spaced = re.sub(r"[_\W]+", " ", f"{' '.join(classes)} {text}".lower())
        have = set(spaced.split())
        have |= {w for h in have for w in _MEANS.get(h, "").split()}
        if _may_be_an_air_temperature(classes, text):
            have |= {w for h in have for w in _AIR_TEMPERATURES.get(h, "").split()}

        have |= _of_the_mains(have)
        if have & (_NOT_READ - set(self.wanted)):
            return False  # "water temperature" is what it is, and not what it is set to
        if "temperature" in self.wanted and have & _COLOUR and not _COLOUR & set(self.wanted):
            return False  # how warm the light looks, in kelvin

        def held(word: str) -> bool:
            # "Electricity" is an Electric_Power_Sensor's word with an ending on it.
            return word in have or any(len(h) >= 5 and word.startswith(h) for h in have)

        return bool(self.wanted) and all(held(w) for w in self.wanted)


#: Whether a machine is on, in the words it is asked with. No point is named with them: they are
#: called "Supply Fan Status", "SF-S" or "Run Command Feedback" (BUG-2309).
#: "The lowest and highest of each day", "daily minimum", "the peak every day".
_ENDS_OF_EACH_RE = re.compile(
    r"^(?=.*\b(?:lowest|highest|minim\w+|maxim\w+|min|max|peaks?|range|coldest|warmest)\b)"
    r"(?=.*\b(?:each|every|per|daily|by|hourly)\b)",
    re.IGNORECASE | re.DOTALL,
)
#: "The biggest tenant space", "our smallest office".
_OF_A_SIZE_RE = re.compile(
    r"\b(?:big+est|largest|smallest|tiniest|(?:most|least)\s+(?:floor\s+)?(?:space|area))\b",
    re.IGNORECASE,
)
#: "Which day was the coldest?": the figures compared are of days, whatever was read before.
_WHICH_DAY_RE = re.compile(
    r"\b(?:which|what)\s+(?:day|date|weekday)\b(?!\s+is\s+(?:it|today))", re.IGNORECASE
)
#: "For each day last week", "day by day": one figure for every one of them.
_OF_EACH_DAY_RE = re.compile(
    r"\b(?:(?:each|every|per)\s+(?:single\s+)?day|day[\s-]by[\s-]day|by\s+(?:the\s+)?day|daily)\b",
    re.IGNORECASE,
)
_ON_OR_OFF_RE = re.compile(
    r"\b(?:on\s*(?:or|/|and)\s*off|on[\s-]off|run(?:ning)?\s*(?:time|hours?|status|state)?|"
    r"operating\s+(?:status|state|hours?)|hours\s+run)\b",
    re.IGNORECASE,
)
_ASKS_THE_LOWEST_RE = re.compile(
    r"\b(?:lowest|minimum|min|coldest|coolest|quietest|least|driest|darkest|smallest|bottom)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _State:
    """Whether something is on: the status points, and not those of a fault, a filter or a door."""

    name: str
    by_name: bool = True

    def matches(self, classes: Sequence[str], text: str) -> bool:
        """True for a class or a name that says status, and says it of running."""
        said = re.sub(r"[_\W]+", " ", f"{' '.join(classes)} {text}".lower())
        if re.search(r"\b(?:fault|alarm|trip|filter|door|window|occupancy|motion|leak)\b", said):
            return False
        return bool(re.search(r"\b(?:status|state|on off|run|running|enabled?)\b", said))


#: One thing under the names a control system's points are given. The air a unit sends out is its
#: supply air to some and its discharge air to others, Brick has a class for each, and a point list
#: writes CHW, SAT and STPT. These are the trade's words and no building's (BUG-2173).
_MEANS = {
    "supply": "discharge", "discharge": "supply", "outside": "outdoor", "outdoor": "outside",
    "exhaust": "extract", "extract": "exhaust", "entering": "inlet", "leaving": "outlet",
    "chw": "chilled water", "hw": "hot water", "hhw": "hot water heating", "dhw": "hot water",
    "lthw": "hot water heating", "cdw": "condenser water", "temp": "temperature",
    "rh": "relative humidity",
    "hum": "humidity", "stpt": "setpoint", "setpt": "setpoint", "sp": "setpoint",
    "pwr": "power", "kwh": "energy electricity", "kw": "power electricity", "dmpr": "damper",
    "vlv": "valve", "occ": "occupancy", "sply": "supply", "rtn": "return", "ret": "return",
}  # fmt: skip

#: Three letters that are the whole name of an air temperature, and in other names mean something
#: else: a building that writes "_sat_" in every point's name had all of them for supply air.
_AIR_TEMPERATURES = {
    "sat": "supply discharge air temperature", "dat": "discharge supply air temperature",
    "rat": "return air temperature", "mat": "mixed air temperature",
    "oat": "outside outdoor air temperature", "zat": "zone air temperature",
}  # fmt: skip
#: What only an electricity supply has. "The mains frequency" and "the electric current" were not
#: found beside a Frequency_Sensor and a Current_Sensor, whose names leave out what is understood.
_ELECTRICAL = frozenset({"voltage", "current", "frequency"})
_OF_THE_MAINS = frozenset("mains grid supply electric electrical electricity line".split())
#: A drive's frequency is its motor's speed, and "alternating current" is no reading of either.
_TURNS = frozenset("fan pump motor drive vfd speed compressor".split())


def _of_the_mains(have: set) -> frozenset:
    """The words that go without saying for a voltage, a current or a frequency."""
    return _OF_THE_MAINS if have & _ELECTRICAL and not have & _TURNS else frozenset()


#: Words of a class that make it no reading of the quantity it names.
_NOT_READ = frozenset({"setpoint", "alarm", "factor"})  # a power factor is no power
_COLOUR = frozenset({"color", "colour", "cct"})
#: Classes that do not say what is measured, so that the point's name has to.
_SAYS_NO_QUANTITY = frozenset("point points sensor setpoint status command alarm class".split())


def _class_words(name: str) -> set:
    """The quantity a sensor class is named for: {"power", "factor"} of Power_Factor_Sensor."""
    if not name.endswith("Sensor"):
        return set()
    return set(name.lower().split("_")) - {"sensor", "level"}


def _of_a_class_of_its_own(point: cat.Point, spec: Any) -> str:
    """What a sensor measures by a class narrower than the quantity it was found for, or ""."""
    wide = set(getattr(spec, "classes", ()) or ()) | cat.MANY_KINDS
    said = [_class_words(c) for c in point.classes if c not in wide]
    said = sorted((w for w in said if w), key=lambda w: (len(w), sorted(w)))
    if not said:
        return ""
    name = next(c for c in point.classes if _class_words(c) == said[0])
    return " ".join(w for w in name.lower().split("_") if w not in ("sensor", "level"))


def _may_be_an_air_temperature(classes: Sequence[str], text: str) -> bool:
    """Whether SAT, RAT and the like may be read as one in a point's name."""
    if re.search(r"(?<![a-z])temp", str(text).lower()):
        return False  # the name spells its quantity out, so those letters are something else
    of = {w for c in classes for w in str(c).lower().split("_")}
    return ("temperature" in of and not of & _COLOUR) or of <= _SAYS_NO_QUANTITY


#: What a thing is SET to, which is never what it measures.
_A_SETTING_RE = re.compile(
    r"\bset\s?-?\s?points?\b|\bset\s+(?:to|at)\b|\bsettings?\b|\btarget\b", re.IGNORECASE
)

#: A meter of what is supplied and paid for. "A light meter" and "a noise meter" are sensors.
_SUPPLIES = r"(gas|water|heat|electric\w*|energy|power|fuel|oil|steam)"
_A_SUPPLY_METER_RE = re.compile(
    rf"\b{_SUPPLIES}\s+(?:(?:sub-?\s?)?meters?|consum\w+|usage|use[ds]?|bills?|suppl(?:y|ies))\b"
)
#: "Chilled water supply temperature" is of the water and is no meter of it.
_OF_THE_SUPPLY_RE = re.compile(
    r"\b(?:temperatures?|pressures?|flows?|levels?|quality|set\s?points?)\b"
)
#: Water as such, with no word of the loop it goes round in.
_WATER_ITSELF_RE = re.compile(
    r"^(?:mains\s+|total\s+)?water(?:\s+(?:us(?:e|ed|age)|consumption|consumed|volume|supply|meters?|"
    r"flow(?:\s+rate)?))?$"
)


def _without_a_loop(chosen: List[Any], kind: str, quantity: str) -> List[Any]:
    """The points for "water" of a place, without those of water that comes back; a unit's stay."""
    said = " ".join(quantity.lower().replace("_", " ").split())
    if kind == "equipment" or not _WATER_ITSELF_RE.match(said):
        return chosen
    return [c for c in chosen if not cat.goes_round(c.point)]


#: The same in a question's own words. The lookup is often asked for "gas" alone.
_IN_THE_AIR = (
    r"(?!\s+(?:sensor|detector|level|leak|concentration|reading|(?:is|are)\s+(?:there|in)\b))"
)
_ASKS_OF_A_SUPPLY_RE = re.compile(
    rf"{_A_SUPPLY_METER_RE.pattern}|\bhow\s+much\s+{_SUPPLIES}\b{_IN_THE_AIR}"
    rf"|\b(?:us(?:e|es|ed|ing)|consum\w+|burn\w*)\s+(?:\w+\s+){{0,2}}{_SUPPLIES}\b{_IN_THE_AIR}",
    re.IGNORECASE,
)


@dataclass
class _Read:
    """What a place's own series said, before it is written as a result."""

    status: str
    place: str
    quantity: str
    unit: str = ""
    value: Optional[float] = None
    detail: Optional[Dict[str, Any]] = None
    #: What a meter counted over the period, for a quantity that adds up.
    used: Optional[metered.Used] = None
    #: Whether ``value`` is that amount and not an average of readings.
    is_total: bool = False
    #: The sensor the figures are of, when they are of one.
    point: Optional[cat.Point] = None

    def result(self) -> Dict[str, Any]:
        """The tool result."""
        head = {"status": self.status, "place": self.place, "quantity": self.quantity}
        if self.unit:
            head["unit"] = self.unit
        return {**head, **(self.detail or {})}


def _in_the_unit_of(others: Sequence[_Read], read: _Read) -> _Read:
    """A read in the unit of those it is set beside, when there is a conversion for it."""
    unit = next((r.unit for r in others if r.unit), "")
    to = _to_unit(read.unit, unit)
    if read.value is None or to is None or to is _AS_IT_IS:
        return read
    # What is written in the read's own unit is left out: only the figure is put in the other.
    own = ("total_per_day", "floors", "recommended_range", "so_far")
    detail = {k: v for k, v in (read.detail or {}).items() if k not in own}
    used = replace(read.used, amount=to(read.used.amount), unit=unit) if read.used else None
    return replace(read, unit=unit, value=to(float(read.value)), detail=detail, used=used)


#: Rooms past a limit that are given with their figures. Given 20 of 60, a model wrote a table
#: of 40 with figures for rooms it was never given, and had no time left to write it again.
_ROOMS_LISTED = 10


def _the_rest(rooms: Sequence[cat.Place]) -> Dict[str, Any]:
    """How many rooms a cut list stands for: by floor, and how many it does not name."""
    per: Dict[int, int] = {}
    for room in rooms:
        if room.floor is not None:
            per[room.floor] = per.get(room.floor, 0) + 1
    out: Dict[str, Any] = {}
    if len(per) > 1:
        out["how_many_per_floor"] = {f"floor {n}": per[n] for n in sorted(per)}
    more = len(rooms) - _ROOMS_LISTED
    if more > 0:
        out["rooms_not_listed"] = (
            f"{more} more. Name only the {_ROOMS_LISTED} listed and say how many more there are; "
            "asked for one floor, the lookup lists that floor's"
        )
    return out


def _AS_IT_IS(value: float) -> float:
    return value


class _Converted:
    """A reading put in another unit, and a limit in that unit put back in the reading's own."""

    def __init__(self, frm: str, to: str) -> None:
        self.frm, self.to = frm, to

    def __call__(self, value: float) -> float:
        return float(units.convert(value, self.frm, self.to).value)

    def back(self, value: float) -> float:
        """A figure of the other unit, in the reading's own."""
        return float(units.convert(value, self.to, self.frm).value)


def _to_unit(frm: str, to: str) -> Any:
    """What puts a reading in ``to``; None when it measures something else, a share or a count.

    A reading without a unit is taken as the others' (nothing says otherwise), and so is one of
    the same kind that no conversion is declared for, dB beside dB(A).
    """
    if not frm or not to or frm == to:
        return _AS_IT_IS
    if units.convert(1.0, frm, to).ok and units.convert(1.0, to, frm).ok:
        return _Converted(frm, to)
    ours, theirs = units.quantity_kind(frm), units.quantity_kind(to)
    return _AS_IT_IS if ours is not None and ours == theirs else None


@dataclass
class _ByRoom:
    """One figure for each room that has one, and what is to be said of the others."""

    #: (room, its figure, its readings above the limit)
    rows: List[Tuple[cat.Place, float, int]] = field(default_factory=list)
    #: Rooms with a sensor and no reading.
    missing: List[str] = field(default_factory=list)
    unit: str = ""
    stores: List[str] = field(default_factory=list)
    #: Rooms with physically impossible readings, which are left out.
    faulty: List[str] = field(default_factory=list)
    #: For a period: each room's lowest and highest reading, and how many readings it has.
    ends: Dict[str, Tuple[float, float, int]] = field(default_factory=dict)
    #: The single highest and lowest reading of a period: (value, room, the sensor).
    peak: Optional[Tuple[float, cat.Place, cat.Point]] = None
    trough: Optional[Tuple[float, cat.Place, cat.Point]] = None
    #: Rooms whose sensor reads in a unit that cannot be set beside the others'.
    other_unit: List[str] = field(default_factory=list)
    #: For the newest readings: when each of them was taken.
    taken: List[datetime] = field(default_factory=list)

    def in_another_unit(self) -> str:
        """Which rooms are left out for their unit, in words."""
        return f"measured in a unit that is not {self.unit}: " + ", ".join(self.other_unit[:15])


#: Sensors are asked for, and not a place by its name.
_A_SENSOR_RE = re.compile(r"\b(?:sensors?|meters?|detectors?|monitors?|probes?)\b", re.IGNORECASE)


#: "What was in alarm on 9 July?", and not "what is due on 5 January?".
_TOLD_AS_PAST_RE = re.compile(
    r"\b(?:was|were|did|had|been|happened|went|broke|yesterday|\w{3,}ed)\b", re.IGNORECASE
)
#: A state somebody has to write into a register: the day passes whether they do or not.
_MARKED_OVER_RE = re.compile(
    r"(?:expired|ended|lapsed|terminated|finished|over|out[\s_-]of[\s_-]date)$", re.IGNORECASE
)
_ENDED_SHOWN = 25
_MARKED_LATE_RE = re.compile(r"\bover[\s_-]?due\b", re.IGNORECASE)
#: Either side of a moment that is asked about; sensors report every few minutes.
_AROUND = timedelta(minutes=15)
#: "Has it been worse than this before?", "is this the hottest it has been?"
_WORSE_THAN_NOW_RE = re.compile(
    r"\b(?:ever|before|record)\b|\b(?:worse|better|higher|lower|hotter|warmer|colder|cooler|drier|"
    r"louder|busier|noisier|stuffier)\s+(?:than\s+(?:this|that|now|it\s+is)|in\s+the\s+(?:past|last))\b"
    r"|\bthe\s+\w+est\s+(?:it|this)\b",
    re.IGNORECASE,
)

#: All the sensors, and no kind of them.
_ONLY_SENSORS_RE = re.compile(
    r"^\W*(?:(?:all|every|any|the|total|number|of|how|many|building(?:['’]s)?)\W+)*sensors?\W*"
    r"(?:(?:in|of|on|does|do|the|this|building|there|are|we|it|have|has)\W*)*$",
    re.IGNORECASE,
)


#: "Both a CO2 and an occupancy sensor", and not a list of kinds to be counted together.
_BOTH_RE = re.compile(r"\b(?:and|both|with|plus)\b|&|\+", re.IGNORECASE)


def _on_each_floor(some: Sequence[cat.Place], rooms: Sequence[cat.Place]) -> Dict[str, str]:
    """Which rooms of each floor are meant, in the fewest names: all, all but these, or these.

    The list was cut at eighty names, and the eighty were given as all there are (234).
    """
    names = [p.said for p in rooms]
    start = os.path.commonprefix(names) if len(names) > 1 else ""
    start = start[: start.rfind(" ") + 1]

    def listed(these: Sequence[cat.Place]) -> str:
        return ", ".join(sorted(p.said[len(start) :] for p in these))

    meant = {p.iri for p in some}
    out: Dict[str, str] = {}
    for floor in sorted({p.floor for p in rooms}, key=lambda n: (n is None, n or 0)):
        here = [p for p in rooms if p.floor == floor]
        have = [p for p in here if p.iri in meant]
        rest = [p for p in here if p.iri not in meant]
        name = "no floor recorded" if floor is None else f"floor {floor}"
        said = f"{len(have)} of {len(here)} rooms"
        if have and not rest:
            said = f"all {len(here)} rooms"
        elif have and len(rest) <= len(have):
            said += f": all but {listed(rest)}"
        elif have:
            said += f": {listed(have)}"
        out[name] = said
    return out


def _has_ended(dated: Sequence[str], date_from: str) -> bool:
    """Whether a register stopped being kept well before a period, by how often it was written.

    "No door incidents were recorded this week" was told from registers whose newest rows were
    three months old. One that is written twice a year is not ended after three months.
    """
    try:
        first, last = (datetime.fromisoformat(d[:10]) for d in (dated[0], dated[-1]))
        gap = (datetime.fromisoformat(str(date_from)[:10]) - last).days
    except (ValueError, IndexError):
        return False
    return gap > max(14, 3 * (last - first).days / max(len(dated) - 1, 1))


def _per_floor(places: Sequence[Optional[cat.Place]]) -> Dict[str, int]:
    """How many of these are on each floor; those whose place gives no floor are said apart."""
    per = Counter(None if p is None else p.floor for p in places)
    known = {f"floor {n}": per[n] for n in sorted(k for k in per if k is not None)}
    return {**known, **({"no floor recorded": per[None]} if per[None] else {})}


#: The readings of one place, which a question about the whole building does not name.
_READS_ONE_PLACE = frozenset({"read_now", "read_period", "read_over_time", "compare_with_usual"})
_POINTS_AT_A_PLACE_RE = re.compile(
    r"\bhere\b|(?<!\bis )(?<!\bare )\bthere\b(?!\s+(?:is|are|was|were|be|been|any|an?|has|have)\b)|\bmy\b|"
    r"\b(?:this|that|these|those)\s+(?:\w+\s+)?(?:rooms?|floors?|areas?|spaces?|places?|offices?|"
    r"labs?|zones?|corridors?|halls?|theatres?)\b",
    re.IGNORECASE,
)
_WHICH_PLACE_IS_MEANT = (
    "no place was given, and the question points at one without naming it. Give the room or the "
    "floor if it was said before; if it was not, ask the person which one"
)


#: Words for what a place is like. None of them is part of what it is called.
_WHAT_IT_IS_LIKE_RE = re.compile(
    r"\b(?:welcoming|functional|inviting|pleasant|nice|tidy|clean|dirty|comfortable|attractive|"
    r"suitable|practical|usable|spacious|cramped|co[sz]y|friendly|good|bad|safe)\b",
    re.IGNORECASE,
)


class Toolbox:
    """The tools, bound to one building. Inject fakes for tests; ``live()`` wires the product's."""

    def __init__(
        self,
        sparql: Optional[Callable[[str], Awaitable[Dict[str, Any]]]] = None,
        reader: Optional[Any] = None,
        concept_resolve: Optional[Callable[[str], Awaitable[List[Any]]]] = None,
        capability_resolve: Optional[Callable[[str], Awaitable[List[Any]]]] = None,
        capability_withheld: Optional[Callable[[str], Awaitable[Any]]] = None,
        document_search: Optional[Callable[[str], Awaitable[List[Dict[str, Any]]]]] = None,
        record_classes: Optional[Callable[[], Awaitable[List[Any]]]] = None,
        events: Optional[Any] = None,
        namespace: str = "",
        building_id: str = "",
        tz: str = "UTC",
        now: Optional[Callable[[], datetime]] = None,
        policy: Optional[Callable[..., Awaitable[Optional[str]]]] = None,
        question: str = "",
        source_closed: Optional[Callable[[Sequence[cat.Point]], Optional[str]]] = None,
    ) -> None:
        self._sparql, self._reader = sparql, reader
        self._concepts, self._capabilities = concept_resolve, capability_resolve
        #: (facts, those left out for being out of service) of a phrase, or None.
        self._withheld = capability_withheld
        self._pays_in: Optional[str] = None
        self._documents, self._record_classes = document_search, record_classes
        #: The adapter of the store that logs bookings, work orders and arrivals, or None.
        self._events = events
        self.namespace, self.building_id, self.tz = namespace, building_id, tz or "UTC"
        #: Now on the stores' clock (naive UTC), injectable so ``read_now`` is testable.
        self._now = now or (lambda: datetime.now(timezone.utc).replace(tzinfo=None))
        #: Asked before any store is read: ``(n_sensors, presence, age_minutes)`` -> why the
        #: reader may not have the readings, or None. None here means no policy is applied,
        #: which is for tests; ``live()`` always supplies the building's.
        self._policy = policy
        #: Asked first: the series -> why the reader's role may not use their data source
        #: (services/source_access), or None. ``live()`` always supplies it.
        self._source_closed = source_closed
        #: The question being answered, for the policy's reading of what is asked.
        self.question = str(question or "")
        self._found_by_meaning: Dict[str, Dict[str, Any]] = {}
        #: Whether the question is the first of its conversation, so all that was said is in it.
        self.alone = False
        #: What the person asked in the turns before this one, when it follows others.
        self.asked_before = ""
        #: The registers the turn before this one read, by the names it gave them.
        self.registers_before: List[str] = []
        #: The question of this turn said in full, when it leans on the turns before.
        self.in_full = ""
        #: How long each value stands for, once a lookup had to be read more coarsely than asked.
        self._given_coarser = ""
        #: "chart" or "file" when one is to be made of what is looked up (``drawn``).
        self.making = ""
        self._specs_of: Dict[str, List[Any]] = {}

    # ------------------------------------------------------------------ live wiring
    @classmethod
    async def live(
        cls,
        fresh_process: bool = False,
        role: Optional[str] = None,
        user_id: Optional[str] = None,
        question: str = "",
    ) -> "Toolbox":
        """The same services, settings and building as the running orchestrator.

        ``fresh_process``: a harness started on its own (not the orchestrator, whose startup has
        already done it) must initialise the store adapters before any store can be read.

        ``role`` and ``user_id`` are the reader's, from the RBAC session, exactly as the lanes
        pass them to the policy decision point; with no role the reader is ``readonly``.
        """
        from orchestrator.services.adapters.registry import adapter_registry

        async def _policy(
            n_sensors: int,
            presence: bool,
            age_minutes: float,
            asked: str = "",
            n_spaces: Optional[int] = None,
            gives_s: float = 0.0,
        ) -> Optional[str]:
            from orchestrator.services.privacy import enforcement as protect
            from orchestrator.services.privacy.sampling import requested_resolution_s

            rate = requested_resolution_s(asked)
            verdict = await protect.consult(
                "second_attempt",
                role,
                modality="occupancy" if presence else "",
                n_sensors=n_sensors,
                n_spaces=n_spaces,
                data_age_minutes=age_minutes,
                requested_resolution_s=rate if rate is not None else (gives_s or None),
                user_id=user_id,
            )
            if verdict is None or protect.enforcement_mode() != "on" or verdict.decision == "allow":
                return None  # off, shadow (logged by consult) or no policy loaded: as the lanes
            return access_said.why(verdict, n_sensors, n_spaces, presence)

        def _source_closed(points: Sequence[cat.Point]) -> Optional[str]:
            from orchestrator.services.source_access import source_not_open_to
            from shared.config import settings

            spec = source_not_open_to(role, points, settings.BUILDING_ID)
            if spec is None:
                return None
            return (
                f"your role ({role or 'readonly'}) does not have access to the {spec.label} data "
                "source. An administrator can grant it"
            )

        if fresh_process:
            await adapter_registry.initialize()
        from orchestrator.services.capability_graph_resolver import (
            get_capability_graph_resolver,
        )
        from orchestrator.services.concept_resolver import concept_resolver
        from orchestrator.services.deliberation.live import sparql_exec
        from orchestrator.services.event_query_service import EVENTS_STORE_KEY
        from orchestrator.services.record_registry import record_classes
        from shared.config import settings

        embedding: Optional[Callable[[List[str]], Awaitable[List[List[float]]]]] = None
        is_a_word: Optional[Callable[[str], Optional[bool]]] = None
        doc_fn: Optional[Callable[[str], Awaitable[List[Dict[str, Any]]]]] = None
        try:
            from orchestrator.agents import capability_agent
            from orchestrator.services.document_indexer import search_documents

            # THE RUNNING ORCHESTRATOR'S OWN CLIENTS, when it has them. Startup hands the
            # document lane one vector-store client and one embedding service; a loop that
            # built its own on every turn would load the embedding model again each time. Only
            # a process started on its own builds a pair.
            qdrant = getattr(capability_agent, "_doc_qdrant_client", None)
            embed = getattr(capability_agent, "_doc_embedding_service", None)
            if (qdrant is None or embed is None) and fresh_process:
                from qdrant_client import AsyncQdrantClient

                from orchestrator.services.embedding_service import EmbeddingService

                qdrant = AsyncQdrantClient(url=settings.QDRANT_URL)
                embed = EmbeddingService(
                    redis_manager=None, cache_ttl_seconds=settings.EMBEDDING_CACHE_TTL_SECONDS
                )
            embedding = getattr(embed, "embed_batch", None)
            is_a_word = getattr(embed, "is_a_word", None)
            if qdrant is not None and embed is not None:

                async def _doc_search(q: str) -> List[Dict[str, Any]]:
                    return await search_documents(qdrant, embed, q, settings.BUILDING_ID, top_k=4)

                doc_fn = _doc_search
        except Exception as exc:  # the tool then reports itself unavailable
            logger.info(f"[agent.toolbox] document search unavailable: {exc}")

        # A building without a log was given its store of readings in its place, with a warning
        # for every question.
        events = adapter_registry.own(EVENTS_STORE_KEY)
        box = cls(
            sparql=sparql_exec,
            reader=StoreReader(adapter_registry.own),
            concept_resolve=concept_resolver.resolve,
            capability_resolve=get_capability_graph_resolver().resolve,
            capability_withheld=get_capability_graph_resolver().resolve_with_withheld,
            document_search=doc_fn,
            record_classes=record_classes,
            events=events if hasattr(events, "build_overlap_window") else None,
            namespace=str(settings.BUILDING_NAMESPACE or ""),
            building_id=str(settings.BUILDING_ID or ""),
            tz=str(getattr(settings, "BUILDING_TIMEZONE", "") or "UTC"),
            policy=_policy,
            source_closed=_source_closed,
            question=question,
        )
        box.embed_many = embedding
        box.is_a_word = is_a_word
        return box

    async def call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Run one tool. A failure comes back as data with its status, never raised."""
        if name not in TOOL_NAMES:
            return {
                "status": BAD_ARGUMENTS,
                "error": f"unknown tool '{name}'",
                "tools": list(TOOL_NAMES),
            }
        if not isinstance(arguments, dict):
            return {"status": BAD_ARGUMENTS, "error": f"{name} takes named arguments"}
        # A model fills arguments it has nothing for with "", "?" or null. They were not given.
        given = {k: v for k, v in arguments.items() if v not in (None, "", "?", [], {})}
        takes = _takes(name)
        given, left = args.under_its_name(given, takes)
        given = await self._with_the_top_floor_numbered(given)
        numbered = name in _SEARCHES_FLOORS and self._floor_asked(given.get("floor")) is not None
        if numbered and await self._nobody_named_a_floor():
            # "Which room was warmest on 16 December at 14:00?" was looked up on floor 1 alone, and
            # the warmest room of the building, on floor 2, was never read.
            logger.info(f"[agent.toolbox] {name}: '{given.pop('floor')}' was not asked for")
            arguments.pop("floor", None)  # what is told of the lookup is what was read
        if left or set(given) - set(arguments):
            logger.info(f"[agent.toolbox] {name}: {arguments} read as {given}, not used {left}")
        if name in _READS_ONE_PLACE and "place" not in given:
            if _POINTS_AT_A_PLACE_RE.search(self.question or ""):
                return {"status": BAD_ARGUMENTS, "error": _WHICH_PLACE_IS_MEANT}
            given["place"] = "the building"  # "is the power use high?" is about all of it
        if (
            name == "rank_places"
            and "quantity" not in given
            and not _RANKED_RE.match(str(given.get("of") or "rooms"))
        ):
            given["quantity"] = given.pop("of")  # "the lowest of temperature"
        if name == "rank_places" and given.get("above") and "statistic" in given:
            del given["statistic"]  # "hours above 1,000" is what is ranked then
        no_period = name == "query_events" and not (given.get("start") or given.get("end"))
        if no_period:
            # The call was refused, the model answered without another, and the lane behind it said
            # that everybody arrives at 0.00 (30 December 2026).
            now = self._now()
            given["start"] = self._to_local(now - timedelta(days=_DAYS_OF_A_LOG))[:10]
            given["end"] = self._to_local(now)[:16]
        wrong = _one_of(name, given) or _of_the_outside(name, given) or self._not_yet(name, given)
        if wrong:
            return wrong
        given = upstairs.widened(self, name, given)
        try:
            one = None
            if name in _READS_ONE_QUANTITY or name == "what_is_usual":
                one = await one_use.read(self, name, given)
            several = one or await upstairs.read(self, name, given)
            several = several or await self._several(name, given)
            result = several or await getattr(self, name)(**given)
            result = await one_use.beside_a_machine(self, name, given, result) or result
            if name in _READS_ONE_QUANTITY and result.get("status") == OK:
                result.update(await self._more_than_is_measured(str(given.get("quantity") or "")))
                result.update(what_if.beside(self.in_full or self.question, result))
                asked = f"{self.question or ''} {self.in_full or ''}"
                result.update(arrivals_air_alerts.beside_presence(asked, given, result))
            if result.get("status") == OK:
                result.update(await should_be.beside(self, name, given, result))
            if no_period and result.get("status") in (OK, NO_ROWS):
                result["period_taken"] = (
                    f"none was given, so the last {_DAYS_OF_A_LOG} days are read: say so"
                )
            if name in _MAY_MISS_A_RECORD:
                await self._add_records_the_question_names(result)
            result.update(args.not_used(left, takes))
            if self._given_coarser and result.get("status") in (OK, NO_ROWS):
                result["given_as"] = (
                    f"one value for {self._given_coarser} or longer: this reader's access gives "
                    "nothing finer. Say so with the figure"
                )
            await self._say_which_is_the_ground_floor(result)
            result.update(judgement.on_or_off(result))
            if result.get("status") == BAD_ARGUMENTS:
                logger.info(f"[agent.toolbox] {name} could not be read: {result.get('error')}")
        except TypeError as exc:
            return {"status": BAD_ARGUMENTS, "error": f"bad arguments for {name}: {exc}"}
        except Exception as exc:  # a failed lookup is reported, not fatal
            logger.warning(f"[agent.toolbox] {name} failed: {type(exc).__name__}: {exc}")
            return {
                "status": FAILED,
                "error": f"{name} failed: {type(exc).__name__}: {str(exc)[:200]}",
            }
        if result.get("status") not in STATUSES:  # a tool that forgot is a defect, said loudly
            result["status"] = FAILED
            result["error"] = f"{name} returned no status"
        return result

    async def _nobody_named_a_floor(self) -> bool:
        """Whether a floor in a lookup is the model's own: the question is all that was said, and
        nothing in it is a floor, or a place that is on one."""
        if not self.alone or not self.question or _MAY_MEAN_A_FLOOR_RE.search(self.question):
            return False
        return not _names_a_place(await self._map(), self.question)

    async def _with_the_top_floor_numbered(self, given: Dict[str, Any]) -> Dict[str, Any]:
        """ "The top floor" as the number it has here: no floor is recorded under that name."""
        said = {k: v for k, v in given.items() if isinstance(v, str) and _TOP_FLOOR_RE.search(v)}
        if not said:
            return given
        numbers = [p.floor for p in (await self._map()).floors() if p.floor is not None]
        if not numbers:
            return given
        named = f"floor {max(numbers)}"
        return {**given, **{k: _TOP_FLOOR_RE.sub(named, v) for k, v in said.items()}}

    async def _say_which_is_the_ground_floor(self, result: Dict[str, Any]) -> None:
        """Beside a record that says "ground floor", the floor that is here.

        "Is there a cafe on floor 1?" was answered "yes, on the ground floor (floor 1)" in a
        building that counts its floors from 0: the record said the one, and nothing the other.
        """
        if not _GROUND_FLOOR_RE.search(json.dumps(result, default=str)):
            return
        numbered = {p.floor: p for p in (await self._map()).floors() if p.floor is not None}
        ground = numbered.get(0) or (numbered.get(1) if min(numbered, default=0) == 1 else None)
        if ground is not None:
            result["the_ground_floor_here_is"] = f"floor {ground.floor}"

    def _not_yet(self, name: str, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """A refusal of a reading in a period that has not begun; None for any other call.

        "Which floor uses the most electricity at night?" was looked up for the night to come,
        and the empty result was told as "the building does not record that".
        """
        if name not in _READS_ONE_QUANTITY:
            return None
        sides = given.get("sides") if isinstance(given.get("sides"), list) else []
        for start in [given.get("start"), *(s.get("start") for s in sides if isinstance(s, dict))]:
            try:
                ahead = bool(start) and self._to_utc(start) > self._now()
            except (TypeError, ValueError):
                continue  # said by the tool itself
            if ahead:
                day = datetime.fromisoformat(self._to_local(self._to_utc(start)))
                # "Will level 3 or level 4 be warmer tomorrow?": the usual was looked up for the
                # first one alone, and the other was told as having no usual.
                places = [str(s.get("place") or "") for s in sides if isinstance(s, dict)]
                places = list(dict.fromkeys(p for p in places if p))
                each = f". Call it once for each of: {'; '.join(places)}" * (len(places) > 1)
                return {
                    "status": BAD_ARGUMENTS,
                    "error": f"{start} is still to come (it is {self._to_local(self._now())[:16]}), "
                    "so nothing has been read then. For last night or last week give those dates; "
                    "for what it usually is at night or on a weekday use what_is_usual. "
                    # Asked on a Sunday, "tomorrow" was answered with the usual weekend.
                    f"{day:%Y-%m-%d} is a {day:%A}: its usual is of days='{day:%A}'{each}",
                }
        return None

    async def _currency(self) -> str:
        """The currency the building's own tariffs are in, or that none is recorded.

        "The biggest cost is the electricity supply, $38,150.40", of a building that pays in
        pounds: a register holds amounts and names no currency (BUG-2218).
        """
        from orchestrator.services import utility_cost as uc

        if self._pays_in is None:
            try:
                rows = ((await self._sparql(uc.TARIFF_QUERY)) or {}).get("results", {})
                codes = {
                    str((b.get("currency") or {}).get("value") or "") for b in rows["bindings"]
                }
            except Exception as exc:  # an extra: the records have been read
                logger.debug(f"[agent.toolbox] currency: {type(exc).__name__}: {exc}")
                codes = set()
            codes.discard("")
            self._pays_in = codes.pop() if len(codes) == 1 else ""
        return self._pays_in or "no currency is recorded: give the figures without a sign"

    async def _more_than_is_measured(self, quantity: str) -> Dict[str, Any]:
        """What was read, when more was asked for than the sensors measure; else {}.

        "Waste recycled" was read from the sensors of how full the bins are, and "36 % of the
        waste is recycled" was the answer.
        """
        if not quantity or " and " in quantity:
            return {}
        specs = await self._specs(quantity)
        if not specs or any(isinstance(s, _Words) for s in specs):
            return {}
        if not await self._left_out(quantity, specs):
            return {}
        name = str(specs[0].name)
        name = _MAP_NAMES.get(name) or name.replace("_", " ")
        return {
            "read_was": name,
            "not_measured": f"the sensors read {name} and not '{quantity}': never give this figure as '{quantity}'. For that look in the "
            "registers (search_everything, query_records), or say that it is not measured",
            **await self._measured_under_a_word_of(quantity, specs),
        }

    async def _measured_under_a_word_of(self, quantity: str, read: Sequence[Any]) -> Dict[str, str]:
        """What else sensors here measure whose name has a word of this quantity.

        Reactive power is not metered in a building that meters its power factor, which says how
        much of the power is reactive. Four calls went to a door's motor, and none to that.
        """
        book, asked = await self._map(), by_meaning.stems(quantity)
        others = [
            s.name.replace("_", " ")
            for s in book.quantities
            if s not in read
            and by_meaning.stems(s.name.replace("_", " ")) & asked
            and book.sensors([s])
        ]
        if not others:
            return {}
        return {"measured_and_near_it": f"{', '.join(others[:3])}: read it when it tells of this"}

    # ------------------------------------------------------------------ shared parts
    async def _map(self) -> cat.Catalogue:
        book = await cat.current(self._sparql, self.namespace)
        if not book.quantities:
            book.quantities = self._known_specs()
        return book

    async def _book(self) -> Tuple[reg.Registers, List[Any]]:
        classes = await self._record_classes() if self._record_classes else []
        return await reg.current(self._sparql, classes, self.namespace), classes

    async def places_in(self, question: str) -> str:
        """The places a question names by a bare number or code, in words for the model, or "".

        "Is 3.08 comfortable for me?" was answered as a temperature of 3.08 degrees: the room
        was never looked for. Only a name the building has, with nothing before it that says it
        is a room and no unit after it.
        """
        said = []
        for found in _BARE_NAME_RE.finditer(str(question or "")):
            name = found.group("name")
            if not re.search(r"[.\-]\d|[A-Za-z]", name):
                continue  # a plain number is a count, a year or an hour
            book = await self._map()
            match = book.resolve(name)
            main = match.main
            if match.status == cat.FOUND and main and main.kind in ("room", "zone"):
                said.append(f'"{name}" in this question is the place {main.said}.')
            elif match.status == cat.NONE:
                tagged = await self._by_tag(name, book)
                if tagged is not None and tagged.main is not None:
                    said.append(
                        f"{tagged.note} ({tagged.main.local} in the building model). Records use "
                        f"either name: look up both '{name}' and '{tagged.main.said}'."
                    )
        return " ".join(dict.fromkeys(said))

    async def places_said_before(self, question: str, history: Sequence[Dict[str, Any]]) -> str:
        """The rooms named in the turns before, newest first, for a question that points at one.

        "Should I work there or in 3.08?" was asked two turns after Room 2.20, and "there" was
        read as the building (BUG-1853).
        """
        if not (history and _POINTS_BACK_RE.search(str(question or ""))):
            return ""
        book = await self._map()

        def rooms(text: str) -> List[str]:
            found = []
            for name in _ANY_NAME_RE.findall(text):
                main = book.resolve(name).main
                if main and main.kind in ("room", "zone"):
                    found.append(main.said)
            return list(dict.fromkeys(found))

        here = set(rooms(str(question or "")))
        said: List[str] = []
        for turn in reversed(list(history)[-8:]):
            named = [n for n in rooms(str(turn.get("content") or "")) if n not in here]
            if len(named) <= 2:  # a list of rooms is an answer, and "there" is not all of it
                said += [n for n in named if n not in said]
        if not said:
            return ""
        return (
            f"Rooms named earlier in this conversation, newest first: {', '.join(said[:3])}. "
            "'There' and 'it' mean the first of them unless the words say otherwise."
        )

    async def rooms_beside(self, question: str, said: Sequence[str]) -> str:
        """The rooms next to the one spoken of, when the question asks about those, or "".

        ``said`` is where the room may have been named, the likeliest first.
        """
        if not next_to.ASKED_RE.search(str(question or "")):
            return ""
        book = await self._map()
        for text in (question, *said):
            for name in _ANY_NAME_RE.findall(str(text or "")):
                main = book.resolve(name).main
                if not (main and main.kind in ("room", "zone")):
                    continue
                beside = await next_to.names(self._sparql, book, main, self.namespace)
                if not beside:
                    return (
                        f"Nothing in this building's data says which rooms are beside {main.said}."
                    )
                return (
                    f"Beside {main.said}, by the building's floor plan: {', '.join(beside)}. "
                    "'Next door' means these; look each of them up."
                )
        return ""

    async def _add_records_the_question_names(self, result: Dict[str, Any]) -> None:
        """Put the record the question names in full beside a lookup that did not return it.

        "When is the office and corridor cleaning next due?" was looked up in the cleaning
        tasks, and a date in a task's note was given for the service of that name, which is in
        another register and holds its own next due date (BUG-1822).
        """
        if not self.question:
            return
        try:
            book, _classes = await self._book()
            named = [r.shown() for r in book.named_in_full(self.question)]
        except Exception as exc:  # an extra: the lookup asked for has already answered
            logger.debug(f"[agent.toolbox] records named: {type(exc).__name__}: {exc}")
            return
        have = {(r.get("id"), r.get("register")) for r in result.get("rows") or []}
        extra = [r for r in named if (r["id"], r["register"]) not in have]
        if extra:
            result["records_the_question_names"] = extra
            if result.get("status") in (NOTHING_MATCHED, NOT_FOUND):
                result["status"] = OK  # something was found: the record itself

    async def _several(self, tool: str, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The answer for a quantity that is a family of others, or None for any other.

        "And the air quality?" was answered "9.0 index (PM1 Level Sensor)": the class holds
        CO2, particulates and gases, each with its own unit, and the first by name was read as
        all of them (BUG-1916). Each is read here as itself. A comparison or a ranking needs one.
        """
        quantity = str(given.get("quantity") or "")
        if tool not in _READS_ONE_QUANTITY or not quantity:
            return None
        members = await self._members(quantity)
        if not members:
            return None
        if tool not in ("read_now", "read_period"):
            return self._one_of_them(quantity, members)
        read = await asyncio.gather(
            *(getattr(self, tool)(**{**given, "quantity": m}) for m in members)
        )
        stop = next(
            (r for r in read if r.get("status") not in (OK, NO_ROWS, NOTHING_MATCHED)), None
        )
        found = [r for r in read if r.get("status") == OK]
        if not found:
            return stop or next((r for r in read if r.get("status") == NO_ROWS), read[0])
        shown = [
            {k: v for k, v in r.items() if k not in _SAID_ONCE and not k.startswith("_")}
            for r in found
        ]
        shown.sort(key=lambda r: "recommended_range" not in r)
        levels = await self._levels_of_its_own(quantity)
        in_short = judgement.all_in_all(shown)
        return {
            "status": OK,
            "place": found[0].get("place"),
            "quantity": quantity,
            **({"in_short": in_short, "begin_with": "the verdict in in_short"} if in_short else {}),
            "made_of": shown,
            "note": f"{quantity} is not one reading: judge each of these by its own range. Name "
            "first any that is outside its range; those without a range are not judged",
            **({"also_measured_as_one_level": levels} if levels else {}),
            "_series": sorted({s for r in found for s in r.get("_series") or []}),
        }

    async def _levels_of_its_own(self, quantity: str) -> List[str]:
        """The sensors that give a family of readings as one level, which has no unit to judge by.

        "What does the air quality index show?" was told that there is none, from a building where
        68 sensors give one, in words or in points of a scale that nobody wrote down.
        """
        book, specs = await self._map(), await self._specs(quantity)
        if len(specs) != 1:
            return []
        named: Dict[str, Set[str]] = {}
        many: Counter = Counter()
        for p, at in book.sensors(specs):
            if book.quantities_of(p) == {specs[0].name} and not _of_a_class_of_its_own(p, specs[0]):
                name = re.sub(
                    r"[\s_-]*(?:[A-Za-z]*\d[\w.]*)?$", "", p.label or p.iri.split("#")[-1]
                )
                many[name] += 1
                if at is not None and at.floor is not None:
                    named.setdefault(name, set()).add(str(at.floor))
        return [
            f"{n} sensors called '{name}'"
            + (f" on floor {', '.join(sorted(named[name]))}" if named.get(name) else "")
            + ": each gives one level, and what its scale means is not recorded"
            for name, n in many.most_common(3)
        ]

    async def _members(self, quantity: str) -> List[str]:
        """The quantities a word stands for in this building, when it stands for several."""
        book = await self._map()
        key = " ".join(quantity.lower().split())
        if key not in book.families:
            book.families[key] = self._family_of(book, await self._specs(quantity))
        return book.families[key]

    @staticmethod
    def _one_of_them(quantity: str, members: Sequence[str]) -> Dict[str, Any]:
        fresh = " (co2 says how fresh a room's air is)" if "co2" in members else ""
        return {
            "status": BAD_ARGUMENTS,
            "error": f"'{quantity}' is not one reading here: it is {', '.join(members)}. Call "
            f"again with one of them{fresh}, or use read_now for all of them in one place",
        }

    def _family_of(self, book: cat.Catalogue, specs: Sequence[Any]) -> List[str]:
        """The quantities one quantity is made of in this building, or none."""
        if len(specs) != 1 or not getattr(specs[0], "catalogued", False):
            return []
        rest: Dict[frozenset, str] = {}
        others: Dict[str, None] = {}  # of a class of their own that the quantity map does not list
        for p, _ in book.sensors(specs):
            held = frozenset(book.quantities_of(p) - {specs[0].name})
            own = "" if held else _of_a_class_of_its_own(p, specs[0])
            if own:
                # One ozone sensor on the roof answered for the air of every room.
                others[own] = None
            else:
                rest[held] = self._unit(p, specs)
        # A sensor of this and nothing else answers for it, unless it is a number without a unit.
        if rest.get(frozenset(), "index") != "index":
            return []
        single = {next(iter(names)) for names in rest if len(names) == 1}
        if len(single) + len(others) < 2:
            return []
        return [s.name.replace("_", " ") for s in book.quantities if s.name in single] + [*others]

    async def _specs(self, quantity: str) -> List[Any]:
        """What a quantity word means as point classes: the pipeline binder's own reading."""
        from orchestrator.services.sensor_binder import detect_quantities

        key = " ".join(str(quantity or "").lower().replace("_", " ").split())
        key = everyday_names.of_a_quantity(key)
        if key in self._specs_of:
            return self._specs_of[key]
        found = await self._a_setting(key) or detect_quantities(key, None, self.building_id or None)
        supplies = {
            g.lower()
            for said in _ASKS_OF_A_SUPPLY_RE.finditer(self.question or "")
            for g in said.groups()
            if g
        }
        a_meter = _A_SUPPLY_METER_RE.search(key) and not _OF_THE_SUPPLY_RE.search(key)
        if found and (key in supplies or a_meter):
            # "The gas meter" was answered with the sensors of gas in the air, in ppm.
            points = [p for p, _ in (await self._map()).sensors(found)]
            if points and not any(metered.kind_of(self._unit(p, found)) for p in points):
                meter = f"{key.split()[0]} meter"
                found = [_Words(meter, tuple(meter.split()))]
        if not found and self._concepts:
            concepts = [
                m.to_dict() if hasattr(m, "to_dict") else m for m in await self._concepts(key)
            ]
            found = detect_quantities(key, concepts, self.building_id or None)
        if not found and _ON_OR_OFF_RE.search(key):
            found = [_State(key)]
        if not found:
            found = [_Words(key, tuple(w for w in re.findall(r"[a-z0-9.]+", key) if len(w) > 1))]
        closest = _closest(key, found)
        if len(closest) < len(found) and (await self._map()).sensors(closest):
            found = closest
        found = await self._by_its_own_name(key, found) or found
        found = await self._narrower(found) or found
        found = await self._used_up(key, found) or found
        self._specs_of[key] = found
        return found

    async def _used_up(self, key: str, found: Sequence[Any]) -> List[Any]:
        """A meter of water, for "water", where the only flow measured is in a closed loop.

        "How much water is used today?" was the flow round the chiller, 6,012 litres a day of
        water that is never used up, in a building that does not meter its water.
        """
        if not _WATER_ITSELF_RE.match(key):
            return []
        points = [p for p, _ in (await self._map()).sensors(found, meters=True)]
        if not points or not all(cat.goes_round(p) for p in points):
            return []
        return [_Words("water meter", ("water", "meter"))]

    async def _narrower(self, found: Sequence[Any]) -> List[Any]:
        """CO2, or the one other reading that every air-quality sensor here is, for "the air".

        "Is the air ok?" was "no limit is recorded, so we cannot say", of a building whose
        air-quality sensors are all CO2 sensors (BUG-2411).
        """
        if [str(getattr(s, "name", "")) for s in found] != ["air_quality"]:
            return []  # every supply-air sensor is a temperature sensor too, which is no reason
        book = await self._map()
        others = [book.quantities_of(p) - {"air_quality"} for p, _ in book.sensors(found)]
        if not others or len(set(others)) != 1 or len(others[0]) != 1:
            return []
        (name,) = others[0]
        return [q for q in book.quantities if q.name == name and judgement.has_a_range(name)]

    async def _left_out(self, key: str, found: Sequence[Any]) -> set:
        """The words of a quantity that what was found for it neither means nor is named with.

        "Bin fill level" says "bin" beyond a waste fill, and every one of those points is a bin's.
        """
        more = _said_beyond(key, found)
        if not more:
            return set()
        rest = _Words(key, tuple(more))
        points = (await self._map()).points.values()
        met = [p for p in points if any(s.matches(p.classes, p.text) for s in found)]
        return set() if met and all(rest.matches(p.classes, p.text) for p in met) else more

    async def _by_its_own_name(self, key: str, found: Sequence[Any]) -> List[Any]:
        """The points that carry every word asked for, when the quantity found leaves some out.

        "Chilled water supply temperature" is a temperature to the quantity map, and was answered
        with the air of the rooms by a building that stores that very point (BUG-2173).
        """
        words = tuple(w for w in re.findall(r"[a-z0-9.]{2,}", key) if w not in _FILLER)
        points = (await self._map()).points.values()
        if len(words) > 1 and not any(isinstance(s, _Words) for s in found):
            # "Power factor" is power to the quantity map, and Brick has a class of that name.
            named = [p for p in points if any(_class_words(c) == set(words) for c in p.classes)]
            if named and not any(s.matches(p.classes, p.text) for p in named for s in found):
                return [_Words(key, words)]
        if not await self._left_out(key, found):
            return []
        spec = _Words(key, words)
        return [spec] if any(spec.matches(p.classes, p.text) for p in points) else []

    async def _a_setting(self, key: str) -> List[Any]:
        """What a thing is set to, when the building stores that: [] sends it on as before.

        "What is the temperature set to in here?" was read as the temperature, in a building that
        keeps the setpoint of every room beside it (BUG-2174).
        """
        if not _A_SETTING_RE.search(key):
            return []
        of = [w for w in re.findall(r"[a-z0-9.]{3,}", _A_SETTING_RE.sub(" ", key))]
        spec = _Words(key, ("setpoint", *(w for w in of if w not in ("the", "for", "point"))))
        points = (await self._map()).points.values()
        return [spec] if any(spec.matches(p.classes, p.text) for p in points) else []

    def _known_specs(self) -> List[Any]:
        """Every quantity of the building's modality map, for listing what a place measures."""
        from orchestrator.services.deliberation.coverage_audit import load_modalities
        from orchestrator.services.sensor_binder import QuantitySpec

        return [
            QuantitySpec(
                m.name,
                m.name,
                tuple(m.brick_classes),
                tuple(m.label_contains),
                tuple(m.label_excludes),
            )
            for m in load_modalities(self.building_id or None)
        ]

    @staticmethod
    def _unit(point: cat.Point, specs: Sequence[Any]) -> str:
        from orchestrator.services.aggregate_support import unit_in_round_brackets

        said = Toolbox._stated_or_usual_unit(point, specs)
        if point.unit or "(" not in point.label:
            return said
        return unit_in_round_brackets(point.label, said) or said

    @staticmethod
    def _stated_or_usual_unit(point: cat.Point, specs: Sequence[Any]) -> str:
        from orchestrator.services.aggregate_support import resolve_unit
        from orchestrator.services.modality_units import qudt_unit_display

        said = resolve_unit(point.unit, point.label)[0]
        said = _UNIT_SPELLING.get(said.lower(), said)
        said = qudt_unit_display(said)  # "KiloW-HR" and "L-PER-MIN" are QUDT's names for them
        if said:
            return said
        for s in specs:
            if s.name in _UNIT_OF and s.matches(point.classes, point.text):
                return _UNIT_OF[s.name]
        from orchestrator.services.modality_units import _ontology_unit, unit_for_sensor

        # The class that was asked for before the others: an NO2 sensor is an Air_Quality_Sensor
        # too, and that one's "index" stood for its ppb.
        asked = [c for s in specs for c in getattr(s, "classes", ()) if c in point.classes]
        # And the more particular one before the general: a Water_Flow_Sensor is a Flow_Sensor
        # too, and was read in the L/s of an air duct.
        by_words = sorted(point.classes, key=lambda c: -len(c.split("_")))
        declared = [unit_for_sensor(c, point.label) for c in (*asked, *by_words)]
        if any(c.endswith("Flow_Sensor") for c in point.classes):
            # A flow is so much in a time, and never the litres a meter has counted.
            declared = [u for u in declared if metered.kind_of(u) not in metered.AMOUNTS]
            declared = [_ontology_unit(c) for c in by_words] + declared
        return next((u for u in declared if u), "")

    def _to_utc(self, local: str, end_of_day: bool = False) -> datetime:
        text = str(local).strip().replace(" ", "T")
        dt = datetime.fromisoformat(text)
        if end_of_day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            dt += timedelta(days=1)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(self.tz))
        return dt.astimezone(timezone.utc).replace(tzinfo=None)

    def _to_local(self, utc: Any) -> str:
        if utc is None:
            return ""
        if not isinstance(utc, datetime):
            try:
                utc = datetime.fromisoformat(str(utc).replace(" ", "T"))
            except ValueError:
                return str(utc)
        return (
            utc.replace(tzinfo=timezone.utc)
            .astimezone(ZoneInfo(self.tz))
            .strftime("%Y-%m-%d %H:%M:%S")
        )

    def _window(self, start: Any, end: Any, moment: str = "around") -> Any:
        """(start, end) in UTC, the end exclusive of its last second; or a bad-arguments result.

        A MOMENT IS READ AS THE HALF HOUR AROUND IT. "What was it like an hour ago?" gives the
        same start and end, and refusing it cost another model call to learn that. A room asked
        for at two is asked for from two (``moment="from"``), an hour long, and what is booked
        at two is what is under way then (``"at"``). The result says which period was read, so
        the answer does too.
        """
        try:
            s_utc, e_utc = self._to_utc(start), self._to_utc(end, end_of_day=True)
        except (TypeError, ValueError):
            return {
                "status": BAD_ARGUMENTS,
                "error": "start and end must be YYYY-MM-DDTHH:MM in the building's local time",
            }
        if e_utc == s_utc:
            if moment == "from":
                e_utc = s_utc + timedelta(hours=1)
            elif moment == "at":
                e_utc = s_utc + timedelta(minutes=1)
            else:
                e_utc = min(s_utc + _AROUND, max(self._now(), s_utc + timedelta(minutes=1)))
                s_utc -= _AROUND
        if e_utc <= s_utc:
            return {"status": BAD_ARGUMENTS, "error": "end must be after start"}
        if e_utc.minute == 59:
            # "Until 23:59" means the whole day, and left out its last minute.
            e_utc = e_utc.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        return s_utc, e_utc - timedelta(seconds=1)

    def _hours_of(self, window: Tuple[datetime, datetime], share: float = 1.0) -> float:
        """The hours of a period that have passed, or a share of them.

        "How long was it above?" is asked after "which rooms went above?", and a share of the
        readings is that share of the time: a sensor reports at an even pace.
        """
        passed = min(window[1] + timedelta(seconds=1), self._now()) - window[0]
        return round(max(0.0, passed.total_seconds()) / 3600.0 * share, 1)

    async def _refused_by_policy(
        self, points: Sequence[cat.Point], age_minutes: float, gives_s: float = 0.0
    ) -> Optional[Dict[str, Any]]:
        """A ``not_permitted`` result when the reader may not be given these readings, else None.

        THE SAME DECISION POINT AS THE PIPELINE'S OWN READINGS LANE, asked before any store is
        read. Every lane that fetches readings consults it "so no lane can bypass policy by
        construction"; a loop that read stores unasked would be the bypass. Whether a series is
        presence-adjacent (occupancy, door and window contacts, access) is read from the SERIES'
        own class and label in the graph, and from the question's words as well.

        ``gives_s`` is how long one of the figures to be given stands for, in seconds: the
        length of the period for an average or a total, nothing for a single reading. A rule of
        "one value for every 15 minutes" was held against a month's electricity as if each
        reading were asked for, and refused an occupant everything (30 December 2026). A figure
        finer than the rule allows comes back with ``one_value_each_s``, the finest it does.

        Two differences from the lanes, both stricter: too few sensors or rooms behind a figure
        of people is refused, and so is everything when the policy cannot be consulted.
        """
        if self._source_closed is not None and points:
            try:
                closed = self._source_closed(points)
            except Exception as exc:
                logger.warning(f"[agent.toolbox] access not read: {type(exc).__name__}: {exc}")
                return {
                    "status": FAILED,
                    "error": "the access table could not be read, so nothing was read",
                }
            if closed:
                return {
                    "status": NOT_PERMITTED,
                    "note": f"this reader may not be given these readings: {closed}",
                }
        if self._policy is None or not points:
            return None
        # The policy's floors apply to readings of people and not to a temperature.
        presence = about_people(
            self.question, *(f"{' '.join(p.classes)} {p.label}" for p in points)
        )
        try:
            reason = await self._policy(
                n_sensors=len(points),
                presence=presence,
                age_minutes=age_minutes,
                asked=self.question,
                n_spaces=len({at for p in points for at in p.at}),
                gives_s=gives_s,
            )
        except Exception as exc:
            logger.warning(f"[agent.toolbox] policy not consulted: {type(exc).__name__}: {exc}")
            return {
                "status": FAILED,
                "error": "the access policy could not be consulted, so nothing was read",
            }
        if not reason:
            return None
        finest = float(getattr(reason, "one_value_each_s", 0) or 0)
        return {
            "status": NOT_PERMITTED,
            "note": f"a policy does not allow this reader these readings: {reason}",
            **({"one_value_each_s": finest} if finest else {}),
        }

    def _coarser(
        self, window: Optional[Tuple[datetime, datetime]], refused: Optional[Dict[str, Any]]
    ) -> Optional[Tuple[datetime, datetime]]:
        """The period as long as this reader's access asks for, around the one that was refused.

        None when it was refused for another reason, or is as long as that already. "Now" is then
        the last quarter of an hour, and "at two o'clock" the hour around it.
        """
        finest = (refused or {}).get("one_value_each_s")
        if not finest:
            return None
        span, second, now = timedelta(seconds=finest), timedelta(seconds=1), self._now()
        begins, ends = (now, now) if window is None else (window[0], window[1] + second)
        if ends - begins >= span:
            return None
        end = min(begins + (ends - begins) / 2 + span / 2, max(now, ends))
        self._given_coarser = access_said.span_said(finest)
        return end - span, end - second

    def _rooms_called(self, book: cat.Catalogue, place: str) -> List[cat.Place]:
        """The rooms that a kind of room stands for, "meeting rooms on floor 5"; [] for a place."""
        if not _ROOMS_OF_A_KIND_RE.search(place or ""):
            return []
        whole = book.resolve(place)
        if whole.status == cat.FOUND and not (whole.main and whole.main.kind == "floor"):
            return []
        number = cat.floor_number(place)
        kind = re.sub(
            r"\b(?:(?:on|of|in|at|the|all|every|our|building)|floor|level|storey|\d+|ground|top|"
            r"(?:fir|1)st|(?:seco|2)nd|(?:thi|3)rd|(?:four|fif|six|seven|eigh|nin|ten|\d+)th)\b",
            " ",
            place,
            flags=re.IGNORECASE,
        )
        if not by_meaning.stems(kind) - by_meaning.stems("rooms spaces areas"):
            return []
        return suitable.of_kind(book.rooms_on(number), " ".join(kind.split())) or []

    async def _by_tag(self, name: str, book: cat.Catalogue) -> Optional[cat.Match]:
        """The one place or unit that a record says is tagged with a name, or None."""
        if not self._record_classes:
            return None
        tagged = (await self._book())[0].tagged(name)
        met = [(book.resolve(label), label, tag) for label, tag in tagged.items()]
        found = {m.main.iri: (m, label, tag) for m, label, tag in met if m.status == cat.FOUND}
        if len(found) != 1:
            return None
        [(match, label, tag)] = found.values()
        said = f"'{name}' is the {tag} of {label}"
        return cat.Match(cat.FOUND, label, match.places, note=said)

    async def _place(self, place: str) -> Tuple[cat.Catalogue, cat.Match, Optional[Dict]]:
        """(the map, what the name means, a result to return when it means no one place)."""
        book = await self._map()
        match = book.resolve(place)
        a_floor = match.status == cat.FOUND and match.main and match.main.kind == "floor"
        if a_floor or match.status == cat.NONE:
            # A model that types its labs and names them by number gave "the labs on floor 2" as
            # the floor, offices and all, and "the labs" as nothing it knows (BUG-2363).
            typed = self._rooms_called(book, place)
            if len(typed) == 1:
                return book, cat.Match(cat.FOUND, place, typed), None
            if typed:
                return book, self._as_a_group(place, typed), None
        if match.status == cat.NONE:
            # "Nothing is named 'Water Meter'" was told of a building that has one.
            on = book.on_which(place)
            if len(on) == 1:
                match = cat.Match(cat.FOUND, place, on)
            elif on:
                match = cat.Match(cat.SEVERAL, place, candidates=on)
        if match.status == cat.NONE:
            match = await self._by_tag(place, book) or match
        if match.status == cat.NONE:
            match = book.unread(place)
        if match.status == cat.NONE:
            gone = {
                "status": NOT_FOUND,
                "place": place,
                "note": match.note or f"nothing in the building model is named '{place}'",
            }
            near = _numbered_near(place, [p.said for p in book.rooms_on(None)])
            if near:
                gone["rooms_with_the_nearest_numbers"] = near
                gone["note"] += _SAY_THE_NEAREST
            mentioned = by_meaning.that_mention(self, place) if by_meaning_on() else []
            if mentioned:
                gone["note"] += (
                    ". The building's own descriptions below use the word: if one is the place "
                    "meant, look again by the name it is held under"
                )
                gone["mentioned_in"] = mentioned
            return book, match, gone
        called = self._rooms_called(book, place) if match.status == cat.SEVERAL else []
        if len(called) > 1:
            # "The third floor labs" are fourteen rooms, and the person was asked which one.
            return book, self._as_a_group(place, called), None
        if match.status == cat.SEVERAL:
            return (
                book,
                match,
                {
                    "status": AMBIGUOUS,
                    "place": place,
                    "note": f"'{place}' fits {len(match.candidates)} different places; ask which one, "
                    "or call again with one of these names",
                    "candidates": [
                        {"name": p.said, "id": p.local, "kind": p.kind, "floor": p.floor}
                        for p in match.candidates[:12]
                    ],
                    **(
                        {"candidates_per_floor": _per_floor(match.candidates)}
                        if len(match.candidates) > 12
                        else {}
                    ),
                },
            )
        return book, match, None

    @staticmethod
    def _as_a_group(place: str, rooms: Sequence[cat.Place]) -> cat.Match:
        """Several rooms under the words that name them."""
        of = {r.floor for r in rooms}
        group = cat.Place(
            iri="",
            kind="rooms",
            label=f"{place.strip()}, {len(rooms)} rooms",
            floor=of.pop() if len(of) == 1 else None,
        )
        return cat.Match(cat.FOUND, place, [group], candidates=list(rooms))

    def _rooms_of(self, book: cat.Catalogue, match: cat.Match) -> List[cat.Place]:
        """The rooms a floor or the whole building stands for; [] for any other place."""
        main = match.main
        if main is not None and main.kind == "rooms":
            return list(match.candidates)
        if main is None or main.kind not in ("floor", "building"):
            return []
        return book.rooms_on(main.floor if main.kind == "floor" else None)

    async def _absent(self, book: cat.Catalogue, match: cat.Match, quantity: str) -> Dict[str, Any]:
        """The place is held and does not measure this; and where the answer may be instead."""
        result = {
            "status": NOTHING_MATCHED,
            "place": match.said,
            "quantity": quantity,
            "note": f"{match.said} is in the building model and has no sensor for {quantity}",
            "measured_there": book.measured_in(match, self._known_specs()),
        }
        if _WATER_ITSELF_RE.match(" ".join(quantity.lower().replace("_", " ").split())):
            result["note"] = (
                f"how much water {match.said} uses is not measured here: no water meter gives "
                "readings. A flow of chilled or heating water goes round and is not water used"
            )
        main = match.main
        a_machine = main is not None and main.kind == "equipment"
        if main is not None and main.iri and (a_machine or not result["measured_there"]):
            # A pump's points are none of the quantities a room has, and are what can be read.
            have = [p for p, _ in book.points_of(match)] + book.attached.get(main.iri, [])
            named = sorted({p.label or p.local.replace("_", " ") for p in have})
            if named:
                result["points_there"] = named[:15]
                result["note"] += (
                    f"; it has {len(named)} other points, and points_there names "
                    + ("them" if len(named) <= 15 else "the first 15")
                    + ": ask again with the words of one that is meant"
                )
        if main is not None and main.kind == "zone" and main.floor is not None:
            # The people on a floor were said not to be counted, for the zone of its plant.
            specs = await self._specs(quantity)
            have = [p for kind in ("room", "floor") for p in book.measuring(specs, kind)]
            if any(p.floor == main.floor for p in have):
                result[
                    "note"
                ] += f". On floor {main.floor} it is measured: ask for 'floor {main.floor}'"
        if main is not None and main.kind == "building":
            have = book.measuring(await self._specs(quantity), "equipment")
            if have:
                result["note"] += " as a whole. These have one: read those"
                result["measured_at"] = [p.said for p in have[:12]]
        held = await self._records_about(match)
        if held:
            result["note"] += ". The records below are about it"
            result["records_about_it"] = held
        return result

    async def _records_about(self, match: cat.Match) -> List[Dict[str, Any]]:
        """The newest record of each register about a piece of equipment.

        "Are any lifts out of service?" was answered "no sensor reports the status of the lift"
        while a register held its status, observed and dated (BUG-1849). A room is left out: its
        bookings and classes are looked up as such.
        """
        main = match.main
        if main is None or main.kind != "equipment" or not main.iri:
            return []
        try:
            records, _classes = await self._book()
        except Exception as exc:  # an extra: the lookup asked for has already answered
            logger.debug(f"[agent.toolbox] records about: {type(exc).__name__}: {exc}")
            return []
        return records.about([main.local, main.label])

    # ------------------------------------------------------------------ readings
    async def _measure(
        self,
        place: str,
        quantity: str,
        window: Optional[Tuple[datetime, datetime]],
        statistic: str = "average",
        above: Optional[float] = None,
        below: Optional[float] = None,
    ) -> _Read:
        """One place's figure for one quantity: over a window, or the newest when there is none."""
        own = await self._what_the_place_counts(place, quantity)
        if own:
            place, quantity = "the building", own
        book, match, stop = await self._place(place)
        if stop:
            return _Read(stop["status"], place, quantity, detail=stop)
        return await self._measure_at(book, match, quantity, window, statistic, above, below)

    async def _what_the_place_counts(self, place: str, quantity: str) -> str:
        """The building's own quantity for how full a named thing is: a car park's free bays.

        "Is the car park full?" was read as the people in the rooms whose names fit "parking":
        "one person, so it is not full" (BUG-1962). The count of free bays hangs on the building.
        """
        from orchestrator.services.sensor_binder import detect_quantities

        people = next(iter(detect_quantities("occupancy", None, self.building_id or None)), None)
        meant = detect_quantities(str(quantity).lower(), None, self.building_id or None)
        if people is None:
            return ""
        # Asked for by its own name, "parking free in the parking lot" is the same count.
        named = {s.name for s in meant} - {people.name}
        for spec in detect_quantities(str(place or "").lower(), None, self.building_id or None):
            if named and named != {spec.name}:
                continue
            if spec.name != people.name and set(spec.classes) & set(people.classes):
                there = (await self._map()).resolve(place)
                if there.status == cat.FOUND and there.main and there.main.kind == "equipment":
                    # The state of "EV Charging Station 1 - Parking Level" was the free bays of
                    # the car park, and "0 free" was told as six cars parked at six chargers.
                    return ""
                if (await self._map()).sensors([spec]):
                    return str(spec.label or spec.name).replace("_", " ")
        return ""

    async def _measure_at(
        self,
        book: cat.Catalogue,
        match: cat.Match,
        quantity: str,
        window: Optional[Tuple[datetime, datetime]],
        statistic: str = "average",
        above: Optional[float] = None,
        below: Optional[float] = None,
    ) -> _Read:
        """The same for a place already found.

        A floor or the building is read from its own sensor, else as its rooms, else (the
        building) as its floors: electricity is metered on each floor and nowhere else.
        """
        specs = await self._specs(quantity)
        name = quantity
        limits = (window, statistic, above, below)
        chosen = book.choose(match, specs)
        rooms = self._rooms_of(book, match)
        of_rooms = _ASKS_OF_ROOMS_RE.search(f"{self.question or ''}\n{self.in_full or ''}")
        if rooms and (of_rooms or not chosen):
            read = await self._measure_rooms(book, match, rooms, name, specs, *limits)
            if read.status == OK or (not chosen and read.status != NOTHING_MATCHED):
                return read
        kind = match.main.kind if match.main else ""
        chosen = chosen or book.choose_attached(match, specs)
        if not chosen and kind == "building":
            read = await self._measure_floors(book, match, name, specs, *limits)
            if read is not None:
                return read
        if not chosen and kind in ("equipment", "building", "floor"):
            # "Power" is an energy meter to the modality map; a lift has an Active_Power_Sensor.
            said = [_Words(name, tuple(re.findall(r"[a-z0-9.]{2,}", name.lower())))]
            chosen = book.choose(match, said) or book.choose_attached(match, said)
            chosen = _without_a_loop(chosen, kind, name)
            if not chosen and kind == "equipment" and _ENERGY_ASKED_RE.search(name):
                # What a lift uses in a week is its power over the week: it has no energy meter.
                said = [_Words("power", ("power",))]
                chosen = book.choose(match, said) or book.choose_attached(match, said)
            if not chosen and kind == "building":
                # Meters that give a power and no energy: the floors' are the building's.
                read = await self._measure_floors(book, match, name, said, *limits)
                if read is not None:
                    return read
        if not chosen and kind == "building":
            # The voltage of the building is that of its one meter: read there, and not named to
            # be asked for again.
            only = book.measuring(specs)
            if len(only) == 1 and only[0].kind == "equipment":
                there = cat.Match(
                    cat.FOUND, match.asked, only, note=f"measured at the {only[0].said} only"
                )
                return await self._measure_at(book, there, quantity, *limits)
        if not chosen:
            return _Read(
                NOTHING_MATCHED, match.said, name, detail=await self._absent(book, match, quantity)
            )
        points = [c.point for c in chosen][:8]
        if window and metered.kind_of(self._unit(points[0], specs)) in metered.RATES:
            # A meter of the amount itself is better than a rate multiplied by time.
            meters = [
                c.point
                for c in (*chosen, *book.choose_attached(match, specs))
                if metered.kind_of(self._unit(c.point, specs)) in metered.AMOUNTS
            ]
            points = list(dict.fromkeys([*meters, *points]))[:8]
        unit = self._unit(points[0], specs)
        age = gives = 0.0
        if window:
            age = max(0.0, (self._now() - window[0]).total_seconds() / 60.0)
            gives = (window[1] - window[0]).total_seconds() + 1
        refused = await self._refused_by_policy(points, age, gives)
        coarser = self._coarser(window, refused)
        if coarser:
            read = await self._measure_at(book, match, quantity, coarser, *limits[1:])
            if window is None and read.detail is not None and read.value is not None:
                read.detail["value"] = _figure(read.value)
            return read
        if refused:
            return _Read(refused["status"], match.said, name, unit, detail=refused)
        note = {"note": match.note} if match.note else {}

        async def _its_rooms() -> Optional[_Read]:
            """The rooms of a floor whose own sensor has nothing usable (BUG-1847)."""
            if not rooms:
                return None
            read = await self._measure_rooms(book, match, rooms, name, specs, *limits)
            if read.status != OK or read.detail is None:
                return None
            read.detail["note"] = (
                f"{match.said}'s own sensor for {name} has no usable reading then, so its rooms "
                "were read"
            )
            return read

        async def _its_floors(only_begun: bool = False) -> Optional[_Read]:
            """A building's amount from its floors' meters, when its own held nothing then."""
            if kind != "building" or not metered.kind_of(unit):
                return None
            read = await self._measure_floors(book, match, name, specs, *limits)
            if read is None or read.status != OK or read.detail is None:
                return None
            if only_begun:
                read.detail["read_first"] = (
                    "the building's own meter sent nothing in the week before, so its figure "
                    "cannot stand beside earlier ones. These are its floors' meters added up"
                )
                return read
            read.detail["read_first"] = (
                "the building's own meter holds no reading then. These are its floors' meters "
                "added up, and leave out what no floor's meter counts: say both with the figure"
            )
            if isinstance(read.value, (int, float)):
                read.detail["_goes_with"] = {
                    "figure": read.value,
                    "unless": r"(?:floor|sub)[\w\s'-]{0,12}meter|main meter|own meter",
                    "text": "This is the sum of the floors' meters: the building's own meter holds "
                    "no reading for that period, and what no floor's meter counts is not in it.",
                }
            return read

        if window is None:
            read = await self._newest_of(match, name, unit, points, note, specs)
            return read if read.status == OK else (await _its_rooms() or read)
        found, failed = await self._reader.stats(points, *window, above=above)
        using = next((p for p in points if p.uuid in found), None)
        if using is None:
            instead = await _its_rooms() or await _its_floors()
            return instead or await self._empty(
                match, name, unit, points, failed, "in this period", window
            )
        if kind == "building" and await self._has_only_begun(book, points, specs, window):
            read = await _its_floors(only_begun=True)
            if read is not None:
                return read
        stat, unit = found[using.uuid], self._unit(using, specs)
        value = {"highest": stat.high, "lowest": stat.low}.get(statistic, stat.mean)
        detail: Dict[str, Any] = {
            **note,
            "sensor": using.label or using.local,
            "from": self._to_local(window[0]),
            "to": self._to_local(window[1] + timedelta(seconds=1)),
            "readings": stat.n,
            "average": _figure(stat.mean),
            "highest": _figure(stat.high),
            "lowest": _figure(stat.low),
        }
        if stat.left_out:
            detail["readings_left_out"] = _left_out(stat.left_out, using, unit)
        ends = [("highest_at", stat.high)]
        if statistic == "lowest" or _ASKS_THE_LOWEST_RE.search(self.question or ""):
            # The lowest reading was dated with the time of the highest, the only one given.
            ends.append(("lowest_at", stat.low))
        for (key, _), at in zip(
            ends,
            await asyncio.gather(*(self._reader.reached_at(using, v, *window) for _, v in ends)),
        ):
            if at:
                detail[key] = self._to_local(at)
        if above is not None:
            detail["limit"] = {
                "above": above,
                "went_above": stat.high > above,
                "readings_above": stat.above,
                "share_of_readings_percent": round(100.0 * stat.above / stat.n, 1),
                "about_hours_above": self._hours_of(window, stat.above / stat.n),
                "hours_in_the_period": self._hours_of(window),
            }
        if below is not None:
            detail["limit_below"] = {"below": below, "went_below": stat.low < below}
        used = await self._used(using, stat, unit, window)
        others = []
        for p in points:
            if p is using or p.uuid not in found:
                continue
            its = await self._used(p, found[p.uuid], self._unit(p, specs), window)
            others.append(
                {
                    "sensor": p.label or p.local,
                    **self._other_unit(p, specs, unit),
                    **({"total": _figure(its.amount), "total_unit": its.unit} if its else {}),
                    "average": _figure(found[p.uuid].mean),
                    "highest": _figure(found[p.uuid].high),
                    "lowest": _figure(found[p.uuid].low),
                }
            )
        if others:
            detail["other_sensors_there"] = others
        is_total = False
        state = judgement.is_a_state(f"{name} {using.label or using.local}", unit)
        if state and 0 <= stat.low and stat.high <= 1:
            # "The fan ran 50 % of the time", to somebody who asked for the hours; and the 84
            # hours the model made of it were refused as a figure that no lookup gave.
            each = (stat.last - stat.first).total_seconds() / max(1, stat.n - 1)
            read_h = min(stat.n * each / 3600.0, self._hours_of(window))
            detail["hours_on"] = round(stat.mean * read_h, 1)
            detail["hours_with_readings"] = round(read_h, 1)
        if used:
            detail = {**await self._total(used, window, match), **detail}
            if metered.kind_of(unit) in metered.AMOUNTS:
                # The average of a meter's readings is what it counted in a quarter of an hour.
                each = {k: detail.pop(k) for k in ("average", "highest", "lowest")}
                detail["each_reading"] = each
                is_total = statistic == "average"
        figures = {"average": stat.mean, "highest": stat.high, "lowest": stat.low}
        self._add_range(detail, match, using, specs, unit, figures)
        detail["_series"] = [using.store]
        value = used.amount if used and is_total else value
        return _Read(OK, match.said, name, unit, value, detail, used, is_total, using)

    async def _used(
        self, point: cat.Point, stat: Any, unit: str, window: Tuple[datetime, datetime]
    ) -> Optional[metered.Used]:
        """What a meter counted over a window, or None for a quantity that does not add up."""
        kind = metered.kind_of(unit)
        if cat.goes_round(point):
            return None  # the same water comes by again: 424 litres of it were told as used
        counter: Optional[bool] = False
        if kind in metered.AMOUNTS:
            counter = await self._is_a_counter(point, window[1])
        if not kind or counter is None:
            return None
        edges = await self._beyond(point, stat, window) if counter else None
        return metered.used(stat, unit, self._passed_s(window), counter, edges)

    async def _beyond(
        self, point: cat.Point, stat: Any, window: Tuple[datetime, datetime]
    ) -> Optional[metered.Beyond]:
        """What a running total rose between a period's edges and its first and last reading."""
        end = window[0] + timedelta(seconds=self._passed_s(window))
        return await running_total.edges(self._reader, point, stat, *window, end)

    def _passed_s(self, window: Tuple[datetime, datetime]) -> float:
        """The seconds of a period that have passed: "this week" is not missing its Sunday."""
        until = window[1] + timedelta(seconds=1)
        if window[0] < self._now() < until:
            until = self._now()
        return (until - window[0]).total_seconds()

    async def _is_a_counter(self, point: cat.Point, until: datetime) -> Optional[bool]:
        """Whether a meter's series is a running total; None when its readings cannot say."""
        return await running_total.is_one(self._reader, point, until)

    async def _total(
        self, used: metered.Used, window: Tuple[datetime, datetime], match: cat.Match
    ) -> Dict[str, Any]:
        """An amount as a result shows it, with what it cost when the question asks that."""
        days = self._passed_s(window) / 86400.0
        out: Dict[str, Any] = {
            "total": _figure(used.amount),
            "total_unit": used.unit,
            "total_is": used.how,
        }
        if window[1] > self._now():
            out["so_far"] = "the period is not over; this is what was counted up to now"
        if used.covered < 0.95:
            out["total_covers"] = (
                f"{100 * used.covered:.0f}% of the period; the rest has no reading"
            )
            if days * used.covered >= 1.5:
                out["total_per_day_with_readings"] = _figure(used.amount / days / used.covered)
        elif days >= 1.5:
            out["total_per_day"] = _figure(used.amount / days)
        main = match.main
        whole = main is not None and main.kind == "building"
        asked = f"{self.question} {self.in_full}"
        out.update(await metered.priced(used, asked, window, self.tz, self._sparql, whole))
        if days * used.covered >= 1.5:
            a_day = used.amount / days / used.covered
            out.update(
                await metered.with_less_use(
                    a_day, used.unit, asked, self._now(), self.tz, self._sparql
                )
            )
            out.update(
                await metered.for_a_coming_period(
                    a_day, used.unit, asked, self._now(), self.tz, self._sparql, whole
                )
            )
        return out

    def _meters_of_the_floors(self, book: cat.Catalogue, specs: Sequence[Any]) -> List[Any]:
        """One sensor of each floor that has one for a quantity."""
        found = []
        for f in book.floors():
            at = cat.Match(cat.FOUND, f.said, [f])
            picks = book.choose(at, specs) or book.choose_attached(at, specs)
            found += [picks[0].point] if picks else []
        return found

    async def _has_only_begun(
        self,
        book: cat.Catalogue,
        points: Sequence[Any],
        specs: Sequence[Any],
        window: Tuple[datetime, datetime],
    ) -> bool:
        """Whether a building's own meter sent nothing in the week before, and its floors' did.

        "Is the weekend lower than a working day?" set 4,702 kWh of a Sunday, from a meter that
        had begun that morning, beside 876 kWh of the Saturday from the floors' (BUG-2428).
        """
        if not metered.kind_of(self._unit(points[0], specs)):
            return False
        floors = self._meters_of_the_floors(book, specs)
        if not floors:
            return False
        week = (window[0] - timedelta(days=7), window[0] - timedelta(seconds=1))
        (own, failed), (theirs, _) = await asyncio.gather(
            self._reader.stats(list(points), *week), self._reader.stats(floors, *week)
        )
        return not own and not failed and bool(theirs)

    async def _measure_floors(
        self,
        book: cat.Catalogue,
        match: cat.Match,
        name: str,
        specs: Sequence[Any],
        window: Optional[Tuple[datetime, datetime]],
        statistic: str,
        above: Optional[float],
        below: Optional[float],
    ) -> Optional[_Read]:
        """The building read as its floors, or None when no floor has a sensor for it either.

        What adds up is added up; anything else is averaged over the floors.
        """
        have_one = {f.iri for f in book.measuring(specs, "floor")}
        floors = [f for f in book.floors() if f.iri in have_one]
        if not floors:
            return None
        reads = await asyncio.gather(
            *(
                self._measure_at(
                    book, cat.Match(cat.FOUND, f.said, [f]), name, window, statistic, above, below
                )
                for f in floors
            )
        )
        refused = next((r for r in reads if r.status == NOT_PERMITTED), None)
        if refused:
            return refused
        have = [r for r in reads if r.value is not None]
        if not have:
            has = "1 floor has" if len(floors) == 1 else f"{len(floors)} floors have"
            note = f"{has} a sensor for {name} and none holds a reading then"
            lasts = [str((r.detail or {}).get("last_reading_before_it") or "") for r in reads]
            detail = {
                "note": note,
                **({"last_reading_before_it": max(lasts)} if any(lasts) else {}),
            }
            return _Read(reads[0].status, match.said, name, reads[0].unit, detail=detail)
        have = [_in_the_unit_of(have[:1], r) for r in have]
        unit = have[0].unit
        have = [r for r in have if r.unit == unit]
        adds = bool(metered.kind_of(unit)) and statistic not in ("highest", "lowest")
        figures = [float(r.value or 0.0) for r in have]
        value = sum(figures) if adds else statistics.fmean(figures)
        is_total = all(r.is_total for r in have)
        shown = "total" if is_total else statistic if window else "newest"
        used = metered.together([r.used for r in have if r.used]) if window else None
        detail: Dict[str, Any] = {
            "read_as": f"{len(have)} floors, {'added up' if adds else 'averaged'}",
            shown: _figure(value),
            "floors": [{"floor": r.place, shown: _figure(float(r.value or 0.0))} for r in have],
        }
        if used:
            detail = {**await self._total(used, window, match), **detail}
        if len(have) < len(floors):
            detail["floors_without_a_reading"] = len(floors) - len(have)
        bare = [f for f in book.floors() if f.iri not in have_one and book.rooms_on(f.floor)]
        if adds and len(bare) >= len(floors):
            # The one power sensor of a server room was the electricity of a four-floor building.
            only = ", ".join(f.said for f in floors)
            detail["only_metered_on"] = f"{only}; nothing measures it on {len(bare)} other floors"
            detail["_goes_with"] = {
                "figure": value,
                "unless": r"\bonly\b|no\s+(?:meter|sensor)|not\s+(?:the\s+)?whole|"
                + "|".join(re.escape(f.said.lower()) for f in floors),
                "text": f"Only {only} has a sensor for {name}, so this is not the whole building's.",
            }
        its = sorted({p.label for p, _at in book.sensors(specs) if p.uuid})
        if not adds and all(its) and len(its) <= 2 and len(bare) >= len(floors):
            # The vibration of one lift was the vibration of the building, "1 floors, averaged".
            sensors = " and ".join(f"'{x}'" for x in its)
            detail["the_only_sensors_of_it"] = its
            detail["_goes_with"] = {
                "figure": value,
                "unless": r"\bonly\b|" + "|".join(re.escape(x.split(" ")[0].lower()) for x in its),
                "text": f"It is what {sensors} reads: nothing else here has readings of {name}.",
            }
        if window:
            detail["from"] = self._to_local(window[0])
            detail["to"] = self._to_local(window[1] + timedelta(seconds=1))
        else:
            detail["time"] = max(str((r.detail or {}).get("time") or "") for r in have)
        detail["_series"] = sorted({s for r in have for s in (r.detail or {}).get("_series", [])})
        return _Read(OK, match.said, name, unit, value, detail, used, is_total)

    @staticmethod
    def _add_range(
        detail: Dict[str, Any],
        match: cat.Match,
        point: cat.Point,
        specs: Sequence[Any],
        unit: str,
        figures: Dict[str, Optional[float]],
    ) -> None:
        """Put the recommended range beside a reading of the air people are in, when one is held.

        Not beside a reading of a machine or of the outside: the range is for occupied rooms, and
        water leaving a boiler at 70 °C is not too warm.
        """
        if match.main is None or match.main.kind not in (
            "room", "zone", "floor", "building", "rooms"
        ):  # fmt: skip
            return
        if match.main.kind in ("room", "zone") and suitable.for_machines(match.main):
            return  # a server room at 61 °F was called too cold for the people in it (BUG-2305)
        if re.search(r"outside|outdoor|supply|return|water|equipment", point.text, re.I) or any(
            re.search(r"outside|outdoor|supply|return|water", c, re.I) for c in point.classes
        ):
            return
        for spec in specs:
            held = judgement.recommended(str(getattr(spec, "name", "")), unit, figures)
            if held:
                detail["recommended_range"] = held
                return

    def _other_unit(self, point: cat.Point, specs: Sequence[Any], unit: str) -> Dict[str, str]:
        """The unit of a second sensor when it is not the first one's."""
        its = self._unit(point, specs)
        return {"unit": its} if its and its != unit else {}

    async def _newest_of(
        self,
        match: cat.Match,
        name: str,
        unit: str,
        points: List[cat.Point],
        note: Dict[str, str],
        specs: Sequence[Any] = (),
    ) -> _Read:
        now = self._now()
        found, failed = await self._reader.newest(
            points, now - timedelta(hours=LATEST_WITHIN_HOURS), now
        )
        faulty = next((p for p in points if p.uuid in found and not found[p.uuid].possible), None)
        found = {u: n for u, n in found.items() if n.possible}
        using = next((p for p in points if p.uuid in found), None)
        if using is None and faulty is not None:
            detail = {"sensor": faulty.label or faulty.local, "note": _faulty(match, name, faulty)}
            return _Read(NO_ROWS, match.said, name, unit, detail=detail)
        if using is None:
            return await self._empty(
                match, name, unit, points, failed, f"in the last {LATEST_WITHIN_HOURS} hours"
            )
        newest, unit = found[using.uuid], self._unit(using, specs)
        detail: Dict[str, Any] = {
            **note,
            "sensor": using.label or using.local,
            "value": _figure(newest.value),
            "time": self._to_local(newest.at),
            "age": _age_in_words(now - newest.at),
        }
        others = [
            {
                "sensor": p.label or p.local,
                **self._other_unit(p, specs, unit),
                "value": _figure(found[p.uuid].value),
                "time": self._to_local(found[p.uuid].at),
            }
            for p in points
            if p is not using and p.uuid in found
        ]
        if others:
            detail["other_sensors_there"] = others
        if metered.kind_of(unit) in metered.AMOUNTS:
            # "How does that compare with the week before?" set one quarter-hour's 34 kWh beside
            # a week's total.
            detail["what_it_is"] = (
                "the amount of one metering interval (or a running total), not of a day or a "
                "week. For an amount used over a period, and to compare periods, use "
                "read_period or compare"
            )
        self._add_range(detail, match, using, specs, unit, {"value": newest.value})
        held = await self._records_about(match)
        if held:
            detail["records_about_it"] = held
        detail["_series"] = [using.store]
        return _Read(OK, match.said, name, unit, newest.value, detail)

    async def _empty(
        self,
        match: cat.Match,
        name: str,
        unit: str,
        points: List[cat.Point],
        failed: Dict[str, str],
        when: str,
        window: Optional[Tuple[datetime, datetime]] = None,
    ) -> _Read:
        """No figure: the store could not be read, or it holds nothing in the window."""
        if points[0].uuid in failed and all(p.uuid in failed for p in points):
            return _Read(FAILED, match.said, name, unit, detail={"error": failed[points[0].uuid]})
        wrong = await self._reader.left_out(points, *window) if window else 0
        if wrong:
            note = (
                f"{match.said} has a sensor for {name} and every reading it holds {when} "
                f"({wrong}) is outside the physically possible range, so none is a measurement"
            )
            return _Read(NO_ROWS, match.said, name, unit, detail={"note": note})
        now = self._now()
        gap = window or (now - timedelta(hours=LATEST_WITHIN_HOURS), now)
        before, after = await self._reader.beside(points[0], *gap)
        note = f"{match.said} has a sensor for {name} and it holds no reading {when}"
        detail: Dict[str, Any] = {"sensor": points[0].label or points[0].local, "note": note}
        if before:
            detail["last_reading_before_it"] = self._to_local(before)
        if after:
            detail["first_reading_after_it"] = self._to_local(after)
        if not before and not after:
            detail["note"] = f"{note}, nor at any other time"
        return _Read(NO_ROWS, match.said, name, unit, detail=detail)

    async def _figures_by_room(
        self,
        book: cat.Catalogue,
        rooms: Sequence[cat.Place],
        specs: Sequence[Any],
        window: Optional[Tuple[datetime, datetime]],
        statistic: str,
        above: Optional[float] = None,
    ) -> Any:
        """A ``_ByRoom``; or a result that says why nothing may be or could be read."""
        first: Dict[str, List[cat.Point]] = {}
        for room in rooms:
            match = cat.Match(cat.FOUND, room.said, [room])
            picks = book.choose(match, specs)
            if picks:
                first[room.iri] = [c.point for c in picks][:3]
        points = [p for ps in first.values() for p in ps]
        if not points:
            return _ByRoom()
        age = max(0.0, (self._now() - window[0]).total_seconds() / 60.0) if window else 0.0
        gives = (window[1] - window[0]).total_seconds() + 1 if window else 0.0
        refused = await self._refused_by_policy(points, age, gives)
        coarser = self._coarser(window, refused)
        if coarser:
            return await self._figures_by_room(book, rooms, specs, coarser, statistic, above)
        if refused:
            return refused
        figures: Dict[str, float] = {}
        over: Dict[str, int] = {}
        wrong: Set[str] = set()
        ends: Dict[str, Tuple[float, float, int]] = {}
        # Rooms set side by side are read in one unit: 72 °F was ranked above 23 °C.
        said = Counter(self._unit(ps[0], specs) for ps in first.values()).most_common()
        unit = next((u for u, _ in said if u), "")
        apart = {p.uuid: _to_unit(self._unit(p, specs), unit) for p in points}
        out = _ByRoom(unit=unit)
        for iri in [iri for iri, ps in first.items() if all(apart[p.uuid] is None for p in ps)]:
            out.other_unit.append(book.places[iri].said)
            del first[iri]
        points = [p for ps in first.values() for p in ps if apart[p.uuid] is not None]
        first = {iri: [p for p in ps if apart[p.uuid] is not None] for iri, ps in first.items()}
        if window is None:
            now = self._now()
            found, failed = await self._reader.newest(
                points, now - timedelta(hours=LATEST_WITHIN_HOURS), now
            )
            figures = {u: apart[u](n.value) for u, n in found.items() if n.possible}
            wrong = {u for u, n in found.items() if not n.possible}
            out.taken = [found[u].at for u in figures]
        else:
            stats, failed = await self._stats_in(points, window, above, apart, specs)
            pick = {
                "highest": lambda s: s.high,
                "lowest": lambda s: s.low,
                _HOW_MANY_READ: lambda s: float(s.n),
                _SWING: lambda s: s.high - s.low,
            }
            read = pick.get(statistic, lambda s: s.mean)
            figures = {u: read(s) for u, s in stats.items()}
            over = {u: s.above for u, s in stats.items()}
            ends = {u: (s.low, s.high, s.n) for u, s in stats.items()}
            wrong = {u for u, s in stats.items() if s.left_out}
        if not figures and failed:
            return {"status": FAILED, "error": next(iter(failed.values()))}
        stores: Set[str] = set()
        for room in rooms:
            if room.iri not in first:
                continue
            if any(p.uuid in wrong for p in first[room.iri]):
                out.faulty.append(room.said)
            using = next((p for p in first[room.iri] if p.uuid in figures), None)
            if using is None:
                out.missing.append(room.said)
                continue
            out.rows.append((room, figures[using.uuid], over.get(using.uuid, 0)))
            stores.add(using.store)
            if using.uuid in ends:
                low, high, _n = out.ends[room.iri] = ends[using.uuid]
                if out.peak is None or high > out.peak[0]:
                    out.peak = (high, room, using)
                if out.trough is None or low < out.trough[0]:
                    out.trough = (low, room, using)
        out.stores = sorted(stores)
        return out

    async def _stats_in(
        self,
        points: Sequence[cat.Point],
        window: Tuple[datetime, datetime],
        above: Optional[float],
        apart: Dict[str, Any],
        specs: Sequence[Any],
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """The statistics of a period, each sensor's put in the unit they are compared in.

        A limit is in that unit too, so it goes to each sensor in the sensor's own.
        """
        groups: Dict[str, List[cat.Point]] = {}
        for p in points:
            groups.setdefault(
                self._unit(p, specs) if apart[p.uuid] is not _AS_IT_IS else "", []
            ).append(p)
        stats: Dict[str, Any] = {}
        failed: Dict[str, str] = {}
        for of in groups.values():
            to = apart[of[0].uuid]
            limit = above if above is None or to is _AS_IT_IS else to.back(above)
            got, bad = await self._reader.stats(of, *window, above=limit)
            failed.update(bad)
            for uuid, s in got.items():
                stats[uuid] = (
                    s
                    if to is _AS_IT_IS
                    else replace(s, mean=to(s.mean), high=to(s.high), low=to(s.low))
                )
        return stats, failed

    async def _single_reading(
        self,
        found: Optional[Tuple[float, cat.Place, cat.Point]],
        window: Tuple[datetime, datetime],
    ) -> Dict[str, Any]:
        """One extreme reading of a period: how much, in which room, and when."""
        if found is None:
            return {}
        value, room, point = found
        said = {"value": _figure(value), "room": room.said}
        at = await self._reader.reached_at(point, value, *window)
        return {**said, "at": self._to_local(at)} if at else said

    async def _last_of_a_few(
        self, points: Sequence[cat.Point], window: Optional[Tuple[datetime, datetime]]
    ) -> str:
        """The local time of the last reading before a window among a few of many sensors, or ""."""
        now = self._now()
        gap = window or (now - timedelta(hours=LATEST_WITHIN_HOURS), now)
        few = [p for p in points if p.uuid][:: max(1, len(points) // 3)][:3]
        found = await asyncio.gather(*(self._reader.beside(p, *gap) for p in few))
        before = [b for b, _after in found if b]
        return self._to_local(max(before)) if before else ""

    async def _measure_rooms(
        self,
        book: cat.Catalogue,
        match: cat.Match,
        rooms: Sequence[cat.Place],
        name: str,
        specs: Sequence[Any],
        window: Optional[Tuple[datetime, datetime]],
        statistic: str,
        above: Optional[float],
        below: Optional[float],
    ) -> _Read:
        """A floor or the building, read as its rooms."""
        got = await self._figures_by_room(book, rooms, specs, window, statistic, above)
        if isinstance(got, dict):
            return _Read(got["status"], match.said, name, detail=got)
        rows, missing, unit, stores, faulty = (
            got.rows, got.missing, got.unit, got.stores, got.faulty,
        )  # fmt: skip
        if not rows and not missing:
            return _Read(NOTHING_MATCHED, match.said, name)
        if not rows:
            note = f"{len(missing)} rooms have a sensor for {name} and none holds a reading then"
            last = await self._last_of_a_few([p for p, _ in book.sensors(specs)], window)
            detail = {"note": note, **({"last_reading_before_it": last} if last else {})}
            return _Read(NO_ROWS, match.said, name, unit, detail=detail)
        rows.sort(key=lambda r: (-r[1], r[0].said))
        values = [v for _, v, _ in rows]
        figure = {"highest": max(values), "lowest": min(values)}.get(
            statistic, statistics.fmean(values)
        )
        detail: Dict[str, Any] = {
            "read_as": f"{len(rows)} room{'s' if len(rows) > 1 else ''}, one sensor each",
            "average_of_rooms": _figure(statistics.fmean(values)),
            "highest_room": {"room": rows[0][0].said, "value": _figure(rows[0][1])},
            "lowest_room": {"room": rows[-1][0].said, "value": _figure(rows[-1][1])},
            "rooms_without_a_reading": len(missing),
        }
        if got.taken:
            # "When was that last measured?", of a floor, was told that no lookup gives the time.
            detail["newest_reading_at"] = self._to_local(max(got.taken))
            if max(got.taken) - min(got.taken) > timedelta(hours=1):
                detail["oldest_of_these_readings_at"] = self._to_local(min(got.taken))
        if match.main is not None and match.main.kind == "rooms" and len(rows) <= 30:
            detail["each_room"] = {r.said: _figure(v) for r, v, _ in rows}
        if judgement.is_a_state(name, unit) and window is None and set(values) <= {0.0, 1.0}:
            # "Any doors left open?" was answered that a closed building has none open, beside an
            # average of 0.53: 124 of the 233 contacts read open.
            del detail["average_of_rooms"], detail["highest_room"], detail["lowest_room"]
            at_one = [r.said for r, v, _ in rows if v]
            detail["rooms_that_read_1"] = {
                "how_many": len(at_one), "of": len(rows), "they_are": at_one[:25]
            }  # fmt: skip
            detail["read_this"] = "1 is on, open or detected, and 0 is off, closed or nothing"
            if 0 < len(at_one) <= _FEW_TO_NAME:
                # "One door is detected as open", and which one was left out.
                numbers = (re.search(r"\d[\w.]*", r) for r in at_one)
                detail["_goes_with"] = {
                    "unless": "|".join(
                        re.escape((m.group(0) if m else "?").lower()) for m in numbers
                    ),
                    "text": f"{'It is' if len(at_one) == 1 else 'They are'} {', '.join(at_one)}.",
                }
        if faulty:
            detail["readings_left_out"] = _LEFT_OUT_ROOMS + ", ".join(faulty[:15])
        if got.other_unit:
            detail["not_in_these_figures"] = got.in_another_unit()
        if unit == "people":
            detail["total_people"] = _figure(sum(values))
        if window:
            detail["from"], detail["to"] = (
                self._to_local(window[0]),
                self._to_local(window[1] + timedelta(seconds=1)),
            )
            # The highest room by its average is seldom the room of the highest reading.
            detail["highest_single_reading"] = await self._single_reading(got.peak, window)
            detail["lowest_single_reading"] = await self._single_reading(got.trough, window)
        spread = {
            "average": statistics.fmean(values),
            "highest_room": values[0],
            "lowest_room": values[-1],
        }
        held = (judgement.recommended(str(getattr(s, "name", "")), unit, spread) for s in specs)
        limits = next((h for h in held if h), None)
        if limits:
            detail["recommended_range"] = limits
        figure_is = {"highest": "highest", "lowest": "lowest"}.get(
            statistic, "average" if window else "newest_reading"
        )
        if above is not None:
            # Two different questions. Given only the second, a model listed 15 rooms that
            # had one reading over the limit as rooms whose average was (part B, run 1).
            over = [r for r in rows if r[1] > above]
            detail["limit"] = {
                "above": above,
                f"rooms_whose_{figure_is}_is_above": len(over),
                "they_are": [r[0].said for r in over[:25]],
            }
            if window:
                # "Which rooms went above 1000 ppm?" was answered "66 rooms" and could name none.
                share = {r[0].iri: 100.0 * r[2] / got.ends[r[0].iri][2] for r in rows if r[2]}
                hit = sorted(share, key=lambda iri: (-share[iri], iri))
                said = {r[0].iri: r[0].said for r in rows}
                detail["limit"]["rooms_with_at_least_one_reading_above"] = len(hit)
                detail["limit"]["those_rooms"] = [
                    {
                        "room": said[iri],
                        "highest": _figure(got.ends[iri][1]),
                        "percent_of_readings_above": round(share[iri], 1),
                        "about_hours_above": self._hours_of(window, share[iri] / 100.0),
                    }
                    for iri in hit[:_ROOMS_LISTED]
                ]
                if len(hit) > _ROOMS_LISTED:
                    # "Every room was above it for the entire 736 hours" was read from the first few.
                    least = {
                        "room": said[hit[-1]],
                        "percent_of_readings_above": round(share[hit[-1]], 1),
                        "about_hours_above": self._hours_of(window, share[hit[-1]] / 100.0),
                    }
                    detail["limit"]["the_least_of_all_these_rooms"] = least
                detail["limit"]["hours_in_the_period"] = self._hours_of(window)
                detail["limit"].update(_the_rest([r[0] for r in rows if r[0].iri in share]))
        if below is not None:
            low = [r for r in rows if r[1] < below]
            detail["limit_below"] = {
                "below": below,
                f"rooms_whose_{figure_is}_is_below": len(low),
                "they_are": [r[0].said for r in low[:25]],
            }
            if window:
                hit = sorted((r for r in rows if got.ends[r[0].iri][0] < below), key=lambda r: (
                    got.ends[r[0].iri][0], r[0].said
                ))  # fmt: skip
                detail["limit_below"]["rooms_with_at_least_one_reading_below"] = len(hit)
                detail["limit_below"]["those_rooms"] = [
                    {"room": r[0].said, "lowest": _figure(got.ends[r[0].iri][0])}
                    for r in hit[:_ROOMS_LISTED]
                ]
                detail["limit_below"].update(_the_rest([r[0] for r in hit]))
        detail["_series"] = stores
        return _Read(OK, match.said, name, unit, figure, detail)

    async def read_now(self, place: str, quantity: str) -> Dict[str, Any]:
        """The newest reading of a quantity in a place, or in each of the few a name fits."""
        read = (await self._measure(place, quantity, None, "latest")).result()
        if read.get("status") == AMBIGUOUS:
            return await self._read_at_each(read, quantity)
        if read.get("status") == OK and metered.kind_of(read.get("unit")) in metered.AMOUNTS:
            await self._add_the_power(read, place)
        elif read.get("status") == OK and str(read.get("unit")) in _KILOWATTS:
            await self._add_the_meter(read, place)
        if read.get("status") == OK and read.get("unit") == full.PEOPLE:
            await self._add_how_full(read, place, quantity)
        return read

    async def _read_at_each(self, stop: Dict[str, Any], quantity: str) -> Dict[str, Any]:
        """The reading of each place a name fits, when they are few; else the choice as it was.

        "What does the sensor in the server room show?" was answered with "which one?" by a
        building with three. Three readings answer it, and the person sees which is theirs.
        """
        fits = stop.get("candidates") or []
        if not 2 <= len(fits) <= _FEW_ENOUGH_TO_READ or stop.get("candidates_per_floor"):
            return stop
        each = await asyncio.gather(*(self.read_now(c["id"], quantity) for c in fits))
        if not any(r.get("status") == OK for r in each):
            return stop
        kept = ("value", "newest", "average_of_rooms", "unit", "time", "note", "status")
        return {
            "status": OK,
            "quantity": quantity,
            "name_asked": stop.get("place"),
            "the_name_fits": f"{len(fits)} places, and each was read. Give every one with its "
            "room or floor, so that the person sees which is theirs",
            "each": [
                {
                    "place": c["name"],
                    "id": c["id"],
                    "floor": c.get("floor"),
                    **{
                        k: r[k]
                        for k in kept
                        if r.get(k) is not None and (k, r[k]) != ("status", OK)
                    },
                }
                for c, r in zip(fits, each)
            ],
            **{
                k: r[k]
                for r in each
                if r.get("status") == OK
                for k in ("recommended_range", "_series")
                if r.get(k)
            },
        }

    async def _sizes(self, rooms: Sequence[cat.Place]) -> Dict[str, Dict[str, int]]:
        """room IRI -> how many it is recorded to hold: its capacity, its seats, or both."""
        declared = (await suitable.capacities(self._sparql, self.namespace)).declared
        records, _classes = await self._book()
        about = suitable.records_about(rooms, records)
        out: Dict[str, Dict[str, int]] = {}
        for room in rooms:
            entry = declared.get(room.iri)
            held = {"capacity": entry.value} if entry and entry.value is not None else {}
            for row in about.get(room.iri, []):
                count = str(row.fields.get("seatCount") or "")
                if count.isdigit():
                    held["seats"] = int(count)
            if held:
                out[room.iri] = held
        return out

    async def _people_and_places(
        self,
        book: cat.Catalogue,
        rooms: Sequence[cat.Place],
        quantity: str,
        window: Optional[Tuple[datetime, datetime]] = None,
        stat: str = "latest",
    ) -> Dict[str, Tuple[float, int]]:
        """room IRI -> (people in it, how many it holds), for rooms with both."""
        sizes = {iri: full.holds(held) for iri, held in (await self._sizes(rooms)).items()}
        sized = [r for r in rooms if sizes.get(r.iri)]
        if not sized:
            return {}
        got = await self._figures_by_room(book, sized, await self._specs(quantity), window, stat)
        if isinstance(got, dict):
            return {}
        return {room.iri: (value, int(sizes[room.iri] or 0)) for room, value, _ in got.rows}

    async def _add_how_full(self, read: Dict[str, Any], place: str, quantity: str) -> None:
        """Beside a count of people now, how many the place holds, where that is recorded."""
        book, match, stop = await self._place(place)
        if stop or match.main is None:
            return
        if match.main.kind in ("room", "zone"):
            size = full.holds((await self._sizes([match.main])).get(match.main.iri) or {})
            if size and isinstance(read.get("value"), (int, float)):
                read.update(full.of_a_room(float(read["value"]), size))
            return
        rooms = self._rooms_of(book, match)
        pairs = await self._people_and_places(book, rooms, quantity)
        if pairs:
            read["rooms_with_a_recorded_number"] = full.of_several(
                list(pairs.values()), len(rooms) - len(pairs)
            )
            read["places_left_means"] = full.NOTE

    async def _add_how_full_each(self, result: Dict[str, Any], rows: Sequence[Any]) -> None:
        """Beside a ranking of rooms by their people, the places left in those with a number."""
        sizes = {i: full.holds(h) for i, h in (await self._sizes([r[0] for r in rows])).items()}
        both = {
            room.said: {
                "people": _figure(value),
                **full.of_a_room(value, int(sizes[room.iri] or 1)),
            }
            for room, value, _over in rows
            if sizes.get(room.iri)
        }
        if not both:
            return
        for row in result["rooms"]:
            row.update({k: v for k, v in both.get(row["room"], {}).items() if k != "people"})
        by_space = sorted(both, key=lambda r: (-both[r]["places_left"], r))[:5]
        by_share = sorted(both, key=lambda r: (-both[r]["percent_full"], r))
        if full.OVER_FULL_RE.search(self.question or ""):
            # Beside the five fullest, three that were exactly full were named as overcrowded.
            result["read_this"] = full.OVER_FULL
        else:
            result["most_places_left_first"] = [{"room": r, **both[r]} for r in by_space]
            result["fullest_for_their_size_first"] = [{"room": r, **both[r]} for r in by_share[:5]]
        result["rooms_with_a_recorded_number"] = len(both)
        result["rooms_with_more_people_than_they_hold"] = [
            {"room": r, **both[r]} for r in by_share if "more_than_it_holds_by" in both[r]
        ] or f"none of the {len(both)} rooms with a recorded number"
        result["places_left_means"] = full.NOTE

    async def _add_how_full_floors(
        self,
        result: Dict[str, Any],
        book: cat.Catalogue,
        floors: Sequence[cat.Place],
        quantity: str,
        window: Optional[Tuple[datetime, datetime]],
        stat: str,
    ) -> None:
        """Beside a ranking of floors by their people, the places left in the rooms of each."""
        rooms = book.rooms_on(None)
        pairs = await self._people_and_places(book, rooms, quantity, window, stat)
        number = {f.said: f.floor for f in floors}
        left: Dict[str, int] = {}
        for row in result["floors"]:
            here = [r for r in rooms if r.floor == number.get(row["floor"])]
            both = [pairs[r.iri] for r in here if r.iri in pairs]
            if both:
                held = full.of_several(both, len(here) - len(both))
                row["rooms_with_a_recorded_number"] = held
                left[row["floor"]] = held["places_left"]
        if left:
            result["most_places_left_first"] = sorted(left, key=lambda f: (-left[f], f))
            result["places_left_means"] = full.NOTE

    async def _kilowatts_by_the_meter(self, place: str, quantity: str) -> Optional[float]:
        """What the meter of a place counted in the last hour, as its average power.

        An hour holds three readings of a quarter of an hour or four, by the minute it is asked in,
        and their sum was taken for the hour: 99.93 kW, and 133 some minutes later (BUG-2683).
        """
        hour = (self._now() - timedelta(hours=1), self._now())
        read = await self._measure(place, quantity, hour, "average")
        counted = read.result()
        if counted.get("status") != OK or str(counted.get("total_unit")).lower() != "kwh":
            return None
        pace = read.used.per_hour if read.used and read.used.covered >= 0.5 else None
        return _figure(pace) if pace is not None else counted.get("total")

    async def _add_the_meter(self, read: Dict[str, Any], place: str) -> None:
        """Beside the power read in a building or on a floor, what its meter says, when it differs.

        "How much power are you using?" was told 12.07 kW, with 59 kWh counted in that hour
        (28 December 2026): the power sensors covered a part of what the meters do.
        """
        book, match, stop = await self._place(place)
        if stop or not match.main or match.main.kind not in ("building", "floor"):
            return
        figure = read.get("newest", read.get("value"))
        by_the_meter = await self._kilowatts_by_the_meter(place, "energy")
        if _disagree(figure, read.get("unit"), by_the_meter):
            read["by_the_meter"] = {"value": by_the_meter, "unit": "kW", "is": _BY_THE_LAST_HOUR}
            read["which_figure"] = (
                f"what the whole place uses is by_the_meter, about {by_the_meter} kW; the power "
                "sensors read here cover only a part of it"
            )

    async def by_the_meters(
        self,
        places: Sequence[Any],
        windows: Sequence[Optional[Tuple[datetime, datetime]]],
        quantity: str,
        stat: str,
        reads: Sequence[_Read],
        always: bool = False,
    ) -> List[_Read]:
        """The power of the building or of floors from their meters, for all of the reads or none.

        "What is our usual power use?" was 11 kW by the sensors of a building whose meters count
        96 (31 December 2026): they cover a part of it. When one of the reads that are set beside
        each other is far from its meter, all are taken from the meters. ``always`` is for a
        period set beside one that was: what has no meter reading then has no figure.
        """
        reads = list(reads)
        have = [i for i, r in enumerate(reads) if r.value is not None]
        if stat not in ("average", "latest") or not (have or always):
            return reads
        if any(str(reads[i].unit) not in _KILOWATTS for i in have):
            return reads
        book = await self._map()

        async def _counted(i: int) -> Optional[_Read]:
            match = places[i]
            if not isinstance(match, cat.Match):
                _book, match, stop = await self._place(match)
                if stop:
                    return None
            if match.main is None or match.main.kind not in ("building", "floor"):
                return None
            window = windows[i] or (self._now() - timedelta(hours=1), self._now())
            read = await self._measure_at(book, match, "energy", window, "average")
            pace = read.used.per_hour if read.used else None
            if not read.is_total or pace is None or str(read.unit).lower() != "kwh":
                return None
            shown = "newest" if stat == "latest" else "average"
            detail = {
                shown: _figure(pace),
                "read_as": BY_THE_METERS,
                "_series": (read.detail or {}).get("_series", []),
            }
            return replace(
                read, quantity=quantity, unit="kW", value=pace, is_total=False, detail=detail
            )

        counted = dict(
            zip(range(len(reads)), await asyncio.gather(*map(_counted, range(len(reads)))))
        )
        if always:
            nothing = {"value": None, "status": NO_ROWS, "used": None}
            return [counted[i] or replace(r, **nothing) for i, r in enumerate(reads)]
        if not all(counted[i] for i in have) or not any(
            _disagree(reads[i].value, reads[i].unit, counted[i].value) for i in have
        ):
            return reads
        return [counted[i] if i in have else r for i, r in enumerate(reads)]

    async def _course_by_the_meters(
        self, read: Dict[str, Any], place: str, start: str, end: str, every: str
    ) -> Dict[str, Any]:
        """The power of the building or of a floor hour by hour, from its meters when they differ."""
        _book, match, stop = await self._place(place)
        if stop or not match.main or match.main.kind not in ("building", "floor"):
            return read
        counted = await self._over_time(place, "energy", start, end, every, as_power=True)
        if counted.get("status") != OK or counted.get("unit") != "kW":
            return read
        told, by_them = (
            [float(r["average"]) for r in one.get("slices") or [] if r.get("average") is not None]
            for one in (read, counted)
        )
        if not told or not by_them:
            return read
        if not _disagree(statistics.fmean(told), read["unit"], statistics.fmean(by_them)):
            return read
        return {**counted, "quantity": read["quantity"], "read_as": BY_THE_METERS}

    async def _by_the_meter_then(
        self, read: Dict[str, Any], place: str, window: Tuple[datetime, datetime]
    ) -> Dict[str, Any]:
        """A period of power in a building or on a floor, with what its meter counted, when that differs.

        "What was the power usage last week?" was told 3,025 kWh, the power sensors multiplied by the
        hours, and the meters had counted 16,145. With both beside each other the answer took the
        total of the one and the average of the other, and a floor's kWh for kW, so what the meters
        say is the result here, and what the sensors read stands apart, by its own name.
        """
        if str(read.get("unit")) not in _KILOWATTS or read.get("average") is None:
            return read
        _book, match, stop = await self._place(place)
        if stop or not match.main or match.main.kind not in ("building", "floor"):
            return read
        counted = (await self._measure(place, "energy", window, "average")).result()
        hours = (min(window[1], self._now()) - window[0]).total_seconds() / 3600.0
        if counted.get("status") != OK or not counted.get("total") or hours <= 0:
            return read
        if str(counted.get("total_unit")).lower() != "kwh":
            return read
        average = round(float(counted["total"]) / hours, 2)
        if not _disagree(read["average"], read["unit"], average):
            return read
        whose = {k: read[k] for k in ("place", "quantity", "from", "to") if k in read}
        part = {
            k: v
            for k, v in read.items()
            if k not in ("status", "_series", *whose) and not str(k).startswith("total")
        }
        floors = [
            {
                "floor": f.get("floor"),
                "total_kwh": f["total"],
                "average_kw": round(float(f["total"]) / hours, 2),
            }
            for f in counted.get("floors") or []
            if isinstance(f, dict) and f.get("total") is not None
        ]
        return {
            "status": OK,
            **whose,
            "read_as": "what the electricity meters counted",
            "total": counted["total"],
            "total_unit": counted["total_unit"],
            "average": average,
            "unit": "kW",
            **({"floors": floors} if floors else {}),
            "power_sensors_of_a_part_of_it": {
                "note": "they cover only a part of this place: for how it went up and down, never "
                "for how much was used",
                **part,
            },
            "_series": sorted({*read.get("_series", []), *counted.get("_series", [])}),
        }

    async def _add_the_power(self, read: Dict[str, Any], place: str) -> None:
        """Beside a meter's newest amount, the power drawn now, when the place has a reading of it.

        "What is the building using right now in kilowatts?" was answered with the 13.26 kWh of
        the last interval, with a power meter on every floor.
        """
        if "wh" not in str(read.get("unit") or "").lower():
            return
        power = (await self._measure(place, "electric power", None, "latest")).result()
        if power.get("status") != OK or power.get("unit") == read.get("unit"):
            return
        figure = power.get("newest", power.get("value"))
        read["power_now"] = {"newest": figure, "unit": power.get("unit"), "time": power.get("time")}
        read["which_figure"] = (
            f"'using right now' is power_now, in {power.get('unit')}; the {read['unit']} figure "
            "is what the meter counted in its last interval"
        )
        by_the_meter = await self._kilowatts_by_the_meter(place, str(read.get("quantity") or ""))
        if _disagree(figure, power.get("unit"), by_the_meter):
            read["power_now"] = {"newest": by_the_meter, "unit": "kW", "is": _BY_THE_LAST_HOUR}
            read["which_figure"] = (
                f"'using right now' is power_now, about {by_the_meter} kW by the meter. The power "
                f"sensors there read {figure} {power.get('unit')} and cover only a part of it: "
                "do not give that as what is used"
            )
        read["_series"] = sorted({*read.get("_series", []), *power.get("_series", [])})

    async def read_period(
        self,
        place: str,
        quantity: str,
        start: str,
        end: str,
        above: Optional[float] = None,
        below: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Average, highest and lowest over a period, and whether a limit was passed."""
        window = self._window(start, end)
        if isinstance(window, dict):
            return window
        if judgement.ADVISED in (above, below):
            above, below = await self._as_advised(quantity, above, below)
        try:
            above = float(above) if above is not None else None
            below = float(below) if below is not None else None
        except (TypeError, ValueError):
            return {"status": BAD_ARGUMENTS, "error": "above and below must be numbers"}
        if not above and not below:
            above = below = None  # both filled with 0 by a model that was given no limit
        if above is None and below is None:
            each = await self._each_day_instead(place, quantity, window)
            if each:
                return each
        read = await self._measure(place, quantity, window, "average", above, below)
        result = await self._by_the_meter_then(read.result(), place, window)
        if read.point is not None and self._to_utc(start) == self._to_utc(end, end_of_day=True):
            result = {"status": result.pop("status"), **await self._then(read, start), **result}
        elif result.get("total_people") is not None:
            most = await self._most_at_one_time(place, quantity, start, end, window)
            result["people_on_average_through_the_period"] = result.pop("total_people")
            result = {"status": result.pop("status"), **most, **result}
        elif window[1] >= self._now() and _WORSE_THAN_NOW_RE.search(self.question or ""):
            result = {"status": result.pop("status"), **await self._beside_now(read), **result}
        if result.get("total") is not None and out_of_hours.ASKED_RE.search(
            self.in_full or self.question or ""
        ):
            parts = await out_of_hours.split(self, place, quantity, start, end)
            result = {"status": result.pop("status"), **parts, **result}
        if above is None and below is None and _EACH_FLOOR_RE.search(self.question or ""):
            floors = await self.rank_places(quantity, start=start, end=end, of="floors")
            if floors.get("status") == OK:
                # The question is about them all, and this one is a line of it.
                keep = ("statistic", "unit", "for_their_size", "floors", "floors_without_a_figure")
                every = {k: floors[k] for k in keep if k in floors}
                stores = sorted({*(result.pop("_series", None) or []), *(floors["_series"] or [])})
                result = {"status": result.pop("status"), "every_floor": every, **result}
                result["_series"] = stores
        return result

    async def _as_advised(
        self, quantity: str, above: Any, below: Any
    ) -> Tuple[Optional[float], Optional[float]]:
        """The ends of the recommended range, in the unit read here, where "too warm" was said.

        None where no range is held: the reading is then given without a limit.
        """
        book, held = await self._map(), {}
        for spec in await self._specs(quantity):
            units = Counter(self._unit(p, [spec]) for p, _at in book.sensors([spec]))
            if units and not held:
                unit = units.most_common(1)[0][0]
                held = judgement.recommended(str(getattr(spec, "name", "")), unit, {}) or {}
        return (
            held.get("to") if above == judgement.ADVISED else above,
            held.get("from") if below == judgement.ADVISED else below,
        )

    async def _each_day_instead(self, place: str, quantity: str, window: Any) -> Dict[str, Any]:
        """Every day of the period asked about, when one of them is looked up by itself, or {}.

        "The average, lowest and highest for each day last week" was read one day at a time, and
        the turn ran out of time on the fourth of the seven (BUG-2347).
        """
        from orchestrator.services.agent import why_so
        from orchestrator.services.requested_interval import building_local_now

        asked = self.in_full or self.question or ""
        if window[1] - window[0] > timedelta(days=1, minutes=1) or not _OF_EACH_DAY_RE.search(
            asked
        ):
            return {}
        whole = why_so.period_of(asked, building_local_now())
        span = self._window(whole["start"], whole["end"]) if whole else None
        if not isinstance(span, tuple) or span[1] - span[0] < timedelta(days=2):
            return {}
        if not span[0] <= window[0] < span[1]:
            return {}  # a day outside that period is looked up for another reason
        each = await self.read_over_time(place, quantity, whole["start"], whole["end"], "day")
        if each.get("status") != OK:
            return {}
        return {
            "status": each.pop("status"),
            "read_as": "every day of the period asked about, in this one lookup: no other is needed",
            **each,
        }

    async def _most_at_one_time(
        self, place: str, quantity: str, start: str, end: str, window: Any
    ) -> Dict[str, Any]:
        """How many people were there at the busiest hour of a few days, or {}.

        "The building recorded a total of 42.89 people" was said of a day with 136 in it at ten:
        the figure is the average of all its hours, the night among them (BUG-2351).
        """
        if not timedelta(hours=2) < window[1] - window[0] <= timedelta(days=8):
            return {}
        hours = await self.read_over_time(place, quantity, start, end, "hour")
        rows = [
            (float(r["average"]) * float(r.get("rooms") or 1), str(r["when"]))
            for r in hours.get("slices") or []
            if r.get("average") is not None
        ]
        if not rows:
            return {}
        most, at = max(rows, key=lambda x: x[0])
        return {
            "people_here_at_the_busiest_hour": round(most),
            "the_busiest_hour_began": at,
            "how_to_say_it": "say how many were here at the busiest hour. People are counted at "
            "one time: no figure here is how many came in",
        }

    async def _beside_now(self, read: _Read) -> Dict[str, Any]:
        """How the newest reading of a sensor stands to a period that runs up to it.

        "Has it been worse than this before?", of a dry room at 47.41 %, was given the lowest of
        the month, 40.45 %, and answered that it had never been lower.
        """
        detail = read.detail or {}
        low, high = detail.get("lowest"), detail.get("highest")
        if read.point is None or low is None or high is None:
            return {}
        found, _failed = await self._reader.newest([read.point], None, None)
        last = found.get(read.point.uuid)
        if last is None or not last.possible:
            return {}
        now, unit = _figure(last.value), read.unit or ""
        lower = f"yes, down to {low} {unit}" if low < now else "no"
        higher = f"yes, up to {high} {unit}" if high > now else "no"
        return {
            "newest_reading": now,
            "newest_reading_at": self._to_local(last.at),
            "has_been_lower_than_the_newest_in_this_period": lower.strip(),
            "has_been_higher_than_the_newest_in_this_period": higher.strip(),
        }

    async def _then(self, read: _Read, moment: Any) -> Dict[str, Any]:
        """What a sensor read at a moment that was asked about.

        "How many people were in the room at two?" was given the half hour around two and its
        average, 7.23, and was answered with "I have no reading for that exact instant".
        """
        at = self._to_utc(moment)
        found, _failed = await self._reader.newest([read.point], at - _AROUND, at)
        last = found.get(read.point.uuid)
        if last is None or not last.possible:
            return {}
        return {
            "asked_about": self._to_local(at),
            "it_read_then": _figure(last.value),
            "that_reading_was_at": self._to_local(last.at),
            "around_then": "the figures below are of the half hour around it",
        }

    async def _each_floor_between(self, quantity: str, sides: List[Any]) -> Dict[str, Any]:
        """Each floor's figure in two periods, in order of how much it changed.

        "Which floor drove that?", after one week was set beside the one before, was looked up
        floor by floor and period by period, and then not answered (BUG-2448).
        """
        periods = [s for s in sides if isinstance(s, dict) and s.get("start") and s.get("end")][:2]
        if len(periods) < 2:
            return {"status": BAD_ARGUMENTS, "error": "of='floors' needs two sides, each a period"}
        periods.sort(key=lambda s: str(s["start"]))
        ranked = []
        for s in periods:
            got = await self.rank_places(
                quantity, statistic="average", start=s["start"], end=s["end"], top=50, of="floors"
            )
            if got.get("status") != OK or not got.get("floors"):
                return got
            ranked.append(got)
        days = [self._passed_s(self._window(s["start"], s["end"])) / 86400.0 for s in periods]
        in_part = any("total_covers" in f for got in ranked for f in got["floors"])
        a_day = ranked[0].get("statistic") == "total" and (in_part or abs(days[0] - days[1]) > 0.05)

        def figure(row: Dict[str, Any], n: float) -> float:
            if not a_day:
                return float(row["value"])
            return float(row.get("total_per_day_with_readings") or row["value"] / n)

        earlier, later = ({f["floor"]: figure(f, n) for f in got["floors"]}
                          for got, n in zip(ranked, days))  # fmt: skip
        rows = [
            {
                "floor": name,
                "earlier": _figure(earlier[name]),
                "later": _figure(later[name]),
                "change": _figure(later[name] - earlier[name]),
                "change_percent": (
                    round(100 * (later[name] / earlier[name] - 1), 1) if earlier[name] else None
                ),
            }
            for name in earlier
            if name in later
        ]
        if not rows:
            return {"status": NO_ROWS, "quantity": quantity, "note": "no floor has both periods"}
        rows.sort(key=lambda r: -abs(r["change"]))
        shares = [abs(r["change_percent"] or 0) for r in rows]
        # Drawn after the week's totals, 407 kWh a day was called the week's use of the floor.
        per_day = " per day" if a_day else ""
        out = {
            "status": OK,
            "quantity": ranked[0].get("quantity", quantity),
            "statistic": "total per day" if a_day else ranked[0].get("statistic"),
            "unit": f"{ranked[0].get('unit', '')}{per_day}",
            "earlier_period": {k: periods[0][k] for k in ("start", "end")},
            "later_period": {k: periods[1][k] for k in ("start", "end")},
            "floors": rows,
            "floors_are_in_order_of": "how much they changed, the most first",
            "all_floors_together": {
                "rose": sum(r["change"] > 0 for r in rows),
                "fell": sum(r["change"] < 0 for r in rows),
            },
            "_series": ranked[0].get("_series") or [],
        }
        if a_day and in_part:
            out["why_per_day"] = (
                "a period has readings for only a part of its days, so the totals of the two "
                "cannot be set side by side: say that the figures are per day with readings"
            )
        if max(shares) - min(shares) < 2 and len(rows) > 2:
            out["none_stands_out"] = (
                "every floor changed by about the same share: say that no one floor drove it"
            )
        return out

    async def compare(
        self, quantity: str, sides: Any, statistic: str = "average", of: str = ""
    ) -> Dict[str, Any]:
        """Every side's figure and which is higher, or which side has none."""
        if not isinstance(sides, list) or len(sides) < 2:
            return {"status": BAD_ARGUMENTS, "error": "give at least two sides to compare"}
        if str(of or "").lower().startswith("floor"):
            return await self._each_floor_between(quantity, sides)
        stat = _STATISTICS.get(str(statistic or "average").lower(), "average")
        rows: List[Dict[str, Any]] = []
        reads: List[_Read] = []
        hours: List[float] = []
        windows: List[Optional[Tuple[datetime, datetime]]] = []
        for side in sides[:6]:
            if not isinstance(side, dict) or not side.get("place"):
                return {"status": BAD_ARGUMENTS, "error": "each side needs a place"}
            window = None
            if side.get("start") or side.get("end"):
                window = self._window(side.get("start"), side.get("end"))
                if isinstance(window, dict):
                    return window
            elif stat != "latest":
                stat = "latest"
            windows.append(window)
            reads.append(await self._measure(side["place"], quantity, window, stat))
        reads = await self._on_one_footing(
            [side["place"] for side in sides[:6]], windows, quantity, stat, reads
        )
        reads = await self.by_the_meters(
            [side["place"] for side in sides[:6]], windows, quantity, stat, reads
        )
        for i, (window, read) in enumerate(zip(windows, list(reads))):
            read = reads[i] = _in_the_unit_of(reads[:i], read)
            if window and read.used:
                hours.append(self._passed_s(window) * read.used.covered / 3600.0)
            row: Dict[str, Any] = {"place": read.place}
            if window:
                row["from"] = self._to_local(window[0])
                row["to"] = self._to_local(window[1] + timedelta(seconds=1))
            row["status"] = read.status
            if read.value is not None:
                row["total" if read.is_total else stat] = _figure(read.value)
            detail = read.detail or {}
            for key in ("so_far", "total_covers", "total_per_day", "floors"):
                if read.is_total and detail.get(key):
                    row[key] = detail[key]
            keys = ("sensor", "read_as", "note", "error", "candidates", "measured_there", "time")
            for key in keys:
                if detail.get(key):
                    row[key] = detail[key]
            if detail.get("recommended_range"):
                row["recommended_range"] = detail["recommended_range"]
            rows.append(row)
        refused = next((r for r in reads if r.status == NOT_PERMITTED), None)
        if refused:
            return refused.result()
        unit = next((r.unit for r in reads if r.unit), "")
        if all(r.is_total for r in reads):
            stat = "total"
        head = {"quantity": quantity, "statistic": stat, "unit": unit, "sides": rows}
        without = [r for r in reads if r.value is None]
        if without:
            return {
                "status": without[0].status,
                **head,
                "note": "NO COMPARISON IS POSSIBLE: "
                + "; ".join(f"{r.place} has no figure ({r.status})" for r in without),
            }
        apart = {r.unit for r in reads if r.unit}
        if any(_to_unit(u, unit) is None for u in apart):
            return {
                "status": NOTHING_MATCHED,
                **head,
                "unit": "",
                "note": "NO COMPARISON IS POSSIBLE: the sides are measured in different units, "
                + "; ".join(f"{r.place} in {r.unit or 'no stated unit'}" for r in reads),
            }
        same_place = len({r.place for r in reads}) == 1

        def _name(i: int) -> str:
            row = rows[i]
            if not same_place:
                return row["place"]
            return f"{row.get('from', '')} to {row.get('to', '')}".strip()

        figures, of_what = [float(r.value or 0.0) for r in reads], "difference"
        unlike = (
            stat == "total"
            and len(hours) == len(reads)
            and min(hours) > 0
            and max(hours) > 1.05 * min(hours)
        )
        if unlike:
            # 16,199 kWh against 8,524 was called a rise of 90 %. The week before held readings
            # for half its days, and a day used as much in both (BUG-1880).
            per, span = ("day", 24.0) if min(hours) >= 24 else ("hour", 1.0)
            figures = [f / (h / span) for f, h in zip(figures, hours)]
            of_what = f"difference_per_{per}"
            for row, figure in zip(rows, figures):
                row.pop("total_per_day", None)
                row[f"total_per_{per}_with_readings"] = _figure(figure)
            held = " and ".join(f"{h / span:.1f}" for h in hours)
            head["do_not_compare_the_totals"] = (
                f"the sides hold readings for {held} {per}s. Compare the totals per {per}, and "
                f"say why: a period is shorter, or part of it has no readings"
            )
        order = sorted(range(len(reads)), key=lambda i: -figures[i])
        top, low = order[0], order[-1]
        gap = figures[top] - figures[low]
        result = {
            "status": OK,
            **head,
            "highest": _name(top),
            "lowest": _name(low),
            of_what: _figure(gap),
            "_series": sorted({s for r in reads for s in (r.detail or {}).get("_series", [])}),
        }
        if stat == "total" and figures[low] > 0:
            result["the_highest_is_more_by"] = f"{100 * gap / figures[low]:.1f}%"
        if gap == 0:
            result["note"] = "the figures are equal"
        return result

    async def compare_with_usual(
        self, place: str, quantity: str, start: str = "", end: str = ""
    ) -> Dict[str, Any]:
        """A period's average beside the same hours of the weeks before (``judgement``)."""
        if start or end:
            window = self._window(start, end)
            if isinstance(window, dict):
                return window
        else:
            now = self._now()
            window = (now - timedelta(hours=1), now)
        not_over = window[0] < self._now() < window[1]
        if not_over:
            # The afternoon so far is set beside the same part of the earlier afternoons.
            window = (window[0], self._now())
        read = await self._measure(place, quantity, window, "average")
        as_of = ""
        if read.status == NO_ROWS and self._now() - window[0] <= timedelta(hours=2):
            # "Is the boiler running hotter than normal?" was told that there is no reading: the
            # newest one was six hours old.
            newest = await self._measure(place, quantity, None)
            if newest.status == OK and (newest.detail or {}).get("time"):
                as_of = str(newest.detail["time"])
                last = self._to_utc(as_of)
                window, not_over = (last - timedelta(hours=1), last), False
                read = await self._measure(place, quantity, window, "average")
        if read.status != OK or read.value is None:
            return read.result()
        [read] = await self.by_the_meters([place], [window], quantity, "average", [read])
        by_meter = (read.detail or {}).get("read_as") == BY_THE_METERS
        zone = ZoneInfo(self.tz)
        # "1,820 kWh on Christmas Day." "Is that normal for a Friday?" was answered in kW.
        in_amounts = (
            not read.is_total
            and read.used is not None
            and read.used.covered >= 0.9
            and metered.wants_the_amount(quantity)
            and window[1] - window[0] >= timedelta(hours=20)
        )
        value, unit = (
            (read.used.amount, read.used.unit) if in_amounts else (read.value, read.unit or "")
        )
        # "The building had 1.23 people this week" was the average of its rooms (BUG-2404).
        of_all = _rooms_read(read) if "total_people" in (read.detail or {}) else 0
        value = float(value) * (of_all or 1)
        summed = read.is_total or in_amounts
        shown = "total" if summed else "average"

        def _clock(utc: datetime) -> datetime:
            return utc.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)

        def _store(local: datetime) -> datetime:
            return local.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)

        # Moved on the building's clock and not in UTC: nine o'clock stays nine o'clock across a
        # change to summer time.
        begins, ends = _clock(window[0]), _clock(window[1])
        rows: List[Dict[str, Any]] = []
        in_part = other_rooms = 0
        rooms_now = _rooms_read(read)
        # A week in which the building was shut says nothing about a usual one: Christmas Eve was
        # one of the three Thursdays that New Year's night was set beside (1 January 2027).
        first = min(a for a, _b in judgement.earlier(begins, ends, judgement.TURNS_BACK - 1))
        shut = [
            c
            for c in await closures.between(
                self, f"{first:%Y-%m-%d %H:%M}", f"{ends:%Y-%m-%d %H:%M}"
            )
            if c["_whole"]
        ]

        def _closed(a: datetime, b: datetime) -> bool:
            return any(
                c["from"] < f"{b:%Y-%m-%d %H:%M}" and c["to"] > f"{a:%Y-%m-%d %H:%M}" for c in shut
            )

        in_closure: List[str] = []
        for turn in range(judgement.TURNS_BACK):
            spans = []
            for a, b in judgement.earlier(begins, ends, turn):
                if _closed(a, b):
                    in_closure.append(f"{a:%Y-%m-%d}")
                else:
                    spans.append((a, b))
            weeks = await asyncio.gather(
                *(
                    self._measure(place, quantity, (_store(a), _store(b)), "average")
                    for a, b in spans
                )
            )
            if by_meter:
                then = [(_store(a), _store(b)) for a, b in spans]
                weeks = await self.by_the_meters(
                    [place] * len(then), then, quantity, "average", weeks, always=True
                )
            for (a, b), before in zip(spans, weeks):
                if summed and read.used and before.used:
                    if abs(before.used.covered - read.used.covered) > 0.05:
                        in_part += 1  # half a day's readings make half a day's total
                        continue
                if in_amounts and before.used is None:
                    continue
                if before.status == OK and 2 * _rooms_read(before) < rooms_now:
                    # 132 rooms today beside the three that were read last week: the difference
                    # is that of the rooms (BUG-2389).
                    other_rooms += 1
                    continue
                if before.status == OK and before.value is not None:
                    rows.append(
                        {
                            "from": a.strftime("%Y-%m-%d %H:%M"),
                            "to": (b + timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M"),
                            shown: _figure(
                                before.used.amount
                                if in_amounts
                                else float(before.value) * (of_all or 1)
                            ),
                        }
                    )
            if len(rows) >= judgement.FEWEST_PERIODS:
                break
        stands = {
            k: _figure(v) if isinstance(v, float) else v
            for k, v in judgement.against(value, [r[shown] for r in rows]).items()
        }
        basis = judgement.basis_in_words(begins, ends, len(rows))
        if turn and rows:
            basis += (
                f", between {rows[-1]['from'][:10]} and {rows[0]['to'][:10]}: the weeks left out "
                + (
                    "were in a closure or hold too few readings"
                    if in_closure
                    else "hold too few readings"
                )
            )
        said = judgement.in_words(value, str(unit), stands, basis)
        result = {
            # Nothing earlier to set it beside is no reading in the window, and an answer that
            # says so was refused as one that had found nothing.
            "status": OK if len(rows) >= judgement.FEWEST_PERIODS else NO_ROWS,
            **({"is_it_usual": said} if said else {}),
            **(
                {"newest_reading_is_of": f"{as_of}: this is the hour up to it, and not now"}
                if as_of
                else {}
            ),
            "place": read.place,
            "quantity": quantity,
            "unit": unit,
            "from": self._to_local(window[0]),
            "to": self._to_local(window[1] + timedelta(seconds=1)),
            shown: _figure(value),
            **({"read_as": BY_THE_METERS} if by_meter else {}),
            **({"the_figures_are": _PEOPLE_AT_ONCE.format(n=of_all)} if of_all else {}),
            "usual_is_read_from": basis,
            **stands,
            "earlier_periods": rows,
            **(
                {"so_far": "the period is not over; all are read up to this time"}
                if not_over
                else {}
            ),
            **({"earlier_periods_left_out": f"{in_part}, read only in part"} if in_part else {}),
            **({"left_out_because_the_building_was_closed": in_closure} if in_closure else {}),
            **(
                {
                    "this_period_is_in_a_closure": "the building is closed in the period asked "
                    "about, and the usual figure is of weeks in which it was open: say so, it "
                    "explains a difference"
                }
                if _closed(begins, ends)
                else {}
            ),
            **(
                {
                    "not_compared_with": f"{other_rooms} earlier periods, in which fewer than half "
                    f"of these {rooms_now} rooms were read: their average is of other rooms"
                }
                if other_rooms
                else {}
            ),
            **few_rooms_speak(read, float(value)),
            "_series": (read.detail or {}).get("_series", []),
        }
        held = (read.detail or {}).get("recommended_range")
        return {**result, "recommended_range": held} if held else result

    async def rank_places(
        self,
        quantity: str,
        order: str = "highest first",
        statistic: str = "",
        floor: str = "",
        start: str = "",
        end: str = "",
        top: Any = 5,
        of: str = "rooms",
        above: Optional[float] = None,
        kind: str = "",
    ) -> Dict[str, Any]:
        """Rooms, or floors, in order of a quantity, over a period or now."""
        if _ONLY_A_FLOOR_RE.match(str(kind or "")):
            floor, kind = floor or kind, ""
        if above not in (None, 0, "0") and not kind:
            # "Which rooms are the worst?" after "how often do we go over 1,000?": they are in
            # order of the hours they were past it, where the limit itself is read.
            got = await self.read_period(floor or "the building", quantity, start, end, above)
            if got.get("status") == OK:
                got["in_order_of"] = f"the share of the time a room was above {above}, most first"
            return got
        if of and not _RANKED_RE.match(str(of)):
            # "Noise" or "the building" was given here. Rooms are what it ranks, and a question
            # of which floor is ranked by floor below, whatever stands here.
            of = "rooms"
        book = await self._map()
        rooms = book.rooms_on(None)
        within = "the building"
        if floor:
            by_room = _ANY_NAME_RE.search(str(floor))
            of_a_room = book.resolve(by_room.group(1)).main if by_room else None
            if of_a_room and of_a_room.kind in ("room", "zone") and of_a_room.floor is not None:
                floor = f"floor {of_a_room.floor}"  # "the floor of Room 3.08"
            number = cat.floor_number(str(floor))
            if number is None and re.fullmatch(r"-?\d+", str(floor).strip()):
                number = int(floor)
            if number is None:
                return {"status": BAD_ARGUMENTS, "error": f"'{floor}' does not name a floor"}
            rooms = book.rooms_on(number)
            within = f"floor {number}"
            if not rooms:
                return {"status": NOT_FOUND, "note": f"the building model has no rooms on {within}"}
        said_so = kind and not _guessed_an_office(kind, self.question)
        if not said_so:
            kind = suitable.kind_ranked(self.in_full or self.question)
            if kind and not suitable.of_kind(rooms, kind):
                kind = ""  # not what this building calls its rooms: rank them all
        if kind:
            of_kind = suitable.of_kind(rooms, kind)
            if of_kind is None:
                listed = await self._rooms_listed_as(kind)
                of_kind = [r for r in rooms if r.iri in listed]
            if not of_kind:
                note = f"no room in {within} is recorded as '{kind}'"
                return {"status": NOTHING_MATCHED, "within": within, "note": note}
            if len(of_kind) < len(rooms):
                of, within = "rooms", f"the {len(of_kind)} rooms in {within} of the kind '{kind}'"
            rooms = of_kind
        window = None
        if not (start or end):
            # "Which rooms had the most people in today?" was ranked by who was in this minute.
            from orchestrator.services.agent import why_so

            here = datetime.fromisoformat(self._to_local(self._now())[:16])
            named = why_so.period_of(self.question or "", here)
            start, end = named.get("start", ""), named.get("end", "")
            if named and _STATISTICS.get(str(statistic or "").lower()) == "latest":
                statistic = ""
        if start or end:
            window = self._window(start, end)
            if isinstance(window, dict):
                return window
        stat = _STATISTICS.get(str(statistic or "").lower(), "average" if window else "latest")
        if str(statistic or "").lower() == _HOW_MANY_READ:
            if window is None:
                return {"status": BAD_ARGUMENTS, "error": "readings are counted from start to end"}
            stat = _HOW_MANY_READ
        if str(statistic or "").lower() == _SWING:
            stat = _SWING
            if window is None:
                window = (self._now() - timedelta(hours=24), self._now())
        # "Which rooms are hardly ever used?" was answered from who was in at 5 in the morning.
        only_now = window is None and stat != "latest"
        if window is None:
            stat = "latest"
        specs = await self._specs(quantity)
        lowest = str(order).lower().startswith("low")
        asked = f"{self.question} {self.in_full}"
        if window and stat in ("highest", "lowest") and not _ASKS_A_PEAK_RE.search(asked):
            if self._adds_up(book, specs):
                # "Which floor uses the most?" was answered with the highest half hour of each,
                # 6.48 kWh, as what the floor had used in a week: 2,811.
                stat = "average"
        if not floor and _ASKS_WHICH_FLOOR_RE.search(self.in_full or self.question or ""):
            # "Which floor was coldest?" was answered with the floor of the coldest room, the
            # fourth of six.
            of = "floors"
        if (
            re.match(r"\s*(?:floor|level|store?y)", str(of or ""), re.I)
            and not floor
            and stat != _SWING
        ):
            return await self._rank_floors(book, quantity, window, stat, lowest)
        got = await self._figures_by_room(book, rooms, specs, window, stat)
        if isinstance(got, dict):
            return got
        if got.unit == full.PEOPLE and stat == "average" and not lowest:
            if _HAD_THE_MOST_PEOPLE_RE.search(asked):
                # "3.18 people" was the most any room had had in it on a day (BUG-2359).
                stat = "highest"
                got.rows = [(r, got.ends[r.iri][1], n) for r, _v, n in got.rows]
        rows, missing, unit, stores, faulty = (
            got.rows, got.missing, got.unit, got.stores, got.faulty,
        )  # fmt: skip
        if not rows and not missing and not (floor or kind) and book.measuring(specs, "floor"):
            # Metered on each floor and in no room.
            return await self._rank_floors(book, quantity, window, stat, lowest)
        if not rows:
            status = NO_ROWS if missing else NOTHING_MATCHED
            note = (
                f"{len(missing)} rooms on {within} have a sensor for {quantity}, none with readings"
                if missing
                else f"no room in {within} has a sensor for {quantity}"
            )
            return {"status": status, "quantity": quantity, "within": within, "note": note}
        kept_for_machines = 0
        if got.unit == full.PEOPLE and lowest and not kind:
            # "Which areas are the least crowded?" began with a plant room and a server room.
            to_be_in = [r for r in rows if not suitable.not_for_people(r[0])]
            if to_be_in:
                kept_for_machines, rows = len(rows) - len(to_be_in), to_be_in
        rows.sort(key=lambda r: (r[1] if lowest else -r[1], r[0].said))
        try:
            keep = max(1, min(int(top), 25))
        except (TypeError, ValueError):
            keep = 5
        # Rooms level with the last one shown are shown too: a cut through a tie picks a winner
        # by name.
        edge = _figure(rows[min(keep, len(rows)) - 1][1])
        shown = [r for i, r in enumerate(rows) if i < keep or (i < 25 and _figure(r[1]) == edge)]
        result: Dict[str, Any] = {
            "status": OK,
            "quantity": quantity,
            "statistic": stat,
            "unit": unit,
            "within": within,
            "order": "lowest first" if lowest else "highest first",
            "rooms": [
                {"rank": i + 1, "room": r.said, "name": r.label or r.said, "floor": r.floor,
                 "value": _figure(v)}
                for i, (r, v, _) in enumerate(shown)
            ],
            "rooms_compared": len(rows),
            "rooms_with_a_sensor_and_no_reading": len(missing),
            "_series": stores,
        }  # fmt: skip
        if kept_for_machines:
            result["left_out"] = (
                f"{kept_for_machines} rooms nobody works or sits in: plant, stores, toilets and "
                "ways through"
            )
        if self.making:
            result["_every_row"] = [
                {"room": r.said, "floor": r.floor, "value": _figure(v), "unit": unit}
                for r, v, _ in rows
            ]
        if unit == full.PEOPLE and window and stat == "highest":
            result["value_is"] = "the most people in the room at any one time, and not an average"
        if unit == full.PEOPLE and window and stat == "average":
            for row, (room, _v, _n) in zip(result["rooms"], shown):
                row["most_at_one_time"] = _figure(got.ends[room.iri][1])
            result["value_is"] = (
                "the average through all the hours of the period, nights and closed days among "
                "them: say it is that, and give most_at_one_time beside it"
            )
        if only_now:
            result["these_are"] = (
                f"the newest reading of each room, since no start and end were given: they say "
                f"nothing of the {statistic} over any time. For that give start and end"
            )
        if stat not in (_HOW_MANY_READ, _SWING):
            result.update(_none_stands_out([r[1] for r in rows], unit, "rooms"))
        if len(rows) > 1 and stat != _HOW_MANY_READ:
            result["average_of_all_these_rooms"] = _figure(statistics.fmean(r[1] for r in rows))
        if len(rows) > len(shown):
            # "Noise across the building ranges from 42.6 to 42.8 dB" was read off the five
            # quietest rooms of 233.
            last, end = rows[-1][0], rows[-1][1]
            result["rooms_are"] = (
                f"only the {len(shown)} {'lowest' if lowest else 'highest'} of {len(rows)}; the "
                f"others go {'up' if lowest else 'down'} to {_figure(end)} {unit or ''}".rstrip()
                + f" ({last.said})"
            )
        if stat == _HOW_MANY_READ:
            most = max(v for _, v, _ in rows)
            result.update(
                unit="readings",
                readings_are_of=quantity,
                fewest_of_any_room=_figure(min(v for _, v, _ in rows)),
                rooms_with_as_many_as_the_first=sum(v == rows[0][1] for _, v, _ in rows),
                note=f"the most any room has is {most:g}; one with as many has the fullest record",
            )
            result["from"] = self._to_local(window[0])
            result["to"] = self._to_local(window[1] + timedelta(seconds=1))
            return result
        if stat == _SWING:
            result["statistic"] = "swing: each room's highest less its lowest reading in the period"
            for row, (room, _v, _n) in zip(result["rooms"], shown):
                low, high, _count = got.ends[room.iri]
                row.update(lowest=_figure(low), highest=_figure(high))
            result["from"] = self._to_local(window[0])
            result["to"] = self._to_local(window[1] + timedelta(seconds=1))
            return result
        ends = {"first": shown[0][1], "last_shown": shown[-1][1]}
        held = (judgement.recommended(str(getattr(s, "name", "")), unit, ends) for s in specs)
        limits = next((h for h in held if h), None)
        machines = [r.said for r, _v, _n in shown if suitable.for_machines(r)]
        if limits and len(machines) < len(shown):
            result["recommended_range"] = limits
            if machines:
                result["recommended_range_is_not_for"] = f"{', '.join(machines)}: kept for machines"
        if unit == full.PEOPLE and stat in ("latest", "average"):
            await self._add_how_full_each(result, rows)
        if faulty:
            result["readings_left_out"] = _LEFT_OUT_ROOMS + ", ".join(faulty[:15])
        if got.other_unit:
            result["not_in_these_figures"] = got.in_another_unit()
        if unit == full.PEOPLE and window and stat == "highest":
            nobody = [r.said for r, v, _ in rows if not v]
            result["rooms_where_nobody_was_counted"] = {
                "how_many": len(nobody),
                "of": len(rows),
                **({"rooms": sorted(nobody)[:60]} if nobody else {}),
            }
        if window:
            result["from"] = self._to_local(window[0])
            result["to"] = self._to_local(window[1] + timedelta(seconds=1))
            edge_of = {"highest": got.peak, "lowest": got.trough}.get(stat)
            if edge_of and edge_of[1] is shown[0][0]:
                first = await self._single_reading(edge_of, window)
                if first.get("at"):
                    result["rooms"][0]["at"] = first["at"]
            if stat == "average" and unit != full.PEOPLE and not self._adds_up(book, specs):
                # "Which room had the highest CO2, and what was it?" was told the highest average,
                # 567 ppm, of a room that had been at 1,372, and not that it was an average.
                end = "lowest" if lowest else "highest"
                single = await self._single_reading(got.trough if lowest else got.peak, window)
                if single:
                    result[f"{end}_single_reading"] = single
                    result["value_is"] = (
                        f"each room's average over the period: say it is an average, and give the "
                        f"{end}_single_reading beside it, with its room"
                    )
        return result

    def _adds_up(self, book: cat.Catalogue, specs: Sequence[Any]) -> bool:
        """Whether what is asked for is an amount, or a rate of one: energy, water, power, flow."""
        return any(
            metered.kind_of(self._unit(p, specs))
            for p in book.points.values()
            if any(s.matches(p.classes, p.text) for s in specs)
        )

    async def _on_one_footing(
        self,
        places: Sequence[Any],
        windows: Sequence[Optional[Tuple[datetime, datetime]]],
        quantity: str,
        stat: str,
        reads: Sequence[_Read],
    ) -> List[_Read]:
        """Floors that are set beside each other, all read as their rooms when one of them is.

        Two floors have a sensor of the floor itself and four have only their rooms'. The highest
        of 52 rooms was set beside one sensor's, and the floor whose every room was over 1,075 ppm
        came last (BUG-2352).
        """
        reads = list(reads)
        have = [i for i, r in enumerate(reads) if r.value is not None]
        own = [
            i for i in have if "one sensor each" not in str((reads[i].detail or {}).get("read_as"))
        ]
        if not own or len(own) == len(have) or any(metered.kind_of(reads[i].unit) for i in have):
            return reads
        specs = await self._specs(quantity)
        again: Dict[int, _Read] = {}
        for i in own:
            match = places[i]
            if isinstance(match, cat.Match):
                book = await self._map()
            else:
                book, match, _stop = await self._place(match)
            if match is None or match.main is None or match.main.kind != "floor":
                return reads
            rooms = self._rooms_of(book, match)
            if not rooms:
                return reads
            again[i] = await self._measure_rooms(
                book, match, rooms, quantity, specs, windows[i], stat, None, None
            )
            if again[i].value is None:
                return reads  # they cannot be made alike, and each says what it is read from
        return [again.get(i, r) for i, r in enumerate(reads)]

    async def _rank_floors(
        self,
        book: cat.Catalogue,
        quantity: str,
        window: Optional[Tuple[datetime, datetime]],
        stat: str,
        lowest: bool,
    ) -> Dict[str, Any]:
        """Every floor in order of a quantity: its own sensor's figure, or that of its rooms."""
        floors = book.floors()
        reads = await asyncio.gather(
            *(
                self._measure_at(book, cat.Match(cat.FOUND, f.said, [f]), quantity, window, stat)
                for f in floors
            )
        )
        refused = next((r for r in reads if r.status == NOT_PERMITTED), None)
        if refused:
            return refused.result()
        reads = await self._on_one_footing(
            [cat.Match(cat.FOUND, f.said, [f]) for f in floors],
            [window] * len(floors), quantity, stat, reads,
        )  # fmt: skip
        reads = await self.by_the_meters(
            [cat.Match(cat.FOUND, f.said, [f]) for f in floors],
            [window] * len(floors), quantity, stat, reads,
        )  # fmt: skip
        have = [r for r in reads if r.value is not None]
        if not have:
            why = NO_ROWS if any(r.status == NO_ROWS for r in reads) else NOTHING_MATCHED
            return {
                "status": why,
                "quantity": quantity,
                "within": "the building",
                "note": f"no floor has a figure for {quantity} then",
            }
        have = [_in_the_unit_of(have[:1], r) for r in have]
        unit = have[0].unit
        have = [r for r in have if r.unit == unit]
        added_up = unit == full.PEOPLE and all("total_people" in (r.detail or {}) for r in have)
        if added_up:
            if stat == "highest" and window:
                # Ranked by the most any one room had, three floors of a closed building were
                # level at one person each (BUG-2385).
                return await self._rank_floors(book, quantity, window, "average", lowest)
            have = [replace(r, value=float((r.detail or {})["total_people"])) for r in have]
        have.sort(key=lambda r: (r.value if lowest else -(r.value or 0.0), r.place))
        result: Dict[str, Any] = {
            "status": OK,
            "quantity": quantity,
            "statistic": "total" if all(r.is_total for r in have) else stat,
            "unit": unit,
            **({"value_is": _PEOPLE_ON_A_FLOOR} if added_up else _what_the_end_is(stat, have)),
            **_none_stands_out([float(r.value or 0.0) for r in have], unit, "floors"),
            "order": "lowest first" if lowest else "highest first",
            "floors": [
                {
                    "rank": i + 1,
                    "floor": r.place,
                    "value": _figure(float(r.value or 0.0)),
                    "read_from": (r.detail or {}).get("read_as")
                    or (r.detail or {}).get("sensor")
                    or "its own sensor",
                    **{
                        k: (r.detail or {})[k]
                        for k in ("total_covers", "total_per_day_with_readings")
                        if r.is_total and k in (r.detail or {})
                    },
                    **_most_rooms_unread(r),
                }
                for i, r in enumerate(have)
            ],
            "_series": sorted({s for r in have for s in (r.detail or {}).get("_series", [])}),
        }
        if any(_most_rooms_unread(r) for r in have):
            result["say_this_too"] = (
                "most rooms with a sensor for it held no reading then, so a floor's figure is that "
                "of the few rooms in 'read_from' and may not be the floor's: say from how many"
            )
        if len(have) < len(floors):
            result["floors_without_a_figure"] = [r.place for r in reads if r not in have]
        self._for_their_size(result, floors)
        if window and result["statistic"] == "total":
            asked = f"{self.question} {self.in_full}"
            result.update(
                await metered.priced_each(
                    result["floors"], unit, asked, window, self.tz, self._sparql
                )
            )
        if unit == full.PEOPLE and stat in ("latest", "average"):
            await self._add_how_full_floors(result, book, floors, quantity, window, stat)
        if window:
            result["from"] = self._to_local(window[0])
            result["to"] = self._to_local(window[1] + timedelta(seconds=1))
        return result

    def _for_their_size(self, result: Dict[str, Any], floors: Sequence[cat.Place]) -> None:
        """Each floor's amount for each square metre, when the plans give every floor's area.

        "Which floor is the least efficient for its size?" was answered with the floor that uses
        the most, with the drawn area of every floor at hand.
        """
        if metered.kind_of(result.get("unit")) not in (*metered.AMOUNTS, *metered.RATES):
            return
        try:
            from orchestrator.services.building_metrics import _default_area_provider

            drawn = {f: a for f, a, _n in _default_area_provider(self.building_id) if a}
        except Exception as exc:  # a building without plans has floors without an area
            logger.debug(f"[agent.toolbox] no floor areas: {type(exc).__name__}: {exc}")
            return
        number = {f.said: f.floor for f in floors}
        rows = result["floors"]
        if not all(drawn.get(number.get(r["floor"])) for r in rows):
            return
        for row in rows:
            area = float(drawn[number[row["floor"]]])
            row["area_m2"] = round(area)
            row["for_each_m2"] = float(f"{float(row['value']) / area:.3g}")
        order = sorted(rows, key=lambda r: -r["for_each_m2"])
        result["most_for_its_size_first"] = [r["floor"] for r in order]
        if len(order) > 1:
            # "Floor 5 is the least efficient, 5.1 kWh per m2, the highest": it was the lowest.
            # An order alone was read from the wrong end, so the two ends are said, and said first.
            unit, most, least = result.get("unit"), order[0], order[-1]
            said = (
                f"for each m2, {most['floor']} uses the MOST ({most['for_each_m2']} {unit}: the "
                f"least efficient for its size) and {least['floor']} the LEAST "
                f"({least['for_each_m2']} {unit}: the most efficient)"
            )
            rest = dict(result)
            result.clear()
            result.update({"status": rest.pop("status", OK), "for_their_size": said, **rest})

    async def read_over_time(
        self, place: str, quantity: str, start: str, end: str, every: str = "day"
    ) -> Dict[str, Any]:
        """One average an hour or a day, with the highest, the lowest and the change."""
        read = await self._over_time(place, quantity, start, end, every)
        if read.get("status") == OK and str(read.get("unit")) in _KILOWATTS and read.get("slices"):
            return await self._course_by_the_meters(read, place, start, end, every)
        return read

    async def _over_time(
        self,
        place: str,
        quantity: str,
        start: str,
        end: str,
        every: str = "day",
        as_power: bool = False,
    ) -> Dict[str, Any]:
        """``read_over_time`` of the sensors named; ``as_power`` gives a meter's amounts an hour."""
        window = self._window(start, end)
        if isinstance(window, dict):
            return window
        seconds = 3600 if str(every).lower().startswith("hour") else 86400
        if window[1] - window[0] > timedelta(days=2) and _WHICH_DAY_RE.search(self.question or ""):
            # Hour by hour, the coldest hour's 28.5 F was given as the average of its day (BUG-2349).
            seconds, every = 86400, "day"
        if seconds == 86400 and window[1] - window[0] > timedelta(days=2):
            # "The last week", asked at 07:35, was cut from 07:35 to 07:35 under the names of the
            # days: Saturday had Sunday's night in it, and the coldest day came out the warmest.
            window = (self._to_utc(self._local_stamp(window[0], "%Y-%m-%d")), window[1])
        if len(self._slice_starts(window, seconds)) <= 2:
            # One hour, or part of one day: there is no course to give, and "the maximum" was
            # answered with the only slice's average (BUG-2212).
            return await self.read_period(place=place, quantity=quantity, start=start, end=end)
        book, match, stop = await self._place(place)
        if stop:
            return stop
        specs = await self._specs(quantity)
        chosen = book.choose(match, specs)
        parts = "rooms"
        if chosen:
            points = [c.point for c in chosen][:3]
        else:
            points = []
            for room in self._rooms_of(book, match):
                picks = book.choose(cat.Match(cat.FOUND, room.said, [room]), specs)
                if picks:
                    points.append(picks[0].point)
        if not points:
            chosen = book.choose_attached(match, specs)
            points = [c.point for c in chosen][:3]
        kind = match.main.kind if match.main else ""
        # As for one figure (``_measure_at``): by the words where the modality map has no sensor.
        # A building whose floors give a power "has no sensor for electricity" and, a question
        # before, had one that sent nothing that day.
        said = [_Words(quantity, tuple(re.findall(r"[a-z0-9.]{2,}", str(quantity).lower())))]
        for named in (specs, said):
            if points or kind not in ("equipment", "building", "floor"):
                break
            if named is said:
                chosen = book.choose(match, said) or book.choose_attached(match, said)
                chosen = _without_a_loop(chosen, kind, str(quantity))
                points = [c.point for c in chosen][:3]
            if not points and kind == "building":
                for f in book.floors():
                    at = cat.Match(cat.FOUND, f.said, [f])
                    picks = book.choose(at, named) or book.choose_attached(at, named)
                    points += [picks[0].point] if picks else []
                parts = "floors" if points else parts
        only = book.measuring(specs) if not points and kind == "building" else []
        if len(only) == 1 and only[0].kind == "equipment":
            # As for one figure: the voltage of the building is that of its one meter.
            got = await self._over_time(only[0].said, quantity, start, end, every, as_power)
            if got.get("status") == OK:
                got["note"] = f"measured at the {only[0].said} only"
            return got
        if not points:
            return await self._absent(book, match, quantity)
        age = max(0.0, (self._now() - window[0]).total_seconds() / 60.0)
        refused = await self._refused_by_policy(points, age, seconds)
        if refused and seconds < refused.get("one_value_each_s", 0) <= 86400:
            self._given_coarser = access_said.span_said(refused["one_value_each_s"])
            return await self._over_time(place, quantity, start, end, "day", as_power)
        if refused:
            return refused
        begins = self._slice_starts(window, seconds)
        (found, failed), wrong = await asyncio.gather(
            self._sliced(points, window, seconds, begins), self._reader.left_out(points, *window)
        )
        until = min(window[1], self._now())
        in_all = sum(1 for b in begins[:-1] if b < until)
        most = max((len(b) for b in found.values()), default=0)
        if chosen and kind == "building" and most < in_all:
            # Five days of six "without a reading", with the floors' meters holding all six.
            floors = self._meters_of_the_floors(book, specs)
            if metered.kind_of(self._unit(points[0], specs)) and floors:
                if not await self._refused_by_policy(floors, age, seconds):
                    theirs, _ = await self._sliced(floors, window, seconds, begins)
                    if max((len(b) for b in theirs.values()), default=0) > most:
                        points, found, chosen, parts = floors, theirs, [], "floors"
                        wrong = await self._reader.left_out(points, *window)
        # "The average, lowest and highest for each day" took a call a day, and then failed.
        ends_of = {b.index: b for b in found.get(points[0].uuid) or []} if len(points) == 1 else {}
        unit = self._unit(points[0], specs)
        if not found:
            if failed:
                return {"status": FAILED, "error": next(iter(failed.values()))}
            when = "in this period"
            read = await self._empty(match, quantity, unit, points, failed, when, window)
            return read.result()
        # A day of a meter is what it counted that day, and the floors of a building add up.
        kind = metered.kind_of(unit)
        counted = kind in metered.AMOUNTS
        if counted:
            counted = await self._as_amounts(points, found, window, seconds, begins)
        # The daily use of a building that has a power meter is its kilowatt hours, and was given
        # as the average kilowatts of each day.
        until = min(window[1] + timedelta(seconds=1), self._now())
        worth: Dict[str, float] = {}
        if kind in metered.RATES and seconds > 3600 and metered.wants_the_amount(quantity):
            amount_unit = ""
            for uuid, buckets in found.items():
                each_s = min(
                    (min(begins[b.index + 1], until) - max(begins[b.index], window[0]))
                    / timedelta(seconds=1)
                    / b.n
                    for b in buckets
                )
                one = metered.one_reading(unit, each_s) if each_s > 0 else None
                if one and each_s <= metered.LONGEST_SPACING_H * 3600:
                    worth[uuid], amount_unit = one
            counted = len(worth) == len(found)
            unit = amount_unit if counted else unit

        as_power = as_power and bool(counted) and unit.lower() == "kwh"

        def _slice(b: Any, uuid: str) -> float:
            amount = b.mean * b.n * worth.get(uuid, 1.0) if counted else b.mean
            if as_power:
                long = min(begins[b.index + 1], until) - max(begins[b.index], window[0])
                amount /= max(long / timedelta(hours=1), 1 / 60)
            return amount

        shown = "total" if counted and not as_power else "average"
        unit = "kW" if as_power else unit
        if chosen:
            using = next(p for p in points if p.uuid in found)
            series = {b.index: (_slice(b, using.uuid), b.n) for b in found[using.uuid]}
            basis = using.label or using.local
            stores = [using.store]
        else:
            by_index: Dict[int, List[float]] = {}
            for uuid, buckets in found.items():
                for b in buckets:
                    by_index.setdefault(b.index, []).append(_slice(b, uuid))
            joined = sum if kind and parts == "floors" else statistics.fmean
            series = {i: (joined(v), len(v)) for i, v in by_index.items()}
            how = "sum" if joined is sum else "average"
            basis = f"the {how} of {len(found)} {parts}, one sensor each"
            stores = sorted({p.store for p in points if p.uuid in found})
        shape = "%Y-%m-%d %H:%M" if seconds == 3600 else "%a %Y-%m-%d"
        read: Counter = Counter()
        for uuid in [using.uuid] if chosen else list(found):
            read.update({b.index: b.n for b in found[uuid]})
        # A day with half its readings has half its total: today is always "the lowest day".
        in_part = {i for i in series if counted and read[i] < 0.9 * max(read.values())}
        ends_at = (min(series), max(series))
        if not counted and seconds > 3600 and len(series) > 3:
            # So has its average: with no evening read, the coldest day of a week was its warmest.
            usually = statistics.median(read[i] for i in series if i not in ends_at)
            in_part = {i for i in ends_at if read[i] < 0.8 * usually}
        # A period asked for "until midnight" ends a moment before it.
        last = sum(1 for b in begins[:-1] if b < until) - 1

        def _why(i: int) -> str:
            # "Not all of its readings are there" was told of today as sensors that had stopped.
            if i != last or begins[i + 1] <= until:
                return "not all of its readings are there"
            slot = "hour" if seconds == 3600 else "day"
            over = self._now() >= begins[i + 1]
            why = "the period asked for ends there" if over else f"the {slot} is not over"
            return f"only up to {self._local_stamp(until, '%H:%M')}: {why}"

        rows = [
            {
                "when": self._local_stamp(begins[i], shape),
                shown: _figure(mean),
                **(
                    {"lowest": _figure(ends_of[i].low), "highest": _figure(ends_of[i].high)}
                    if i in ends_of and ends_of[i].low is not None and not counted
                    else {}
                ),
                "readings" if chosen else parts: n,
                **({"in_part": _why(i)} if i in in_part else {}),
            }
            for i, (mean, n) in sorted(series.items())
        ]
        whole = [r for r in rows if "in_part" not in r] or rows
        on_days: Dict[str, Any] = {}
        if seconds > 3600:
            asked = f"{self.question or ''} {self.in_full or ''}"
            whole, on_days = await open_days.only(self, asked, whole)
        if on_days:
            # A closed day left in the list was still picked from it, whatever the lowest said.
            rows = [r for r in rows if r in whole or "in_part" in r]
        ranked = sorted(whole, key=lambda r: r[shown])
        third = max(1, len(whole) // 3)
        early = statistics.fmean(r[shown] for r in whole[:third])
        late = statistics.fmean(r[shown] for r in whole[-third:])
        noted: Dict[str, Any] = {}
        possible = sum(1 for b in begins[:-1] if b < min(window[1], self._now()))
        empty = [i for i in range(possible) if i not in series]
        if empty:
            # "Are there any gaps?" had no field to be answered from: a day nobody read was only
            # a line that was not there.
            spans: List[List[int]] = []
            for i in empty:
                if spans and i == spans[-1][1] + 1:
                    spans[-1][1] = i
                else:
                    spans.append([i, i])

            def _at(i: int) -> str:
                return self._local_stamp(begins[i], shape)

            slot = "hours" if seconds == 3600 else "days"
            noted[f"{slot}_without_a_reading"] = {
                "count": len(empty),
                "of": possible,
                "when": [_at(a) if a == b else f"{_at(a)} to {_at(b)}" for a, b in spans[:12]],
            }
        noted.update(on_days)
        if in_part and len(whole) < len(rows):
            noted["left_out_of_highest_lowest_and_change"] = [
                r["when"] for r in rows if "in_part" in r
            ][:10]
        if wrong:
            noted["readings_left_out"] = _left_out(wrong, points[0], unit)
        now = self._now()
        if window[0] < now < window[1]:
            # "The peak occupancy time today is 10:00" was said at 10:21.
            noted["so_far"] = (
                f"the period is not over: it is read up to {self._local_stamp(now, '%H:%M')}, and "
                "its highest, its lowest and its peak are those so far"
            )
        if kind in metered.AMOUNTS and not counted:
            noted["note"] = (
                "this meter's readings are a running total, so the figures are where the counter "
                "stood and not what was used; read_period gives what was used in a period"
            )
        ends = {"highest": ranked[-1][shown], "lowest": ranked[0][shown]}
        self._add_range(noted, match, points[0], specs, unit, ends)
        if self.making:
            values = {i: _figure(v) for i, (v, _n) in series.items()}
            noted["_to_draw"] = {
                "place": match.said,
                "quantity": quantity,
                "unit": unit,
                "shown": shown,
                "every": "hour" if seconds == 3600 else "day",
                "basis": basis,
                "at": [self._local_stamp(begins[i], "%Y-%m-%dT%H:%M") for i in range(possible)],
                "y": [values.get(i) for i in range(possible)],
                "in_part": sorted(in_part),
            }
        for end, one in (("highest", ranked[-1]), ("lowest", ranked[0])):
            # Five days used 415.7 kWh each, and one of them was given as the day that used most.
            same = [r["when"] for r in whole if r is not one and r[shown] == one[shown]]
            if same and len(same) < len(whole) - 1:
                noted[f"{end}_also_on"] = same[:10]
        top, bottom = ranked[-1], ranked[0]
        if len(whole) > 2 and top[shown] == bottom[shown]:
            # Eight days of 3.52 people each, and two of them were given as the quietest.
            slots = "hours" if seconds == 3600 else "days"
            no_one = f"no one of them: all {len(whole)} {slots} are the same"
            top, bottom = {**top, "when": no_one}, {**bottom, "when": no_one}
            noted["all_are_the_same"] = (
                f"each of these {len(whole)} {slots} was {top[shown]} {unit}, so none was the "
                "highest, the lowest, the busiest or the quietest: say that, and name none"
            )
        if "recommended_range" in noted:
            noted["recommended_range"].update(
                judgement.since(noted["recommended_range"], rows, shown)
            )
        return {
            "status": OK,
            **noted,
            "place": match.said,
            "quantity": quantity,
            "unit": unit,
            "basis": basis,
            "every": "hour" if seconds == 3600 else "day",
            "highest": top,
            "lowest": bottom,
            "average_of_first_third": _figure(early),
            "average_of_last_third": _figure(late),
            "change_from_first_to_last_third": _figure(late - early),
            # The change between the thirds was told as "from the first to the last full day".
            **(
                {
                    "days_in_a_third": third,
                    "change_from_first_to_last_whole_day": _figure(
                        whole[-1][shown] - whole[0][shown]
                    ),
                }
                if seconds > 3600 and len(whole) > 1
                else {}
            ),
            "slices": rows[:72],
            "slices_total": len(rows),
            "_every_slice": {i: value for i, (value, _) in series.items()},
            "_slices_possible": possible,
            "_series": stores,
        }

    def _asks_for_all_that_are_open(
        self, event: str, conditions: Dict[str, Any], window: Tuple[datetime, datetime]
    ) -> bool:
        """Whether "the open work orders by priority" is asked, with no period named.

        The model has to give a period and gave this month: 14 were drawn of the 31 that are open.
        """
        state = str(conditions.get("status") or "")
        if event not in _ENDS or not state or _FINISHED_RE.match(state):
            return False
        said = f"{self.question} {self.in_full}"
        return window[1] >= self._now() and not _SINCE_WHEN_RE.search(said)

    def _slice_starts(self, window: Tuple[datetime, datetime], seconds: int) -> List[datetime]:
        """When each hour or day of a period begins, and the end of the last one.

        A day is a day of the calendar: the one on which the clocks change has 23 or 25 hours.
        Cut every 24 hours, November began with two Sundays and each later day was an hour out.
        """
        zone, begins = ZoneInfo(self.tz), [window[0]]
        first = window[0].replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)
        while begins[-1] < window[1]:
            if seconds == 86400:
                wall = first + timedelta(days=len(begins))
                then = wall.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
            else:
                then = begins[-1] + timedelta(seconds=seconds)
            begins.append(then)
        return begins

    async def _as_amounts(
        self,
        points: Sequence[cat.Point],
        found: Dict[str, List[Bucket]],
        window: Tuple[datetime, datetime],
        seconds: int,
        begins: List[datetime],
    ) -> bool:
        """Whether every meter's slices are what it counted, those of a running total made so.

        "Which day did we use the most?" was given where the counter stood on each day.
        """
        for p in [p for p in points if p.uuid in found]:
            counter = await self._is_a_counter(p, window[1])
            if counter is None:
                return False
            if not counter:
                until = min(window[1] + timedelta(seconds=1), self._now())
                found[p.uuid] = metered.evened(
                    found[p.uuid],
                    lambda i: begins[i] >= window[0] and begins[i + 1] <= until,
                )
                continue
            (slices, _), (stats, _) = await asyncio.gather(
                self._sliced([p], window, seconds, begins, extremes=True),
                self._reader.stats([p], *window),
            )
            edges = await self._beyond(p, stats[p.uuid], window) if p.uuid in stats else None
            rose = metered.in_each_slice(slices.get(p.uuid) or [], edges.after if edges else 0.0)
            if not rose:
                return False
            found[p.uuid] = rose
        return True

    async def _sliced(
        self,
        points: Sequence[cat.Point],
        window: Tuple[datetime, datetime],
        seconds: int,
        begins: List[datetime],
        extremes: bool = False,
    ) -> Tuple[Dict[str, List[Bucket]], Dict[str, str]]:
        """Each point's mean in each slice; hours are put together where days differ in length."""
        even = timedelta(seconds=seconds)
        wanted = extremes or _ENDS_OF_EACH_RE.search(self.in_full or self.question)
        ends = {"extremes": True} if wanted else {}
        if all(b - a == even for a, b in zip(begins, begins[1:])):
            return await self._reader.buckets(points, *window, seconds, **ends)
        hours, failed = await self._reader.buckets(points, *window, 3600, **ends)
        found: Dict[str, List[Bucket]] = {}
        for uuid, held in hours.items():
            days: Dict[int, List[Bucket]] = {}
            for b in held:
                at = window[0] + timedelta(hours=b.index)
                days.setdefault(bisect.bisect_right(begins, at) - 1, []).append(b)
            found[uuid] = [
                Bucket(
                    i,
                    n,
                    sum(b.mean * b.n for b in some) / n,
                    min((b.low for b in some if b.low is not None), default=None),
                    max((b.high for b in some if b.high is not None), default=None),
                )
                for i, some in sorted(days.items())
                for n in [sum(b.n for b in some)]
            ]
        return found, failed

    async def do_they_move_together(
        self, place: str, quantity: str, other_quantity: str, start: str, end: str
    ) -> Dict[str, Any]:
        """Whether two quantities of a place rise and fall together (``together.look``)."""
        from orchestrator.services.agent import together

        return await together.look(self, place, quantity, other_quantity, start, end)

    def _local_stamp(self, utc: datetime, shape: str) -> str:
        return utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(self.tz)).strftime(shape)

    # ------------------------------------------------------------------ places
    @staticmethod
    def _floor_asked(floor: Any) -> Optional[int]:
        """The floor number in 'floor 3', 'Floor3' or '3'; None when none was named."""
        said = str(floor or "").strip()
        if re.fullmatch(r"-?\d+", said):
            return int(said)
        number = cat.floor_number(said) if said else None
        if number is None and said:
            tail = re.search(r"(\d+)$", said)
            number = int(tail.group(1)) if tail else None
        return number

    async def find_places(self, text: str = "", floor: str = "") -> Dict[str, Any]:
        """Places by name or kind, with facts for the first few and what they measure."""
        book = await self._map()
        if book.resolve(text).status == cat.NONE:
            # "Is the foyer welcoming?" was looked for as a place called "foyer welcoming".
            text = " ".join(_WHAT_IT_IS_LIKE_RE.sub(" ", text).split()) or text
        inside = book.resolve(floor) if floor and cat.floor_number(floor) is None else None
        if inside and inside.main and inside.main.kind in ("room", "zone"):
            # "Equipment" on the floor "Plant room" is a question about that room.
            text, floor = floor, ""
        number = self._floor_asked(floor)
        if not text and number is None:
            return {"status": BAD_ARGUMENTS, "error": "give 'text': a name or a kind of place"}
        match = book.resolve(text)
        if not text:  # "what is on floor 1?"
            hits = book.rooms_on(number)
        elif match.status == cat.FOUND:
            hits = [match.main] if match.main and match.main.iri else []
        else:
            hits = list(match.candidates) or book.called_with_no_readings(text)
        if not hits:
            singular = {re.sub(r"s$", "", w) for w in cat.tokens(text)}
            hits = [
                p
                for p in book.places.values()
                if singular
                and singular
                <= {
                    re.sub(r"s$", "", w)
                    for t in p.types
                    for w in re.findall(r"[a-z0-9]+", cat.class_words(t))
                }
            ]
        hits = [*hits, *book.others_of_the_kind(text, hits)]
        if number is not None:
            hits = [p for p in hits if p.floor == number]
        if not hits and number is not None and text and not re.search(r"\d", text):
            # Rooms of the kind that go by another name there: floor 3 has six conference rooms, all
            # of them called meeting rooms, and was said to have none.
            for said in (text, *everyday_names.others(text)):
                hits = suitable.of_kind(book.rooms_on(number), said) or []
                if hits:
                    break
        if not hits or _A_SENSOR_RE.search(text or ""):
            measured = await self._that_measure(book, text, number)
            if measured:
                return measured
        if not hits:
            # A kitchenette or a first-aid point is described as a facility, not as a room. Asked
            # for here, "not in the building model" was a wrong refusal the tool caused (BUG-1774).
            described = await self.find_facility_or_topic(text, floor)
            if described["status"] == OK:
                return described
            records, _classes = await self._book()
            saying = records.saying(text)
            unread = book.unread(text)
            hits = [p for p in unread.places or unread.candidates if number in (None, p.floor)]
        if not hits:
            by_size = self._rooms_by_size(book, text, number)
            if by_size:
                return by_size
            near = _numbered_near(text, [p.said for p in book.rooms_on(None)])
            return {
                "status": NOT_FOUND,
                "places": [],
                **({"rooms_with_the_nearest_numbers": near} if near else {}),
                "note": f"no place in the building model matches '{text}'"
                + (f" on floor {number}" if number is not None else "")
                + (_SAY_THE_NEAREST if near else ""),
                # A projector is no place, and a register says which rooms have one.
                **({"registers_that_say_it": saying} if saying else {}),
            }
        specs = self._known_specs()
        drawn = self._drawn_areas(book)
        shown = []
        for place in sorted(hits, key=lambda p: (p.floor is None, p.floor or 0, p.said))[:12]:
            row: Dict[str, Any] = {
                "name": place.label or place.said,
                "id": place.local,
                "kind": place.kind,
                "floor": place.floor,
                "types": [t for t in place.types if t not in ("Class", "NamedIndividual")][:6],
            }
            if place.iri in book.silent:
                row["readings"] = "none stored"
            if len(hits) <= 3:
                row["facts"] = await self._facts(place.iri)
                if place.iri in book.area_said:
                    row["area"] = book.area_said[place.iri]
                elif place.iri in book.area_m2:
                    row["area_m2"] = book.area_m2[place.iri]
                elif place.iri in drawn:
                    row["area_m2_measured_on_the_floor_plan"] = drawn[place.iri]
                here = cat.Match(cat.FOUND, place.said, [place])
                row["measures"] = book.measured_in(here, specs)
                row["units"] = self._units_at(book, here, specs)
                row.update(self._equipment_at(book, place))
                held = await self._records_about(here)
                if held:
                    row["records_about_it"] = held
            shown.append(row)
        kinds = {}
        if not text:
            from orchestrator.services.agent import tables

            kinds["rooms_by_kind"] = tables.kinds_of(hits)
        elif match.status != cat.FOUND:
            kinds.update(self._and_others_of_the_kind(book, text, number, hits))
        read_as: Dict[str, Any] = {}
        if match.note and len(hits) == 1 and hits[0] is match.main:
            # "Is the foyer welcoming?" found the reception, and "no place named foyer" was said:
            # nothing told that the one is the other. A note that began "nothing here is called
            # 'foyer'" was repeated as the answer.
            read_as["this_is_the_place_asked_about"] = (
                f"yes: '{match.asked}' is {hits[0].said} in this building. Answer about it, "
                "calling it by that name"
            )
        return {
            **read_as,
            **kinds,
            **self._in_order_of_size(book, hits),
            "status": OK,
            "matched": len(hits),
            "shown": len(shown),
            "places": shown,
            **({"all_names": sorted(p.said for p in hits)[:80]} if len(hits) > 12 else {}),
        }

    def _drawn_areas(self, book: cat.Catalogue) -> Dict[str, float]:
        """The areas measured on the floor plans, for the rooms whose model states none."""
        if book.area_drawn is None:
            from orchestrator.services.agent import tables

            areas = tables._areas(self.building_id)
            for whole, parts in book.children.items():
                # "Server Room - Floor 2" stands in the model as the one part of Room 2.44.
                rooms = [i for i in parts if i in book.places and book.places[i].kind == "room"]
                if whole in areas and len(rooms) == 1:
                    areas.setdefault(rooms[0], areas[whole])
            book.area_drawn = {i: a for i, a in areas.items() if i not in book.area_m2}
        return book.area_drawn

    def _in_order_of_size(self, book: cat.Catalogue, places: Sequence[cat.Place]) -> Dict[str, Any]:
        """Places of one kind by their area, when the question asks for the biggest of them.

        "What is the largest server room?" was told that no size is recorded: the floor plans
        have the area of each of them.
        """
        asked = _OF_A_SIZE_RE.search(self.in_full or self.question or "")
        drawn = self._drawn_areas(book) if asked else {}
        area = {p.iri: book.area_m2.get(p.iri) or drawn.get(p.iri) for p in places}
        sized = [p for p in places if area[p.iri]]
        if not asked or not sized or len(places) < 2:
            return {}
        least = asked.group(0).lower().startswith(("small", "tin", "least"))
        sized.sort(key=lambda p: area[p.iri] or 0.0, reverse=not least)
        out: Dict[str, Any] = {
            f"by_size_{'smallest' if least else 'largest'}_first": [
                {
                    "name": p.label or p.said,
                    "floor": p.floor,
                    "area": _area_of(book, p) or f"{area[p.iri]:g} m²",
                }
                for p in sized[:10]
            ]
        }
        if any(p.iri in drawn for p in sized):
            out["areas_are"] = "measured on the floor plans"
        if len(sized) < len(places):
            out["without_a_recorded_area"] = len(places) - len(sized)
        return out

    def _rooms_by_size(
        self, book: cat.Catalogue, text: str, number: Optional[int]
    ) -> Dict[str, Any]:
        """The rooms in order of size, when the biggest is asked for of a kind nobody recorded.

        "What's the biggest tenant space we have?" was refused, because no room is called a tenant
        space, in a building whose suites have their areas recorded (BUG-2350).
        """
        asked = _OF_A_SIZE_RE.search(self.in_full or self.question or "")
        if not asked or re.search(r"\d", text or ""):
            return {}
        area = {**self._drawn_areas(book), **book.area_m2}
        rooms = [r for r in book.rooms_on(number) if area.get(r.iri)]
        if len(rooms) < 2:
            return {}
        least = asked.group(0).lower().startswith(("small", "tin", "least"))
        rooms.sort(key=lambda r: area[r.iri], reverse=not least)
        return {
            "status": OK,
            "no_room_is_recorded_as": text,
            f"rooms_by_size_{'smallest' if least else 'largest'}_first": [
                {
                    "room": r.label or r.said,
                    "floor": r.floor,
                    "area": _area_of(book, r) or f"{area[r.iri]:g} m²",
                    "types": [t for t in r.types if t not in ("Class", "NamedIndividual")][:3],
                }
                for r in rooms[:10]
            ],
            "rooms_with_an_area": len(rooms),
            "read_this": f"the model does not mark which rooms are '{text}'. Take the first of "
            "these that by its name and type can be one, and say that the model does not mark them",
        }

    @staticmethod
    def _and_others_of_the_kind(
        book: cat.Catalogue, text: str, number: Optional[int], hits: Sequence[cat.Place]
    ) -> Dict[str, Any]:
        """Rooms of the kind asked for that go by another name, with what they are called.

        Ten rooms are called meeting rooms and eight more, of the same type, seminar rooms. One
        lookup counted ten and another eighteen, and neither said so (CAVEAT-2168).
        """
        if not _ROOMS_OF_A_KIND_RE.search(text or ""):
            return {}
        found = {p.iri for p in hits}
        others = [
            r for r in suitable.of_kind(book.rooms_on(number), text) or [] if r.iri not in found
        ]
        if not others:
            return {}
        return {
            "others_of_the_same_type": {
                "count": len(others),
                "called": suitable.called(others) or [r.label or r.said for r in others[:12]],
            },
            "note": f"{len(found)} are called so and {len(others)} more are of the same type "
            "under another name; when asked how many there are, say both",
        }

    @staticmethod
    def _equipment_at(book: cat.Catalogue, place: cat.Place) -> Dict[str, Any]:
        """The equipment that stands in a place and the equipment that serves it, by name.

        "What equipment is in the plant room?" was answered "none is listed", in a building whose
        model puts two air handlers, a boiler and three meters there: the room's own facts name
        only what the room says, and the model says it of the machines.
        """
        out: Dict[str, Any] = {}
        if place.kind == "equipment":
            return out
        for key, how in (
            ("equipment_in_it", book.standing_in),
            ("equipment_that_serves_it", book.served_by),
        ):
            found = book.equipment_of(place, how)
            if found:
                out[key] = [p.label or p.said for p in found[:_MOST_EQUIPMENT]]
            if len(found) > _MOST_EQUIPMENT:
                out[f"{key}_in_all"] = len(found)
        return out

    def _units_at(
        self, book: cat.Catalogue, match: cat.Match, specs: Sequence[Any]
    ) -> Dict[str, str]:
        """The unit of each quantity a place is measured in."""
        points = [p for p, _ in book.points_of(match)] + book.points_of_units(match)
        points += book.attached.get(match.main.iri, []) if match.main else []
        out: Dict[str, str] = {}
        for spec in specs:
            of = next((p for p in points if spec.matches(p.classes, p.text)), None)
            if of is not None:
                out[spec.name] = self._unit(of, [spec]) or "no unit recorded"
        return out

    async def _that_measure(
        self, book: cat.Catalogue, text: str, number: Optional[int]
    ) -> Optional[Dict[str, Any]]:
        """The places with a sensor for what a text names ("CO2 sensors"), or None.

        "Which rooms have CO2 sensors on floor 5?" was answered "none": the words were looked
        for among the names of places (BUG-1850).
        """
        from orchestrator.services.sensor_binder import detect_quantities

        if not _A_SENSOR_RE.search(text or ""):
            return None
        specs = detect_quantities(text, None, self.building_id or None)
        if not specs:
            return self._every_sensor(book, number) if _ONLY_SENSORS_RE.match(text) else None
        several = _closest(text, specs)
        if 2 <= len(several) <= 4 and _BOTH_RE.search(text):
            return self._with_each(book, several, number)
        rooms = [
            r
            for r in book.rooms_on(number)
            if book.choose(cat.Match(cat.FOUND, r.said, [r]), specs)
        ]
        others = [
            p
            for p in book.measuring(specs)
            if p.kind in ("floor", "building", "equipment") and number in (None, p.floor)
        ]
        if not rooms and not others:
            return None
        on = "" if number is None else f" on floor {number}"
        sensors = [p for _, p in book.sensors(specs) if number is None or (p and p.floor == number)]
        out: Dict[str, Any] = {
            "status": OK,
            "measured": specs[0].label or specs[0].name,
            "matched": len(rooms),
            "note": f"{len(rooms)} rooms{on} have a sensor for this; with those on equipment and "
            f"in several to a room there are {len(sensors)} sensors",
            "sensors": len(sensors),
            "rooms_by_floor": _on_each_floor(rooms, book.rooms_on(number)),
        }
        if number is None:
            out["sensors_per_floor"] = _per_floor(sensors)
        if others:
            out["also_on"] = sorted({p.said for p in others})[:20]
        return out

    @staticmethod
    def _with_each(
        book: cat.Catalogue, specs: Sequence[Any], number: Optional[int]
    ) -> Dict[str, Any]:
        """The rooms that have a sensor for every one of several quantities."""
        rooms = book.rooms_on(number)
        having = {
            str(s.label or s.name): {
                r.iri for r in rooms if book.choose(cat.Match(cat.FOUND, r.said, [r]), [s])
            }
            for s in specs
        }
        every = set.intersection(*having.values())
        both = [r for r in rooms if r.iri in every]
        return {
            "status": OK if both else NOTHING_MATCHED,
            "measured": list(having),
            "matched": len(both),
            "note": f"{len(both)} rooms have a sensor for each of them, of {len(rooms)} rooms",
            "rooms_with_one_of_them": {name: len(its) for name, its in having.items()},
            "sensors": {
                str(s.label or s.name): sum(
                    1 for _, p in book.sensors([s]) if number is None or (p and p.floor == number)
                )
                for s in specs
            },
            "rooms_by_floor": _on_each_floor(both, rooms),
        }

    def _every_sensor(self, book: cat.Catalogue, number: Optional[int]) -> Dict[str, Any]:
        """How many sensors there are, for each quantity and on each floor."""
        held = [
            (point, place)
            for point, place in book.sensors()
            if number is None or (place and place.floor == number)
        ]
        per = {
            s.label or s.name: sum(1 for p, _ in held if s.matches(p.classes, p.text))
            for s in self._known_specs()
        }
        return {
            "status": OK if held else NOTHING_MATCHED,
            "sensors": len(held),
            "note": "sensors with stored readings; one may be counted under two quantities",
            "sensors_per_quantity": dict(
                sorted(((k, n) for k, n in per.items() if n), key=lambda x: -x[1])
            ),
            **({"sensors_per_floor": _per_floor([p for _, p in held])} if number is None else {}),
        }

    async def find_rooms(
        self,
        readings: Any = None,
        seats: Any = None,
        free_from: str = "",
        free_to: str = "",
        features: Any = None,
        kind: str = "",
        floor: str = "",
    ) -> Dict[str, Any]:
        """Rooms that meet every need given, each need checked here for every room."""
        if _ONLY_A_FLOOR_RE.match(str(kind or "")):
            floor, kind = floor or kind, ""
        book = await self._map()
        number = self._floor_asked(floor)
        within = "the building" if number is None else f"floor {number}"
        rooms = book.rooms_on(number)
        if not rooms:
            return {"status": NOT_FOUND, "note": f"the building model has no rooms on {within}"}
        then_said = ""
        if not free_from and _WHEN_FREE_RE.search(self.question or ""):
            # "Could we fit a class of 40 in the week after New Year?" was looked up without the
            # week, and a room booked in it was called free.
            span = question_notes.one_span_named(
                self.question, datetime.fromisoformat(self._to_local(self._now())[:16])
            )
            if span:
                free_from, free_to = f"{span[0]} 00:00", f"{span[1]} 23:59"
                then_said = f"{span[0]} to {span[1]}, which the question names"
        wanted = [features] if isinstance(features, str) else list(features or [])
        unsaid = bool(_TO_BOOK_RE.search(self.question)) and "book" not in " ".join(
            str(f) for f in wanted
        )
        if unsaid:
            wanted.append("bookable")
        left_out = 0
        listed: Dict[str, str] = {}
        guessed = _guessed_an_office(kind, self.question)
        kind = "" if guessed else kind
        of_kind = suitable.of_kind(rooms, kind) if kind else None
        if of_kind is None and kind:
            # "A study space" is no type of room here; the building lists where its are.
            listed = await self._rooms_listed_as(kind)
            of_kind = [r for r in rooms if r.iri in listed] or None
        if of_kind is None:
            if kind:  # or it may be how a register describes a room
                wanted.append(kind)
            usable = [r for r in rooms if not suitable.not_for_people(r)]
            left_out, rooms = len(rooms) - len(usable), usable
        else:
            rooms = of_kind
        asked = [readings] if isinstance(readings, dict) else list(readings or [])
        if not (asked or seats or free_from or free_to or wanted):
            return {
                "status": BAD_ARGUMENTS,
                "error": "give at least one need: readings, seats, free_from and free_to, or "
                "features. To list rooms by kind or floor use find_places",
            }
        needs: List[suitable.Need] = []
        series: Set[str] = set()
        first_asked = str(free_from or "").strip()[:10]
        free_from, free_to, moved = self._the_day_to_come(free_from, free_to)
        then_said = then_said or moved
        then = self._gone_by(free_from, free_to)
        ahead = self._still_ahead(free_from)
        for one in asked:
            if ahead and isinstance(one, dict):
                one = _without_a_limit(one)
            read = await self._need_of_reading(book, rooms, one, then)
            if isinstance(read, dict):
                return read
            need, stores = read
            series |= set(stores)
            needs.append(need)
        if seats:
            try:
                least = int(float(seats))
            except (TypeError, ValueError):
                return {"status": BAD_ARGUMENTS, "error": "seats is a number of people"}
            # Any room holds one person. Asked for, it left out every room whose size nobody
            # recorded and put the rest in order by size.
            if least > 1 or not (asked or wanted or free_from or free_to):
                needs.append(await self._need_of_seats(rooms, least))
        if free_from or free_to:
            free = await self._need_of_being_free(rooms, free_from, free_to)
            if isinstance(free, dict):
                return free
            needs.append(free)
            series.add("events")
        if wanted:
            records, _classes = await self._book()
            everywhere = [r for r in book.rooms_on(number) if not suitable.not_for_people(r)]
            about = suitable.records_about([*rooms, *everywhere], records)
            here = {r.iri for r in rooms}
            others = [r for r in everywhere if r.iri not in here]
            for f in (str(f) for f in wanted if str(f).strip()):
                need = suitable.feature(f, rooms, about)
                if not need.met:
                    for iri, label in (await self._rooms_listed_as(f)).items():
                        if iri in here:
                            need.met[iri], need.shown[iri] = True, label
                if not need.met:
                    need.note = suitable.elsewhere(
                        need, kind, others, about
                    ) or suitable.in_their_words(f, about)
                needs.append(need)
        found = suitable.combine(rooms, needs)
        result = suitable.result_of(
            found, needs, len(rooms), left_out, within, (OK, NOTHING_MATCHED)
        )
        if not found.checked and of_kind is not None and len(rooms) <= suitable.SHOWN:
            # "None of the two meeting rooms can hold eight people", of rooms whose size nobody
            # recorded, one of them 800 square feet.
            result["note"] = (
                "none of these needs is recorded for any of these rooms, so nothing says that they "
                "do NOT meet them: name the rooms there are, with their size, and say what is not "
                "recorded"
            )
            result["rooms_there_are"] = [
                {
                    "room": r.said,
                    "floor": r.floor,
                    **({"area": _area_of(book, r)} if _area_of(book, r) else {}),
                }
                for r in rooms
            ]
        if ahead and asked:
            result["readings_are_of_now"] = (
                "what a room reads now says nothing of that day, so no room was left out for it: "
                "use it to put the rooms in order, and say that it is how they are now"
            )
        if free_from or free_to:
            result.update(await self._closed_then(free_from, free_to))
            if then_said:
                result["free_is_read_for"] = then_said
            if moved:
                result["_day_moved"] = [first_asked, free_from[:10]]
        advised = [{"quantity": n.key, **n.advised} for n in needs if n.advised]
        if advised:
            result["recommended_ranges"] = advised
        if number is None and len(found.meets) > suitable.SHOWN:
            result["matched_per_floor"] = _per_floor(found.meets)
        if number is None and floor:
            result["note_on_floor"] = f"'{floor}' names no floor, so every floor was read"
        if guessed:
            result["note_on_kind"] = (
                "every kind of room was searched: nobody asked for an office, and an office "
                "belongs to the people in it"
            )
        result["_series"] = sorted(series)
        if unsaid:
            result["_also_asked"] = {"features": wanted}
        if listed:
            # The answer called them "all research laboratories, no study spaces": the rows
            # gave the room's type and not that the building lists a study area there.
            result["listed_as"] = (
                f"no room type is called '{kind}'; the building lists each of these rooms as one"
            )
            names = {r.said: listed[r.iri] for r in rooms if r.iri in listed}
            some = (result.get(k, ()) for k in ("rooms", "miss_one_need", "closest_rooms"))
            for row in (row for rows in some for row in rows):
                if row.get("room") in names:
                    row["listed_as"] = names[row["room"]]
        if not found.meets and of_kind is not None:
            wider = await self.find_rooms(readings, seats, free_from, free_to, features, "", floor)
            if wider.get("status") == OK:
                # Asked for by a kind the person may not have meant: "a room where I can work"
                # was looked up as an office, and the open study rooms were never mentioned.
                result["rooms_of_other_kinds_that_meet_them_all"] = {
                    "matched": wider["matched"],
                    "first": wider["rooms"][:5],
                }
        return result

    async def _closed_then(self, start: str, end: str) -> Dict[str, Any]:
        """The closures that touch a period rooms are looked for in."""
        window = self._window(start or end, end or start, moment="from")
        if isinstance(window, dict):
            return {}
        first, last = (self._to_local(t)[:16] for t in window)
        found = await closures.between(self, first, last)
        if not any(c["_whole"] for c in found) and not self._gone_by(start or end, end):
            shut = opening.shut_in(
                await opening.of_the_building(self),
                *(datetime.fromisoformat(self._to_local(t)[:16]) for t in window),
            )
            if shut:
                return {
                    **({"closed_in_this_period": closures.shown(found)} if found else {}),
                    "opening_hours_then": shut,
                    "read_first": "no booking is not the same as open: say the opening hours with "
                    "the rooms",
                }
        if not found:
            return {}
        if self._gone_by(start or end, end):
            # Asked how things were: the closure explains the empty rooms and is not the answer.
            return {"closed_in_this_period": closures.shown(found)}
        return {
            "closed_in_this_period": closures.shown(found),
            "read_first": "no booking is not the same as open: say this closure before any room",
        }

    async def _rooms_listed_as(self, phrase: str) -> Dict[str, str]:
        """Room IRI -> label, for the facilities the building lists under a phrase and places in
        a room: its study areas, water fountains, defibrillators. Rooms for teaching are those
        with sessions in a timetable, where no room is of such a type."""
        taught = suitable.taught_in((await self._map()).rooms_on(None), (await self._book())[0])
        if taught and suitable.TEACHING_RE.search(phrase or ""):
            return taught
        if not self._capabilities:
            return {}
        try:
            facts = await self._capabilities(phrase)
            placed = await suitable.facility_rooms(self._sparql, self.namespace)
        except Exception as exc:  # an extra: the records have already been read
            logger.debug(f"[agent.toolbox] facilities: {type(exc).__name__}: {exc}")
            return {}
        out: Dict[str, str] = {}
        for fact in facts:
            row = asdict(fact) if is_dataclass(fact) else dict(fact)
            label = str(row.get("label") or "")
            for iri in placed.get(label, ()):
                out.setdefault(iri, label)
        return out or suitable.placed_by_name(phrase, placed)

    def _gone_by(self, start: str, end: str) -> Optional[Tuple[datetime, datetime]]:
        """The period rooms are looked for in, when it is over.

        "Which rooms were empty but heated yesterday?" was answered with the temperatures and
        the people of the moment it was asked (BUG-1963).
        """
        window = self._window(start, end or start, moment="from") if start else None
        if not isinstance(window, tuple) or window[1] >= self._now() - timedelta(minutes=30):
            return None
        return window

    def _still_ahead(self, start: str) -> bool:
        """Whether rooms are looked for on a later day than today, as the building counts days.

        "A quiet place to read on 6 January" was refused, for a study room that read 41 dB a week
        before.
        """
        window = self._window(start, start, moment="from") if start else None
        if not isinstance(window, tuple):
            return False
        return self._local_stamp(window[0], "%Y-%m-%d") > self._local_stamp(self._now(), "%Y-%m-%d")

    async def _need_of_reading(
        self,
        book: cat.Catalogue,
        rooms: Sequence[cat.Place],
        one: Any,
        then: Optional[Tuple[datetime, datetime]] = None,
    ) -> Any:
        """(the need, the stores read) for a limit on a reading; or a result that stops the call."""
        if not isinstance(one, dict) or not one.get("quantity"):
            return {
                "status": BAD_ARGUMENTS,
                "error": 'each of readings is an object, e.g. {"quantity": "noise", "below": 45}',
            }
        wrong = sorted(set(one) - {"quantity", "above", "below", "best"})
        if wrong or not re.match(r"(?:low|high|min|max|$)", str(one.get("best") or "").lower()):
            # {"limit": "best"} was passed over in silence, and the first room of an unordered
            # list was then called the quietest (BUG-1889).
            return {
                "status": BAD_ARGUMENTS,
                "error": "each of readings takes quantity, above, below and best; best is 'lowest' "
                "(for quiet, cool, fresh) or 'highest'",
                **({"not_known": wrong} if wrong else {}),
            }
        quantity = str(one["quantity"])
        members = await self._members(quantity)
        if members:
            return self._one_of_them(quantity, members)
        above, best_up = _limit_or_best(one.get("above"), "highest")
        below, best_down = _limit_or_best(one.get("below"), "lowest")
        specs = await self._specs(quantity)
        # "Empty yesterday" is nobody at any time of it, and not few on average.
        people = below is not None and any(getattr(s, "name", "") == "occupancy" for s in specs)
        of = "latest" if then is None else "highest" if people else "average"
        got = await self._figures_by_room(book, rooms, specs, then, of)
        if isinstance(got, dict):
            return {**got, "quantity": quantity}
        rows, missing, unit, stores = got.rows, got.missing, got.unit, got.stores
        limits = [f"{w} {v:g}" for w, v in (("above", above), ("below", below)) if v is not None]
        said = " ".join([quantity, *limits, *([unit] if limits and unit else [])])
        best = str(one.get("best") or best_down or best_up).lower()
        need = suitable.Need(said, quantity.lower().replace(" ", "_"), filters=bool(limits))
        # "Heated" was read as above 20 °C and the answer refused for a limit nobody gave, with
        # 20 the recommended range's own lower end (BUG-1976).
        name = str(getattr(specs[0], "name", "") or need.key)
        need.advised = judgement.recommended(name, unit, {}) or {}
        if not rows:
            need.note = (
                f"{len(missing)} rooms have a sensor for {quantity} and none has a reading in "
                + ("that period" if then else f"the last {LATEST_WITHIN_HOURS} hours")
                if missing
                else f"none of these rooms has a sensor for {quantity}"
            )
        for room, value, _over in rows:
            need.met[room.iri] = (above is None or value > above) and (
                below is None or value < below
            )
            need.shown[room.iri] = f"{judgement.plain(value)}{(' ' + unit) if unit else ''}"
            if best.startswith(("low", "min")):
                need.order[room.iri] = value
            elif best.startswith(("high", "max")):
                need.order[room.iri] = -value
        if rows:
            need.note = "the newest reading of each room"
            if then:
                first, last = (self._to_local(t)[:16] for t in then)
                need.note = f"the {of} of each room from {first} to {last}"
        return need, stores

    async def _need_of_seats(self, rooms: Sequence[cat.Place], least: int) -> suitable.Need:
        """Whether a room holds that many people: the lower of its seats and its capacity."""
        need = suitable.Need(f"room for {least} or more", "holds")
        for iri, held in (await self._sizes(rooms)).items():
            need.met[iri] = min(held.values()) >= least
            need.shown[iri] = held
            if need.met[iri]:
                size = float(min(held.values()))
                need.order[iri] = -size if least <= 1 else size
        return need

    def _the_day_to_come(self, start: str, end: str) -> Tuple[str, str, str]:
        """A room's free time moved from the last such weekday to the next, and what was done.

        "I'm coming on Tuesday, is there a room we could use?" was looked up for the Tuesday before.
        """
        asked = self.in_full or self.question or ""
        now = datetime.fromisoformat(self._to_local(self._now())[:16])
        try:
            begins = datetime.fromisoformat(str(start or "").strip().replace(" ", "T")[:16])
        except ValueError:
            return start, end, ""
        if _GONE_BY_RE.search(asked):
            return start, end, ""
        named = question_notes.weekdays_to_come(asked, now)
        for name, day in named:
            if begins.strftime("%A") != name and (len(named) > 1 or _A_DATE_RE.search(asked)):
                continue
            if begins.strftime("%A") == name and begins.date() >= now.date():
                break  # that Tuesday, or the one after it
            ahead = timedelta(days=(day.date() - begins.date()).days)
            begins += ahead
            # A day without a clock time is the whole day; with 00:00 put to it, one hour.
            form = "%Y-%m-%d" if len(str(start).strip()) <= 10 else "%Y-%m-%d %H:%M"
            till = "%Y-%m-%d" if len(str(end or "").strip()) <= 10 else "%Y-%m-%d %H:%M"
            try:
                ends = datetime.fromisoformat(str(end or "").strip().replace(" ", "T")[:16]) + ahead
            except ValueError:
                ends = None
            said = f"{name} {begins:%Y-%m-%d}, the next one to come"
            return begins.strftime(form), ends.strftime(till) if ends else "", said
        return start, end, ""

    async def _need_of_being_free(
        self, rooms: Sequence[cat.Place], free_from: str, free_to: str, moment: str = "from"
    ) -> Any:
        """Whether a room has no booking and no timetabled session in a period.

        One time is an hour from then for somebody who wants a room, and with ``moment="at"`` that
        minute alone: what is booked for eight is not booked at seven.
        """
        from orchestrator.services import room_schedule
        from orchestrator.services.datasource_registry import derive_point_uuid

        if not free_from:
            return {
                "status": BAD_ARGUMENTS,
                "error": "give free_from; for 'now' give the time it is now",
            }
        window = self._window(free_from, free_to or free_from, moment=moment)
        if isinstance(window, dict):
            return window
        begins = self._to_local(window[0])[:16]
        ends = self._to_local(window[1] + timedelta(seconds=1))[:16]
        need = suitable.Need(f"free from {begins} to {ends}", "free")
        busy: Dict[str, str] = {}
        spans: Dict[str, List[Tuple[datetime, datetime]]] = {}
        read = []
        if self._events is not None:
            sql = self._events.build_overlap_window(
                "booking",
                window[0].strftime("%Y-%m-%d %H:%M:%S"),
                window[1].strftime("%Y-%m-%d %H:%M:%S"),
                limit=5000,
            )
            res = await self._events.execute_query(sql) if sql else None
            if res is None or not getattr(res, "success", False):
                return {"status": FAILED, "error": "the booking log could not be read"}
            read.append("bookings")
            for r in getattr(res, "data", None) or []:
                if isinstance(r, dict) and not str(r.get("status") or "").startswith("cancel"):
                    when = (
                        f"{self._to_local(r.get('start_dt'))} to {self._to_local(r.get('end_dt'))}"
                    )
                    busy.setdefault(str(r.get("subject_uuid")), f"booked {when}")
                    try:
                        a, b = (datetime.fromisoformat(t) for t in when.split(" to "))
                    except ValueError:
                        continue
                    spans.setdefault(str(r.get("subject_uuid")), []).append((a, b))
        sessions = await room_schedule.load_sessions(self._sparql)
        zone = ZoneInfo(self.tz)
        start, end = (
            t.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)
            for t in (window[0], window[1] + timedelta(seconds=1))
        )
        some_time = free_times.asks_when(self.question, start, end)
        # Only what runs in the period is matched to rooms: a term holds thousands of sessions.
        running = [
            (s, o)
            for s in sessions
            for o in room_schedule.expand([s], start, end)[: None if some_time else 1]
        ]
        if sessions:
            read.append("timetable")
        if not read:
            need.note = "this building has no booking log and no timetable"
            return need
        need.note = f"nothing in the {' or the '.join(read)}; people may still be in the room"
        if some_time:
            need.said = f"an hour or more free at some time from {begins} to {ends}"
            need.note += (
                f". 'free' gives each room's free times between {free_times.DAY_FROM:%H:%M} and "
                f"{free_times.DAY_TO:%H:%M}, closures taken out: name the day and the time with "
                "the room"
            )
            shut = await closures.between(self, begins, ends)
        for room in rooms:
            subject = derive_point_uuid(self.building_id, "evt_subject", room.local)
            if some_time:
                taken_then = [
                    *spans.get(subject, ()),
                    *(
                        (o.start, o.end)
                        for s, o in running
                        if room_schedule.matches_room(s, room.local)
                    ),
                    *(
                        (datetime.fromisoformat(c["from"]), datetime.fromisoformat(c["to"]))
                        for c in shut
                        if c["_whole"] or (c["_floor"] is not None and c["_floor"] == room.floor)
                    ),
                ]
                left = free_times.gaps(taken_then, start, end)
                need.met[room.iri] = bool(left)
                need.shown[room.iri] = free_times.in_words(left)
                continue
            taken = busy.get(subject, "")
            for session, when in running if not taken else ():
                if room_schedule.matches_room(session, room.local):
                    taken = f"timetabled {when.start:%H:%M} to {when.end:%H:%M}"
                    break
            need.met[room.iri] = not taken
            need.shown[room.iri] = taken or "nothing booked or timetabled"
        return need

    async def _facts(self, iri: str) -> Dict[str, Any]:
        """Literal properties of a place and what it is part of (floor, zone)."""
        safe = re.sub(r'[\\"\n\r<>{} ]', "", iri)
        rows = cat.bindings(
            await self._sparql(f"SELECT ?p ?o WHERE {{ <{safe}> ?p ?o }} LIMIT 200")
        )
        props: Dict[str, List[str]] = await self._described(safe)
        told = set(props)
        for r in rows:
            key = cat.local_name(r["p"])
            if key in ("type", "label", "sameAs", "hasPoint", "isLocationOf", "Relationship"):
                continue
            if key in told:  # said in full by _described
                continue
            val = cat.local_name(r["o"]) if r["o"].startswith("http") else r["o"]
            held = props.setdefault(key, [])
            if val not in held and len(held) < 5:
                held.append(val[:160])
        return {k: (v[0] if len(v) == 1 else v) for k, v in props.items()}

    async def _described(self, safe_iri: str) -> Dict[str, List[str]]:
        """The facts that are written as a small description: a value beside its unit, an address.

        Brick and REC write a room's area, a lamp's rated power and a building's address so, and
        the fact was given as the name of the description: "area: kitchen_area" (BUG-2171).
        """
        from orchestrator.services.modality_units import qudt_unit_display

        rows = cat.bindings(
            await self._sparql(
                "PREFIX brick: <https://brickschema.org/schema/Brick#>\n"
                "PREFIX rec: <https://w3id.org/rec#>\n"
                f"SELECT ?p ?d ?q ?v WHERE {{ <{safe_iri}> ?p ?d . ?d ?q ?v . "
                "FILTER(isBlank(?d) || EXISTS { ?d brick:value ?any } "
                "|| EXISTS { ?d a rec:ArchitectureArea } || EXISTS { ?d a rec:PostalAddress } "
                "|| EXISTS { ?d a rec:ArchitectureCapacity }) "
                "FILTER(isLiteral(?v) || ?q = brick:hasUnit) } LIMIT 80"
            )
        )
        parts: Dict[str, Dict[str, Dict[str, str]]] = {}
        for r in rows:
            of = parts.setdefault(cat.local_name(r["p"]), {}).setdefault(r["d"], {})
            of.setdefault(cat.local_name(r["q"]), r["v"])
        out: Dict[str, List[str]] = {}
        for key, its in parts.items():
            if key == "hasExternalReference":
                continue
            for held in its.values():
                unit = qudt_unit_display(held.pop("hasUnit", ""))
                value = held.pop("value", None)
                said = [f"{value} {unit}".strip()] if value is not None else []
                said += [f"{cat.class_words(k)} {v}" for k, v in sorted(held.items())]
                if said:
                    out.setdefault(key, []).append(", ".join(said)[:200])
        return out

    # ------------------------------------------------------------------ registers
    async def find_record(self, name: str) -> Dict[str, Any]:
        """One record by name or id, in whichever register holds it."""
        name = reg.without_that(name)
        book, _classes = await self._book()
        register = book.register_called(name)
        if register:
            # The name of a register is not in any of its rows: "no record named
            # CoordinationFunction exists" was said of a register of 14 (BUG-1948).
            rows = await self.query_records(register)
            return {"note": f"'{name}' is a register and not one record; its rows follow", **rows}
        hits = book.find(name)
        if not hits:
            place = await self._a_place_by_that_name(name, book)
            if place:
                return place
            return {
                "status": NOT_FOUND,
                "note": f"no register holds a record named '{name}'",
                "registers_held": book.held(),
            }
        best = [r for r, fit in hits if fit == hits[0][1]]
        missing = [] if hits[0][1] >= 1.0 else book.words_missing(name, best[0])
        if missing:
            # The names only. With the fields, "the biomass boiler" of a building that has
            # none was given the gas boiler's service date.
            return {
                "status": NOTHING_MATCHED,
                "note": f"no record by that name: none says {' or '.join(repr(w) for w in missing)}",
                "other_records_with_a_name_like_it": [
                    f"{r.label or r.id} ({r.register})" for r, _ in hits
                ],
                "hint": "these are other things unless the question's words mean one of them",
            }
        result: Dict[str, Any] = {
            "status": OK,
            "match": "exact" if hits[0][1] >= 1.0 else "closest names, check it is the one asked",
            "records": [book.shown(r) for r in best[:3]],
        }
        if best[0].register == tariffs.REGISTER:
            held, today = book.rows.get(tariffs.REGISTER) or [], self._to_local(self._now())[:10]
            result.update(tariffs.still_in_use(tariffs.REGISTER, held, today))
        others = [f"{r.label or r.id} ({r.register})" for r, _ in hits if r not in best[:3]]
        if others:
            result["other_names_like_it"] = others
        # "When was it last inspected?" was answered with the time its status was observed: the
        # examination is in a register whose rows do not carry the thing's name (BUG-1882).
        kinds = [h for h in book.holding(name, {r.register for r in best}) if "where" in h]
        if kinds:
            # "Fire door" is a kind of thing and not one record: a second register holds four, one
            # of them defective, and only the first register's was given.
            result["other_registers_that_hold_it"] = kinds
        also = book.saying(name, {r.register for r in best[:3]} | {h["register"] for h in kinds})
        if also:
            result["newest_of_other_registers_that_say_it"] = also
        if len(best) == 1:
            linked = book.linked_to(best[0])
            if linked:
                result["linked_records"] = [r.shown() for r in linked]
        return self._of_the_period_asked(result, "records")

    async def _a_place_by_that_name(self, name: str, records: Any) -> Optional[Dict[str, Any]]:
        """A room or a floor asked for as a record: what it is, and the records that name it.

        "Who looks after it?", of the room in a work order, was answered that the building
        model holds no such room (BUG-1894).
        """
        match = (await self._map()).resolve(name)
        if match.status != cat.FOUND or not (match.main and match.main.iri):
            return None
        place = match.main
        rows = suitable.records_about([place], records).get(place.iri, [])
        note = f"'{name}' is a place in the building and not a record"
        if not rows:
            note += "; no register holds a record that names it, so nobody is recorded for it"
        return {
            "status": OK if rows else NOTHING_MATCHED,
            "place": {"name": place.label or place.said, "kind": place.kind, "floor": place.floor},
            "note": note,
            **({"records_that_name_it": [r.shown() for r in rows[:5]]} if rows else {}),
        }

    async def query_records(
        self,
        register: str,
        where: Optional[Dict[str, Any]] = None,
        date_from: str = "",
        date_to: str = "",
        date_field: str = "",
        count_by: str = "",
        sort_by: str = "",
        newest_first: bool = False,
    ) -> Dict[str, Any]:
        """Rows of one register, filtered and counted here."""
        got = await self._rows_of(
            register, where, date_from, date_to, date_field, count_by, sort_by, newest_first
        )
        if any(_MARKED_LATE_RE.search(str(v)) for v in (_conditions(where) or {}).values()):
            from orchestrator.services.agent import due

            got.update(await due.beside_a_mark(self))
        over = [
            v for k, v in (_conditions(where) or {}).items() if str(k).lower().endswith("status")
        ]
        if any(_MARKED_OVER_RE.match(str(v).strip()) for v in over):
            self._with_those_that_ended(got, (await self._book())[0])
        return got

    def _with_those_that_ended(self, got: Dict[str, Any], book: Any) -> None:
        """Beside the rows marked as expired, those whose own end has gone by and are not.

        "Show me every contract that has already expired" gave the two that somebody had marked,
        of six, and "which of them are still marked active?" was then "none" (BUG-2438).
        """
        today = self._to_local(self._now())[:10]
        rows = []
        for row in book.rows.get(str(got.get("register") or "")) or []:
            fields = row.shown()
            state = next((str(v) for k, v in fields.items() if k.lower().endswith("status")), "")
            ended = reg.ended_on(row.fields, today)
            if ended and not _MARKED_OVER_RE.match(state.strip()):
                what = reg._what_it_is_of(row).get("what") or fields.get("name") or ""
                # The whole row: given its end alone, the model wrote days it began of its own.
                rest = {k: v for k, v in fields.items() if not k.lower().endswith("status")}
                line = {"id": row.id, "name": what, **rest, "ended_on": ended, "marked_as": state}
                rows.append({k: v for k, v in line.items() if v})
        if not rows:
            return
        rows.sort(key=lambda r: r["ended_on"])
        marked = int(got.get("matched") or 0) if got.get("status") == OK else 0
        held = dict(got)
        got.clear()
        got["status"] = OK
        got["ended_in_all"] = marked + len(rows)
        got["read_first"] = (
            "'matched' counts only the rows somebody marked as expired. Those in "
            "ended_as_well_whatever_their_status have passed their own end date too, so they have "
            "expired and their status was not changed: name both, each with the day it ended, and "
            "say which are still marked otherwise"
        )
        got["ended_as_well_whatever_their_status"] = rows[:_ENDED_SHOWN]
        if len(rows) > _ENDED_SHOWN:
            got["ended_as_well_not_listed"] = len(rows) - _ENDED_SHOWN
        got.update({k: v for k, v in held.items() if k != "status"})

    async def _rows_of(
        self,
        register: str,
        where: Optional[Dict[str, Any]],
        date_from: str,
        date_to: str,
        date_field: str,
        count_by: str,
        sort_by: str,
        newest_first: bool,
    ) -> Dict[str, Any]:
        """``query_records`` for the rows alone."""
        conditions = _conditions(where)
        if conditions is None:
            return {
                "status": BAD_ARGUMENTS,
                "error": '\'where\' is an object of field name -> value, e.g. {"status": "open"}',
            }
        unread = _unreadable(conditions)
        if unread:
            return unread
        # A model fills an argument it does not need with the word "none".
        count_by, sort_by, date_field, date_from, date_to = (
            "" if str(x or "").strip().lower() in ("none", "null", "n/a", "any") else str(x or "")
            for x in (count_by, sort_by, date_field, date_from, date_to)
        )
        book, classes = await self._book()
        chosen, how, others = self._choose_register(str(register), book, classes)
        if chosen is None:
            return {
                "status": NOTHING_MATCHED,
                "rows": [],
                "note": f"no register is called '{register}'",
                **self._held_elsewhere(book, "", {"register": register}),
                "registers_held": book.held(),
            }
        date_from, date_to = _any_time_is_no_period(date_from, date_to)
        rows = every = book.rows.get(chosen, [])
        base = {
            "register": chosen,
            "register_title": book.titles.get(chosen, chosen),
            "rows_in_register": len(rows),
            "chosen_because": how,
        }
        if others:
            base["other_registers"] = others
        # As the model put them: "date" is any date to it, and is not this register's completedDate.
        about = [f for f in (count_by, sort_by, date_field) if f]
        conditions = await self._between_floors(conditions, every)
        logged = await self._from_the_log(base, conditions, date_from, date_to, about, count_by)
        if logged:
            key = book.date_field(every, date_field)
            own = book.between(every, key, date_from, date_to) if key else []
            if len(own) < logged["started_in_the_period"]:
                return logged
        notes: List[str] = []
        for key, value in conditions.items():
            kept = book.rows_where(rows, key, value)
            if not kept.rows and _NO_VALUE_RE.match(str(value)):
                # {"coveredScope": "?"} is a wish to see the field, and not a value to look for.
                notes.append(f"'{value}' is no value of '{key}', so no row was left out for it")
                continue
            now_here = datetime.fromisoformat(self._to_local(self._now()))
            months = [] if kept.rows else another_period.held_instead(rows, key, value, now_here)
            if months:
                rest = {k: v for k, v in conditions.items() if k != key}
                got = await self._rows_of(register, rest, "", "", "", "", "", False)
                return another_period.of_other_months(got, value, months, NOTHING_MATCHED)
            if kept.note:
                notes.append(kept.note)
            if not kept.rows:
                return {
                    **base,
                    "status": NOTHING_MATCHED,
                    "matched": 0,
                    **(await self._unfinished_in_the_log(base, conditions, date_from, date_to)),
                    # Looked for by the word "overdue", which no register has to hold.
                    **self._past_due(book, rows),
                    **self._hold_now(book, rows, date_to),
                    "rows": [],
                    "note": "; ".join(notes) or f"no row has '{value}' in '{key}'",
                    **self._held_elsewhere(book, chosen, conditions),
                    "fields": book.fields_of(chosen),
                }
            rows = kept.rows
        # "What are we doing to improve?", after two questions that name no time either, was looked
        # up for this year: one target of eight, and "no other is recorded".
        # "Anything to worry about in the contracts?", after three questions of last month's costs,
        # was looked up for 2026: of another register, the month of the one before says nothing.
        before = {self._choose_register(r, book, classes)[0] for r in self.registers_before}
        same = not self.registers_before or chosen in before
        said_so_far = self.in_full or (self.asked_before if same else self.question)
        never_said_when = _names_no_period(self.question) and (
            self.alone or _names_no_period(said_so_far)
        )
        if (date_from or date_to) and len(rows) <= MAX_ROWS:
            if never_said_when:
                # "Has any change invalidated an evacuation arrangement?" was looked up for this
                # month alone, and two of the three that are not in order were missed (BUG-1938).
                notes.append("the question names no period, so the rows of every date are given")
                date_from = date_to = ""
        months = another_period.held_outside(rows, date_from, date_to)
        if (date_from or date_to) and months:
            got = await self._rows_of(register, conditions, "", "", "", "", "", False)
            of = date_from[:7] if date_from[:7] == date_to[:7] else f"{date_from} to {date_to}"
            return another_period.of_other_months(got, of, months, NOTHING_MATCHED)
        if date_from or date_to:
            key = self._date_that_all_have(book, rows, date_field, notes)
            of_the_months = [] if key else another_period.held_inside(rows, date_from, date_to)
            if of_the_months:
                rows, date_from, date_to = of_the_months, "", ""
        if date_from or date_to:
            if not key:
                return {
                    **base,
                    "status": BAD_ARGUMENTS,
                    "error": "this register holds no dates, so a period cannot be applied to it. "
                    "If the question names no period, call again without dates",
                    "fields": book.fields_of(chosen),
                }
            dated = sorted(d for d in (reg.as_date(r.fields.get(key, "")) for r in rows) if d)
            of_any_date, undated = len(rows), rows
            rows = book.between(rows, key, date_from or None, date_to or None)
            if not rows and dated and never_said_when:
                # "Is there unusual access late at night?" was looked up for this month in a log
                # that ends three months ago, and "none" was told of all of it.
                rows, date_from, date_to = undated, "", ""
                notes.append(
                    f"none in the dates you gave, and the question names no period, so all rows "
                    f"are given: they run {dated[0]} to {dated[-1]}, which the answer must say. "
                    "To choose rows by their hour or by two fields, use query_tables"
                )
            running = book.running_into(undated, key, date_from) if date_from else []
            if running:
                # The closure that began yesterday is no row "from today", and it is on.
                base["began_before_this_period_and_run_into_it"] = running
            today = self._to_local(self._now())[:10]
            if date_from[:10] >= today and _ASKS_WHAT_ENDS_RE.search(self.question or ""):
                base.update(book.just_over(undated, key, today))
            if not rows:
                base.update(_open_from_before(book, undated, key, date_from))
                if self._reaches_now(date_to) and "open_from_before_this_period" not in base:
                    before = book.states_of(undated)
                    if before:
                        # "What is unavailable now?" was looked up as the states dated today:
                        # none, so nothing was said to be out of use (BUG-1941).
                        before["read_this"] = (
                            "no state was recorded in that period, and one recorded before it "
                            "holds until a later record changes it: answer from these, with the "
                            "dates they were recorded"
                        )
                        base["recorded_before_this_period"] = before
            notes.append(f"dated by '{key}'")
            if len(rows) < of_any_date:
                base["matched_on_any_date"] = of_any_date
            if len(dated) < of_any_date:
                notes.append(f"{of_any_date - len(dated)} rows hold no '{key}' and are not counted")
            if dated and not rows:
                # Said here, or the model reads an empty period as an empty register.
                notes.append(f"none in that period; its dates run {dated[0]} to {dated[-1]}")
                if dated[-1][:10] < (date_from or date_to)[:10]:
                    # "Any accidents recently?" was told that there were none this month, of a
                    # log whose last is three months old. The last ones are the answer.
                    base["the_newest_there_are"] = book.newest(undated)
                if _has_ended(dated, date_from):
                    base["nothing_recorded_after"] = dated[-1][:10]
                    notes.append(
                        "nothing at all was recorded after that, so it does not show whether "
                        "anything happened in the period asked about: say so"
                    )
                now = self._to_local(self._now())
                if dated[-1] < str(now)[: len(dated[-1])] and _NEXT_FIELD_RE.search(key):
                    notes.append(
                        "a next or due date that has passed is overdue, not absent: call again "
                        "without dates for the thing asked about and give the date it holds"
                    )
        by = book.field_named(every, sort_by) if sort_by else ""
        if by or newest_first or reg.any_date(sort_by):
            by = by or book.date_field(rows)
            rows = sorted(rows, key=lambda r: r.value(by), reverse=bool(newest_first))
        result: Dict[str, Any] = {
            **base,
            "status": OK if rows else NOTHING_MATCHED,
            "matched": len(rows),
        }
        if notes:
            result["note"] = "; ".join(notes)
        if count_by:
            # Named in the whole register: a filter that kept no row does not remove a field.
            real = book.field_named(every, count_by)
            if real:
                counts: Dict[str, int] = {}
                for r in rows:
                    held = r.value(real) or "(not recorded)"
                    counts[held] = counts.get(held, 0) + 1
                result["count_by"] = real
                result["counts"] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:40])
            else:
                # The rows were asked for as well. Refused, with a few values of each field as
                # help, the values were given as the answer (BUG-1959).
                result["not_counted"] = (
                    f"this register has no field '{count_by}'; its fields are "
                    + ", ".join(sorted({k for r in every for k in r.fields}))
                )
        result.update(await self._unfinished_in_the_log(base, conditions, date_from, date_to))
        result.update(book.states_of(rows))
        result.update(self._past_due(book, rows))
        result.update(self._hold_now(book, rows, date_to))
        result.update(self._how_current(book, every))
        result.update(book.over_budget(rows))
        result.update(book.spent_most(rows))
        result.update(book.below_their_minimum(every))
        if any(reg.MONEY_RE.search(k) for r in rows[:5] for k in r.fields):
            result["amounts_are_in"] = await self._currency()
        result.update(tariffs.still_in_use(chosen, every, self._to_local(self._now())[:10]))
        sums = book.totals(rows)
        if sums:
            result["totals"] = {**sums, "of_rows": len(rows)}
            result.update(book.against_budget(sums))
            by = str(result.get("count_by") or "")
            groups = {r.value(by) or "(not recorded)" for r in rows} if by else set()
            if 1 < len(groups) <= _GROUPS_ADDED_UP:
                result["totals_by_group"] = {
                    g: book.totals(its) or {k: its[0].fields.get(k, "") for k in sums}
                    for g in sorted(groups)
                    for its in [[r for r in rows if (r.value(by) or "(not recorded)") == g]]
                }
            result["totals_say"] = (
                "worked out here from every row matched, so add nothing up: give the total with "
                "what it is made of and the period its rows are for"
            )
        result["rows"] = [r.shown() for r in rows[:MAX_ROWS]]
        result["rows_shown"] = min(len(rows), MAX_ROWS)
        document = reg.date_of_the_document(every)
        if document:
            result["register_is_dated"] = document
            result["rows"] = [
                {k: v for k, v in r.items() if k != "effectiveFrom"} for r in result["rows"]
            ]
        if self.making:
            result["_every_row"] = [r.shown(as_stored=True) for r in rows]
        if len(rows) <= _HOLD_ROWS and _ASKS_HOW_OLD_RE.search(f"{self.question} {self.in_full}"):
            for shown, row in zip(result["rows"], rows):
                ages = reg.ages_of(row, self._to_local(self._now()))
                if document:
                    # "The boiler was installed 27 days ago" was the age of the register.
                    ages.pop("effectiveFrom", None)
                if ages:
                    shown["so_long_ago"] = ages
        if not rows:
            result["hint"] = "if the question names one particular thing, use find_record"
        return self._of_the_period_asked(result, "rows")

    def _how_current(self, book: reg.Registers, every: Sequence[reg.Record]) -> Dict[str, Any]:
        """How long ago a register's newest row is, when it is asked how current the figures are.

        "Is that up to date?", of cost lines that end in August, was told in December: "Yes, the
        totals are calculated from every row" (BUG-2149).
        """
        if not question_notes.asks_how_current(self.question):
            return {}
        today = self._to_local(self._now())[:10]
        newest = book.newest_day(every, today)
        if not newest:
            return {}
        ago = (datetime.fromisoformat(today) - datetime.fromisoformat(newest)).days
        return {"newest_row_of_this_register": {"dated": newest, "days_ago": ago, "today": today}}

    def _of_the_period_asked(self, result: Dict[str, Any], key: str) -> Dict[str, Any]:
        """The result, with rows that are all of other months than the one asked about set aside."""
        now = datetime.fromisoformat(self._to_local(self._now()))
        asked = self.in_full or self.question
        return another_period.set_aside(result, key, asked, now, NOTHING_MATCHED)

    async def _between_floors(
        self, conditions: Dict[str, Any], rows: Sequence[reg.Record]
    ) -> Dict[str, Any]:
        """The two ends of a route as the register holds them: floors, the pair in its own order.

        "How do I get to 0.01 from the third floor?" was answered with the route from level 3 to
        level 4. The register lists each pair once, from the lower floor, and no room.
        """
        ends = [k for k in conditions if _AN_END_RE.fullmatch(str(k))]
        if not ends:
            return conditions
        out = dict(conditions)
        for key in ends:
            said = str(out[key]).strip()
            number = int(said) if re.fullmatch(r"-?\d+", said) else cat.floor_number(said)
            if number is None:
                main = (await self._map()).resolve(said).main
                number = main.floor if main is not None else None
            if number is not None:
                out[key] = str(number)
        if len(ends) == 2:
            one, other = ends

            def held(a: str, b: str) -> bool:
                return any(
                    str(r.fields.get(one)) == a and str(r.fields.get(other)) == b for r in rows
                )

            if not held(out[one], out[other]) and held(out[other], out[one]):
                out[one], out[other] = out[other], out[one]
        return out

    def _date_that_all_have(
        self, book: reg.Registers, rows: Sequence[reg.Record], named: str, notes: List[str]
    ) -> str:
        """The field a period is applied to: not one that leaves out rows nobody asked to leave out.

        "How many incidents since September?" was dated by completedDate, which the two that are
        still open do not have: two were counted, of four.
        """
        key, wide = book.date_field(rows, named), book.date_field(rows)
        if not key or key == wide or not self.question:
            return key

        def dated(name: str) -> int:
            return sum(1 for r in rows if reg.as_date(r.fields.get(name, "")))

        asked = reg.plain(self.question)
        about = [w for w in reg.words(key) if w not in ("date", "day", "time", "at", "on")]
        if dated(key) >= dated(wide) or any(w[:5] in asked for w in about):
            return key
        notes.append(
            f"'{key}' is held by {dated(key)} of the {len(rows)} rows, so '{wide}' was used, "
            "which more of them have"
        )
        return wide

    def _past_due(self, book: reg.Registers, rows: Sequence[reg.Record]) -> Dict[str, Any]:
        """The rows past their due date, for a question whose answer depends on it."""
        # "The biggest risks" were given with two that a register calls "due", as due "in the next
        # months": their days had passed two and three months before.
        called_due = any(re.match(r"due\b", v, re.I) for r in rows for v in r.fields.values())
        if self.question and not (_ASKS_IF_DUE_RE.search(self.question) or called_due):
            return {}
        return book.past_due(rows, self._to_local(self._now()))

    def _hold_now(
        self, book: reg.Registers, rows: Sequence[reg.Record], date_to: str
    ) -> Dict[str, Any]:
        """Which of the rows hold now, for a question that is not about a period gone by."""
        if len(rows) > _HOLD_ROWS or not self._reaches_now(date_to):
            return {}
        return book.in_force(rows, self._to_local(self._now()))

    def _reaches_now(self, date_to: str) -> bool:
        """Whether a period ends today or later, or has no end."""
        return not date_to or str(date_to)[:10] >= self._to_local(self._now())[:10]

    @staticmethod
    def _held_elsewhere(
        book: reg.Registers, chosen: str, conditions: Dict[str, Any]
    ) -> Dict[str, Any]:
        """The registers that do hold the thing a filter named, when the one searched has none."""
        for key, value in conditions.items():
            if _PLACE_FIELD_RE.search(str(key)) or _STATUS_FIELD_RE.fullmatch(str(key)):
                continue
            if not re.search(r"[a-z]{3}", str(value), re.IGNORECASE):
                continue
            if chosen and book.rows_where(book.rows.get(chosen, []), key, value).rows:
                continue
            held = book.holding(str(value), {chosen})
            if held:
                return {
                    "other_registers_that_hold_it": held,
                    "read_next": f"this register has no '{value}' and those do: 'none' is not "
                    "the answer until query_records has read them",
                }
        return {}

    async def _unfinished_in_the_log(
        self, base: Dict[str, Any], conditions: Dict[str, Any], start: str = "", end: str = ""
    ) -> Dict[str, Any]:
        """What the live log holds as not finished now, beside a register of the same thing.

        "List the open work orders" was answered with the four open rows of a register of 34,
        and nothing said that the building's log holds many more (BUG-1858). Asked next for
        "just the high priority ones" it gave the register's one, with 60 in the log (BUG-1917).
        """
        kind = _event_kind(base["register_title"]) or _event_kind(base["register"])
        if start or end or kind not in ("work order", "outage") or self._events is None:
            return {}
        places = [str(v) for k, v in conditions.items() if _PLACE_FIELD_RE.search(str(k))]
        rest = {
            k: v
            for k, v in conditions.items()
            if not _PLACE_FIELD_RE.search(str(k)) and not _STATUS_FIELD_RE.search(str(k))
        }
        if len(places) > 1:
            return {}
        now = self._to_local(self._now())[:16].replace(" ", "T")
        found = await self.query_events(kind, now, now, places[0] if places else "", rest)
        still = int(found.get("still_running_from_before") or 0)
        if found.get("status") != OK or not still:
            return {}
        return {
            "also_in_the_live_log": {
                "not_finished_now": still,
                **({"only_those_with": rest} if rest else {}),
                "by_status": found.get("running_by_status") or {},
                **{k: found[k] for k in ("unfinished_by_priority",) if k in found},
                "note": "kept apart from this register, so give both counts; query_events lists "
                "them with their places",
            }
        }

    async def _from_the_log(
        self,
        base: Dict[str, Any],
        conditions: Dict[str, Any],
        start: str,
        end: str,
        about: Sequence[str],
        count_by: str = "",
    ) -> Optional[Dict[str, Any]]:
        """The live log's answer for a period, when the register is also kept as a log.

        Bookings and work orders exist twice: a short document that lists some, and the log
        that holds them all. "How many work orders were raised that week?" was answered from
        the document, as none, while the log held 89 (part B, 25 December). The log holds a
        place, a start, an end and a status: a question that filters, counts or dates by
        anything else (the contractor, the due date) stays with the register.
        """
        kind = _event_kind(base["register_title"]) or _event_kind(base["register"])
        if not (kind and self._events is not None and start and end):
            return None
        if any(not _LOGGED_FIELD_RE.search(field) for field in about):
            return None
        places = [str(v) for k, v in conditions.items() if _PLACE_FIELD_RE.search(str(k))]
        states = [str(v) for k, v in conditions.items() if _STATUS_FIELD_RE.search(str(k))]
        rest = {
            k: v
            for k, v in conditions.items()
            if not _PLACE_FIELD_RE.search(str(k)) and not _STATUS_FIELD_RE.search(str(k))
        }
        if max(len(places), len(states)) > 1:
            return None
        counts = r"priority|trade|status|room|floor|place"
        counted = count_by if re.search(counts, count_by, re.I) else ""
        # A day alone is the whole day. "2026-12-25 23:59" is a time already: given another one
        # it could not be read, and nine open work orders became none (BUG-1888).
        begin = f"{start}T00:00" if _A_DAY_RE.match(str(start)) else str(start)
        finish = f"{end}T23:59" if _A_DAY_RE.match(str(end)) else str(end)
        place = places[0] if places else ""
        found = await self.query_events(kind, begin, finish, place, rest, counted)
        if found.get("status") != OK:
            return None  # also when the log has no such field
        if states:
            asked = states[0].strip().lower()
            began = (found.get("by_status") or {}).get(asked, 0)
            if not began:
                return None  # another word for a state: the register may use it
            found["with_the_status_asked"] = {
                "status": asked,
                "started_in_the_period": began,
                "still_running_from_before": (found.get("running_by_status") or {}).get(asked, 0),
            }
            # Read again for that status: the rows above are the first page of every status, and
            # of 129 open work orders one was listed (BUG-1925).
            of_it = await self.query_events(
                kind, begin, finish, place, {**rest, "status": asked}, counted
            )
            for key in ("rows", "rows_shown", "rows_in_all", "rows_not_shown", "rows_are"):
                found.pop(key, None)
                if key in of_it:
                    found[key] = of_it[key]
        found["read_from"] = (
            f"the live log of {kind}s, which holds more than the register '{base['register']}' "
            f"({base['rows_in_register']} rows)"
        )
        return found

    @staticmethod
    def _choose_register(
        asked: str, book: reg.Registers, classes: Sequence[Any]
    ) -> Tuple[Optional[str], str, List[str]]:
        """(the register, how it was chosen, other candidates): its own name, then the scored
        vocabulary the register lane uses. Never a substring of a class name (BUG-1748)."""
        from orchestrator.services import record_registry as rr

        want = "".join(reg.words(asked))
        stem = re.sub(r"s$", "", want)
        for name, title in book.titles.items():
            forms = {"".join(reg.words(name)), "".join(reg.words(title))}
            if want in forms or stem in {re.sub(r"s$", "", f) for f in forms}:
                if name in book.rows:
                    return name, "the register was named", []
        ranked = [
            c.local_name for _, c in rr.rank_record_classes(asked, list(classes))
            if c.local_name in book.rows
        ]  # fmt: skip
        if not ranked:
            # A whole word of one register's name, never part of a word (BUG-1748).
            stems = {re.sub(r"s$", "", w) for w in reg.words(asked)}
            named = [
                name
                for name, title in book.titles.items()
                if name in book.rows
                and stems
                and stems <= {re.sub(r"s$", "", w) for w in reg.words(name) + reg.words(title)}
            ]
            if len(named) == 1:
                return named[0], "the only register with that word in its name", []
            return None, "", named[:5]
        return ranked[0], "the words asked for fit this register best", ranked[1:5]

    # ------------------------------------------------------------------ the live log
    async def _in_a_register(
        self, kind: str, start: Any, end: Any, place: str, where: Any, count_by: str
    ) -> Optional[Dict[str, Any]]:
        """The rows of a register asked for as if they were logged events, or None.

        A closure, an accident or a fire drill is an event to a person, and a register here. The
        lookup was refused with "it is in a register", and a model call went on asking again.
        """
        found = await self.query_records(
            kind,
            where=where,
            date_from=str(start or "")[:10],
            date_to=str(end or "")[:10],
            count_by=count_by,
        )
        if found.get("status") not in (OK, NOTHING_MATCHED) or not found.get("register"):
            return None
        said = f"{kind} is a register here and not a live log; its rows are read"
        if place and not cat._WHOLE_RE.match(str(place)):
            said += f" for every place: keep to those of {place}"
        found["note"] = "; ".join(filter(None, [said, str(found.get("note") or "")]))
        return found

    async def query_events(
        self,
        kind: str,
        start: str,
        end: str,
        place: str = "",
        where: Optional[Dict[str, Any]] = None,
        count_by: str = "",
    ) -> Dict[str, Any]:
        """Bookings, work orders, arrivals or outages logged in a period."""
        got = await self._in_the_log(kind, start, end, place, where, count_by)
        if got.get("status") in (OK, NO_ROWS) and got.get("kind") == "booking":
            # Rooms without a booking were offered for a day the building was shut.
            got = {"status": got.pop("status"), **await self._closed_then(start, end), **got}
            got.update(await self._nothing_booked(start, end, place))
            beside = await self._booked_and_empty(start, end, place)
            if beside:
                rest = {k: v for k, v in got.items() if k not in ("status", "read_first")}
                got = {"status": OK, "read_first": booked_empty.FIRST, **beside, **rest}
        return got

    async def _booked_and_empty(self, start: str, end: str, place: str) -> Dict[str, Any]:
        """The rooms booked now beside the people in them, when that is what is asked."""
        asked = self.in_full or self.question or ""
        if not (booked_empty.asked(asked) or booked_empty.asks_why(asked)):
            return {}
        window = self._window(start, end, moment="at")
        if isinstance(window, dict) or not window[0] <= self._now() <= window[1] + _A_MOMENT:
            return {}
        book = await self._map()
        rooms = self._rooms_asked(book, place)
        above = await upstairs.floors(self) if upstairs.said(asked) else []
        rooms = [r for r in rooms if r.floor in above] if above else rooms
        if not rooms:
            return {}
        found = await booked_empty.look(self, book, rooms, self._to_local(self._now())[:16])
        if above and found.get("booked_now"):
            of = "the floors above the ground floor: " + ", ".join(f"floor {n}" for n in above)
            found["booked_now"] = {"of": of, **found["booked_now"]}
        return found

    def _rooms_asked(self, book: cat.Catalogue, place: str) -> List[cat.Place]:
        """The rooms of a kind, a floor or the building that a lookup was given; [] for one room."""
        rooms = self._rooms_called(book, place)
        if rooms:
            return rooms
        main = book.resolve(place).main if place else None
        if place and (main is None or main.kind not in ("floor", "building")):
            return []
        on = main.floor if main is not None and main.kind == "floor" else None
        return [r for r in book.rooms_on(on) if not suitable.not_for_people(r)]

    async def _nothing_booked(self, start: str, end: str, place: str) -> Dict[str, Any]:
        """The rooms with nothing booked or timetabled in a period, when that is what is asked.

        The bookings themselves name the rooms that are taken. Left to work out the others, the
        model named nine of thirteen.
        """
        if not asks_only_what_is_free(self.in_full or self.question or ""):
            return {}
        rooms = self._rooms_asked(await self._map(), place)
        if not rooms:
            return {}
        need = await self._need_of_being_free(rooms, start, end)
        if isinstance(need, dict) or not need.met:
            return {}
        free = [r for r in rooms if need.met.get(r.iri)]
        named = {"rooms": [r.said for r in free]} if len(free) <= suitable.NAMED else {}
        return {
            "rooms_with_nothing_booked": {
                "how_many": len(free),
                "of": len(rooms),
                **(named or {"per_floor": _per_floor(free)}),
            }
        }

    async def _in_the_log(
        self,
        kind: str,
        start: str,
        end: str,
        place: str,
        where: Optional[Dict[str, Any]],
        count_by: str,
    ) -> Dict[str, Any]:
        """``query_events`` without the closures of the period."""
        if self._events is None:
            return {
                "status": NOTHING_MATCHED,
                "note": "this building has no live log of bookings, work orders or arrivals",
            }
        kind = _event_kind(kind) or _kind_meant(kind) or str(kind)
        event = _EVENT_KINDS.get(kind)
        if event is None:
            held = await self._in_a_register(kind, start, end, place, where, count_by)
            if held:
                return held
            return {
                "status": BAD_ARGUMENTS,
                "error": f"kind is one of {list(_EVENT_KINDS)}; anything else that is scheduled "
                "or due is in a register: use find_record or query_records",
            }
        window = self._window(start, end, moment="at")
        if isinstance(window, dict):
            return window
        from orchestrator.services.datasource_registry import derive_point_uuid

        book = await self._map()
        wanted: List[cat.Place] = []
        said = ""
        of_kind = self._rooms_called(book, place)
        if of_kind:
            # "The meeting rooms" are 28 places and no one place. Asked of the building, the
            # bookings of its 130 other rooms were told as theirs (BUG-2164).
            wanted, said = of_kind, f"{place} ({len(of_kind)})"
            names_of = suitable.called(of_kind)
            if len(names_of) > 1:
                named = ", ".join(f"{n} called {name}" for name, n in names_of.items())
                said = f"{place} ({len(of_kind)}: {named})"
            match = cat.Match(cat.SEVERAL, place, candidates=of_kind)
        elif place:
            _book, match, stop = await self._place(place)
            if stop:
                return stop
            said = match.said
            if match.main and match.main.kind in ("floor", "building"):
                wanted = self._rooms_of(book, match) if match.main.kind == "floor" else []
            else:
                wanted = list(match.places)

        def _subject(local: str) -> str:
            return derive_point_uuid(self.building_id, "evt_subject", local)

        names = {_subject(p.local): p.said for p in book.places.values()}
        subjects = [_subject(p.local) for p in wanted] or None
        sql = self._events.build_overlap_window(
            event,
            window[0].strftime("%Y-%m-%d %H:%M:%S"),
            window[1].strftime("%Y-%m-%d %H:%M:%S"),
            subject_uuids=subjects,
            limit=5000,
        )
        res = await self._events.execute_query(sql) if sql else None
        if res is None or not getattr(res, "success", False):
            return {"status": FAILED, "error": "the log could not be read"}
        found = [dict(r) for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        floors = {_subject(p.local): p.floor for p in book.places.values()}
        for r in found if event == "booking" else ():
            # A store that calls a booking done from its first minute had the 150 that were
            # running told as finished.
            begun, over = (
                datetime.fromisoformat(v.replace(" ", "T")) if isinstance(v, str) else v
                for v in (r.get("start_dt"), r.get("end_dt"))
            )
            state = str(r.get("status") or "")
            if over and over > self._now() and _FINISHED_RE.match(state):
                if not state.lower().startswith("cancel"):
                    r["status"] = "to come" if begun and begun > self._now() else "running now"
        for r in found:
            at = str(r.get("subject_uuid"))
            r["_room"] = names.get(at, "")
            r["_floor"] = "" if floors.get(at) is None else f"floor {floors[at]}"
        conditions = _conditions(where)
        if conditions is None:
            return {
                "status": BAD_ARGUMENTS,
                "error": '\'where\' is an object of field name -> value, e.g. {"priority": "high"}',
            }
        unread = _unreadable(conditions)
        if unread:
            return unread
        count_by = "" if str(count_by or "").lower() in ("none", "null", "n/a") else str(count_by)
        unfinished = 0
        closed_only = False
        holds: Dict[str, List[str]] = {}
        in_part: Dict[str, List[str]] = {}
        if found and (conditions or count_by):
            named = {k: _logged_field(found, k) for k in [*conditions, *filter(None, [count_by])]}
            missing = [k for k, name in named.items() if not name]
            if missing:
                held = sorted({k for r in found for k in _attrs_of(r)} | {"status"})
                return {
                    "status": BAD_ARGUMENTS,
                    "error": f"the log of {kind}s has no '{missing[0]}'; it holds {held}",
                }
            count_by = named.get(count_by, "")
            # Status last: "the open ones" is told how many are unfinished in any state.
            for key in sorted(conditions, key=lambda k: named[k] == "status"):
                if named[key] == "status":
                    unfinished = sum(
                        not _FINISHED_RE.match(str(r.get("status") or "")) for r in found
                    )
                asked = " ".join(str(conditions[key]).lower().split())
                if named[key] == "_floor":
                    asked = f"floor {self._floor_asked(asked)}"
                before = found
                found = _kept_as(before, named[key], conditions[key], asked)
                whole = bool(reg.tests_of(conditions[key])) or any(
                    _logged_as(r, named[key], asked) for r in found
                )
                if found and not whole and named[key] != "status":
                    names_kept = {_logged_value(r, named[key]) for r in found}
                    in_part[key] = sorted(names_kept)[:12]
                if named[key] == "status" and event in _ENDS and window[1] - window[0] >= _A_MOMENT:
                    closed_only = closed_only or _means_finished(asked)
                if before and not found:
                    held = Counter(_logged_value(r, named[key]) for r in before)
                    holds[key] = [v for v, _ in held.most_common(12) if v]
        # A record that BEGAN in the period is of the period; one still open from before it is
        # reported beside the total, because "how many this week" does not mean the backlog.
        # The closed ones of a month are those closed in it: of 64 closed in November, 28 had also
        # begun in it, and 28 was the answer (BUG-2012).
        found = _finished_in(found, window) if closed_only else found
        begun, running = [], []
        for r in found:
            started = r.get("start_dt")
            if isinstance(started, str):
                started = datetime.fromisoformat(started.replace(" ", "T"))
            if started is not None and (closed_only or started >= window[0]):
                begun.append((started, r))
            else:
                running.append((started, r))
        occupies = event in ("booking", "asset_outage")
        result: Dict[str, Any] = {
            "status": OK if begun or (running and occupies) else NO_ROWS,
            "kind": kind,
            "from": self._to_local(window[0]),
            "to": self._to_local(window[1] + timedelta(seconds=1)),
            **({"place": said} if said else {}),
            "started_in_the_period": len(begun),
            "still_running_from_before": len(running),
            "_series": ["events"],
        }
        if closed_only:
            del result["started_in_the_period"], result["still_running_from_before"]
            result["closed_in_the_period"] = len(begun)
            result["closed_means"] = "closed or completed in the period, whenever it was raised"
        if holds:
            result["the_log_holds_then"] = holds
        if event in _ENDS and window[1] - window[0] >= _A_MOMENT and not closed_only:
            over = _finished_in(found, window)
            result["finished_in_the_period"] = len(over)
            if over:
                result["status"] = OK
                result["finished_means"] = (
                    "closed or completed in the period, whenever it was raised: the figure for "
                    "'how many were closed'"
                )
        by_status: Dict[str, int] = {}
        people = 0

        def _row(started: Any, r: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "place": names.get(str(r.get("subject_uuid")), ""),
                "start": self._to_local(started),
                "end": self._to_local(r.get("end_dt")),
                "status": str(r.get("status") or ""),
                **_attrs_of(r),
            }

        rows = [_row(started, r) for started, r in begun]
        for (_, r), row in zip(begun, rows):
            state = str(r.get("status") or "")
            by_status[state] = by_status.get(state, 0) + 1
            if event == "access":
                people += int(row.get("count") or 1)
        whole = rows + [_row(started, r) for started, r in running if started]
        if event in _ENDS and window[0] <= self._now() <= window[1] and not closed_only:
            now = self._to_local(self._now())
            result.update(_not_finished_now(whole, now, by_room=bool(conditions)))
        if occupies and running and "not_finished_now_whenever_it_began" not in result:
            # "Is it free at 2pm?": a booking from 1 to 3 takes it, and began before the period.
            result["running_when_the_period_began"] = [
                _row(started, r) for started, r in running[:10] if started is not None
            ]
        if event == "booking" and len(wanted) >= 1 and match.main and match.main.kind == "room":
            free = await self._need_of_being_free([match.main], start, end)
            if isinstance(free, suitable.Need) and match.main.iri in free.met:
                result["free_for_the_whole_period"] = free.met[match.main.iri]
                result["because"] = free.shown[match.main.iri]
                if window[1] > self._now():
                    result["status"] = OK  # nothing booked in a period still to come is an answer
        if event == "access":
            result["arrivals"] = people
            came = [(row["start"], int(row.get("count") or 1)) for row in rows if row["start"]]
            result.update(_per_day(came, self._to_local(self._now()), result["from"]))
            result.update(_times_of_day(came))
            result["note"] = "arrivals are counted at the entrance; no person is identified"
        else:
            result["by_status"] = by_status
            if running:
                result["running_by_status"] = dict(
                    Counter(str(r.get("status") or "") for _, r in running)
                )
            result.update(_most_urgent(whole))
            result.update(_how_long([r for _, r in begun]))
            result.update(_listed(rows))
            if self.making:
                result["_every_row"] = list(rows)
        if conditions:
            result["only_those_with"] = conditions
        if in_part:
            result["taken_as"] = in_part  # the values that hold what was asked for in part
        if unfinished and not closed_only:
            result["unfinished_in_any_state"] = unfinished
        if count_by:
            # Of those that began then; at one moment, of those running at it.
            whenever = self._asks_for_all_that_are_open(event, conditions, window)
            only_begun = window[1] - window[0] >= _A_MOMENT and not whenever
            of = [r for _, r in (begun if only_begun else begun + running)]
            if whenever:
                result["counts_are_of"] = f"all {len(of)} of them now, whenever they began"
            counts: Counter = Counter()
            for r in of:  # a row of the arrivals is what was counted in some minutes
                each = int(_attrs_of(r).get("count") or 1) if event == "access" else 1
                counts[_logged_value(r, count_by) or "(not recorded)"] += each
            result["count_by"] = count_by.strip("_")
            result["counts"] = dict(counts.most_common(_COUNTED))
            if count_by == "_room" and of_kind:
                none = [p.said for p in of_kind if p.said not in counts]
                result["none_in_the_period"] = none[:_COUNTED]
            elif count_by == "_room" and event == "booking" and not wanted:
                result["counts_are_of"] = (
                    "rooms of every kind: for the meeting rooms, the labs or another kind, give "
                    "that kind as 'place'"
                )
            if len(counts) > _COUNTED:
                result["counts_not_shown"] = len(counts) - _COUNTED
            still = [r for r in of if not _FINISHED_RE.match(str(r.get("status") or ""))]
            if count_by.startswith("_") and running and len(of) == len(begun):
                still += [r for _, r in running if not _FINISHED_RE.match(str(r.get("status")))]
            if count_by.startswith("_") and still:
                # "Which rooms have open high-priority jobs?": sixty jobs, and five rooms named.
                open_in = Counter(_logged_value(r, count_by) or "(not recorded)" for r in still)
                result["unfinished_by_" + count_by.strip("_")] = dict(open_in.most_common(_COUNTED))
                result["unfinished_are"] = (
                    f"{len(still)} in {len(open_in)} {count_by.strip('_')}s, whenever they began: "
                    "for 'which rooms', name them all, those with the most first"
                )
        if result["status"] == NO_ROWS and running:
            result["note"] = (
                f"no {kind} started in this period, and {len(running)} from before are not finished"
            )
            if window[1] - window[0] < _A_MOMENT:
                result["status"] = OK  # "what is open now?" asks about these and not about today
        elif result["status"] == NO_ROWS:
            # The log can stop and start: an empty period is what the log holds, not what happened.
            where = f" in {said}" if said else ""
            began = "was closed" if closed_only else "started"
            result["note"] = (
                f"the log holds no {kind} that {began} in this period{where}; it can have gaps, "
                "so this does not prove that there was none"
            )
        if result["status"] == NO_ROWS and not (begun or wanted or conditions or closed_only):
            gap = await self._not_kept_then(event, kind, window)
            if gap:
                # The nought beside it was told as a count all the same.
                noughts = ("started_in_the_period", "finished_in_the_period", "by_status")
                for name in (*noughts, "rows", "rows_shown", "rows_in_all"):
                    result.pop(name, None)
                result.update(not_recorded=gap, note=gap)
        return result

    async def _not_kept_then(self, event: str, kind: str, window: Tuple[Any, Any]) -> str:
        """That weeks with nothing in a log are a gap in it, by the weeks on either side, or "".

        "0 work orders in November, 90 in December", of a log that was not kept in November.
        """
        length = window[1] - window[0]
        if length < timedelta(days=_A_GAP_DAYS) or window[1] > self._now():
            return ""
        held = []
        for first, last in (
            (window[0] - length, window[0]),
            (window[1], min(window[1] + length, self._now())),
        ):
            bounds = [t.strftime("%Y-%m-%d %H:%M:%S") for t in (first, last)]
            sql = self._events.build_overlap_window(event, *bounds, subject_uuids=None, limit=5000)
            res = await self._events.execute_query(sql) if sql else None
            rows = (getattr(res, "data", None) or []) if getattr(res, "success", False) else []
            held.append(sum(str(r.get("start_dt")).replace("T", " ") >= bounds[0] for r in rows))
        if max(held) < _KEPT_BESIDE_A_GAP:
            return ""
        return (
            f"the log holds no {kind} that started in these {length.days + 1} days, with {held[0]} in "
            f"as many days before and {held[1]} in those after: it was most likely not kept then. "
            f"Say that nothing is on record for that time, never that there were none or 0 {kind}s"
        )

    async def what_else_changed(
        self,
        place: str,
        quantity: str,
        start: str = "",
        end: str = "",
        compare_start: str = "",
        compare_end: str = "",
    ) -> Dict[str, Any]:
        """People, weather and bookings of a period beside another, for the reason of a reading."""
        from orchestrator.services.agent import reasons

        return await reasons.look(self, place, quantity, start, end, compare_start, compare_end)

    async def what_is_wrong_now(self, about: str = "everything") -> Dict[str, Any]:
        """What every record says is wrong at this moment: all of it, one kind, or the sensors."""
        from orchestrator.services.agent import wrong_now

        if re.search(r"\b(?:sensor|meter|instrument)s?\b", str(about or ""), re.IGNORECASE):
            return await wrong_now.sensors(self, str(about))
        return await wrong_now.look(self, str(about or ""))

    async def what_is_due(self, days_ahead: Any = 7, about: str = "") -> Dict[str, Any]:
        """What is overdue and what is due soon, over every register that holds a due date."""
        from orchestrator.services.agent import due

        return await due.look(self, days_ahead, about)

    async def what_changed(self, since: str, until: str = "") -> Dict[str, Any]:
        """What began, ended, was raised or fell due since a moment, in every record."""
        from orchestrator.services.agent import changed

        return await changed.look(self, since, until)

    async def what_is_usual(
        self,
        quantity: str,
        days: str = "every day",
        from_time: str = "",
        to_time: str = "",
        place: str = "",
        of: str = "",
        kind: str = "",
        lowest: bool = False,
        top: Any = 5,
    ) -> Dict[str, Any]:
        """What a quantity normally is on a kind of day, for a place or over rooms or floors."""
        from orchestrator.services.agent import usual

        if _ONLY_A_FLOOR_RE.match(str(kind or "")):
            # 344 people are usual on floor 3 of an afternoon. With "floor 3" as the kind of room
            # the answer was 0.94, those of the telecoms room named after its floor (BUG-2377).
            place, kind = place or kind, ""
        return await usual.look(
            self, quantity, days, from_time, to_time, place, of, kind, bool(lowest), top
        )

    async def find_spikes(
        self, quantity: str, place: str = "the building", start: str = "", end: str = ""
    ) -> Dict[str, Any]:
        """The sudden rises of a quantity, each place held against itself (``spikes.look``)."""
        from orchestrator.services.agent import spikes

        return await spikes.look(self, quantity, place, start, end)

    async def is_it_running(self, what: str) -> Dict[str, Any]:
        """Whether the machines that ``what`` names run now (``running.look``)."""
        from orchestrator.services.agent import running

        return await running.look(self, what)

    async def query_tables(self, sql: str) -> Dict[str, Any]:
        """The rows one SELECT gives over the registers, the logs and the rooms."""
        from orchestrator.services.agent import tables

        return await tables.look(self, sql)

    async def about_this_building(self) -> Dict[str, Any]:
        """The facts the building states about itself, with its floors and rooms counted."""
        from orchestrator.services.agent import about

        return await about.look(self)

    async def what_can_be_done(self) -> Dict[str, Any]:
        """What the assistant can and cannot do here, from the building's own files."""
        from orchestrator.services.agent import abilities

        return await abilities.look(self)

    async def what_is_measured(self, about: str = "", place: str = "") -> Dict[str, Any]:
        """The quantities with stored readings: how many sensors, where, and since when."""
        return await measured.look(self, about, place)

    # ------------------------------------------------------------------ documents and topics
    async def search_documents(self, query: str) -> Dict[str, Any]:
        """Passages of the building's documents."""
        if self._documents is None:
            return {"status": FAILED, "error": "document search is not available"}
        # By section: the pieces below are cut every 400 words and shown by their first 900
        # characters, and the line that answered stood further down (BUG-2161).
        sections = await self._sections(query)
        hits = await self._documents(query)
        found_in = self._cut_by_section(sections) | {str(h.get("doc_name") or "") for h in hits}
        if sections:
            hits = [h for h in hits if h.get("doc_name") not in self._cut_by_section(sections)]
        if not hits and not sections:
            return {
                "status": NOTHING_MATCHED,
                "passages": [],
                "note": f"no document passage matches '{query}'",
            }
        book, _classes = await self._book()
        tables = book.written_in(sorted(found_in))
        return {
            "status": OK,
            **(
                {
                    "registers_in_these_documents": tables,
                    "read_next": "a passage shows only some rows of a register: say nothing of "
                    "'all' or 'none' from it, and read the register with query_records",
                }
                if tables
                else {}
            ),
            "passages": sections
            + [
                {
                    "document": h.get("doc_name", ""),
                    "score": round(float(h.get("score", 0)), 3),
                    "text": str(h.get("text", ""))[:900],
                }
                for h in hits
            ],
        }

    async def _sections(self, query: str) -> List[Dict[str, Any]]:
        """The sections of the documents nearest to a query; [] when they cannot be searched."""
        try:
            return await by_meaning.in_documents(self, query)
        except Exception as exc:  # the pieces found the other way stand without them
            logger.warning(f"[agent.toolbox] no sections: {type(exc).__name__}: {exc}")
            return []

    @staticmethod
    def _cut_by_section(sections: Sequence[Dict[str, Any]]) -> Set[str]:
        """The documents whose sections were found, by the names both searches use."""
        said = {str(s.get("document") or "") for s in sections}
        return said | {name.replace(" ", "_") for name in said}

    async def find_facility_or_topic(self, text: str, floor: str = "") -> Dict[str, Any]:
        """Facilities and how-to topics the building describes, and how many on each floor."""
        facts = await self._capabilities(text) if self._capabilities else []
        rows = [asdict(f) if is_dataclass(f) else dict(f) for f in facts]
        number = self._floor_asked(floor)
        if not rows and number is None:
            from orchestrator.services.agent import about

            rows = [dict(f) for f in await about.stated_of(self, text)]
        per_floor = Counter(
            n for n in (self._floor_asked(r.get("on_floor")) for r in rows) if n is not None
        )
        kept = rows
        if number is not None:
            kept = [r for r in rows if self._floor_asked(r.get("on_floor")) == number]
        placeless = [r for r in rows if self._floor_asked(r.get("on_floor")) is None]

        def shown(some: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
            # Cut at 400, the last step of "how to get online" was the one left out.
            most = 1200 if len(some) <= 3 else 400
            return [
                {
                    k: (str(v)[:most] if isinstance(v, str) else v)
                    for k, v in r.items()
                    if v
                    and k != "lay_terms"
                    and not (
                        k == "location"
                        and by_meaning.places_it_already(str(r.get("answer") or ""), str(v))
                    )
                }
                for r in some
            ]

        out: Dict[str, Any] = {
            "status": OK if kept or (number is not None and placeless) else NOTHING_MATCHED,
            "matched": len(kept),
            **(_on_floors(per_floor, len(kept)) if number is None else {}),
            "facts": shown(kept[:8]),
        }
        if number is not None and placeless:
            # Kept apart. Counted as a match, "the ground-floor cafe" became one on floor 1.
            out["no_floor_recorded"] = shown(placeless[:3])
            out["note"] = f"{len(kept)} recorded on floor {number}; read the others' own words"
        elsewhere = [r for r in rows if self._floor_asked(r.get("on_floor")) not in (None, number)]
        if number is not None and elsewhere and not kept:
            # The floors were counted and the thing on them was not shown: "the cafe is on floor
            # 1", from a paragraph that names the cafe first and floor 1 later.
            out["recorded_on_other_floors"] = shown(elsewhere[:4])
            floors = ", ".join(sorted({f"floor {n}" for n in per_floor}))
            out["read_this"] = (
                f"none is recorded on floor {number}; it is recorded on {floors}, so the answer is "
                f"no for floor {number} and names where it is. Only a text above that puts this "
                f"same thing on floor {number} in so many words changes that"
            )
        broken = await self._out_of_service(text, number)
        if broken:
            out["marked_out_of_service"] = broken
            there = [b for b in broken if b.get("on_the_floor_asked_about")]
            if there and not kept:
                out["status"] = OK
                out.pop("read_this", None)
                out["note"] = "what is recorded on that floor is marked out of service"
            out["say_this_too"] = (
                "marked_out_of_service cannot be used now: name it with its floor before anything "
                "that says there is one on every floor, and give the nearest that can be used"
            )
        counted = await self._what_the_place_counts(text, "occupancy")
        if counted:
            # The topic says where the car park is; how full it is, is a reading.
            now = await self.read_now("the building", counted)
            if now.get("status") == OK:
                keep = ("quantity", "value", "unit", "time")
                out["how_full_it_is_now"] = {k: now[k] for k in keep if k in now}
                out["_series"] = now.get("_series") or []
        asked_about = await self._said_in_the_question(rows, text)
        if asked_about:
            out["also_named_in_the_question"] = shown(asked_about)
        if per_floor:
            out["count_per_floor"] = {f"floor {n}": per_floor[n] for n in sorted(per_floor)}
        if out["status"] != OK:
            where = f" on floor {number}" if number is not None else ""
            out["note"] = f"no facility or topic matches '{text}'{where}"
            if per_floor:
                out["note"] += "; the building lists it on the floors counted here"
            elif not rows:
                out["note"] += ". It is not recorded, which does not show that there is none"
                near = await self._near_in_meaning(text)
                if near:
                    out["status"] = OK  # as for the search by meaning itself
                    out["near_in_meaning"] = near
                    out["note"] = (
                        f"nothing goes by the name '{text}'. near_in_meaning holds what comes "
                        "nearest to it: where one of them is the same thing under another name, "
                        "answer from it"
                    )
        return out

    async def _near_in_meaning(self, text: str) -> List[Dict[str, Any]]:
        """What the building holds under another name than the one looked for, the nearest few.

        "What is the safest eit rote?" was read as the exit route, looked up under that name, and
        told that none is recorded, in a building with a fire exit on every floor, an evacuation
        procedure and two assembly points (30 December 2026).
        """
        if not by_meaning_on():
            return []
        try:
            return by_meaning.in_order((await by_meaning.nearest(self, text))[:6])
        except Exception as exc:  # the lookup by name has already answered
            logger.debug(f"[agent.toolbox] nothing near '{text}': {type(exc).__name__}: {exc}")
            return []

    async def _out_of_service(self, text: str, number: Optional[int]) -> List[Dict[str, Any]]:
        """The facilities a phrase fits that the building's records mark as out of service.

        They are kept out of the facts, and nothing said so. "Are there accessible loos up there?",
        asked by somebody in a wheelchair, was told that there are some on every floor. The one on
        that floor was isolated for works (BUG-2384).
        """
        if self._withheld is None:
            return []
        try:
            _facts, left_out = await self._withheld(text)
        except Exception as exc:  # what was found stands without it
            logger.debug(f"[agent.toolbox] out of service: {type(exc).__name__}: {exc}")
            return []
        if number is None:
            said = _A_FLOOR_SAID_RE.search(f"{text} . {self.in_full or self.question or ''}")
            number = self._floor_asked(said.group(0)) if said else None
        rows = [asdict(f) if is_dataclass(f) else dict(f) for f in left_out or []]
        out = []
        for row in rows[:6]:
            line = {k: row[k] for k in ("label", "location", "on_floor") if row.get(k)}
            if number is not None and self._floor_asked(row.get("on_floor")) == number:
                line["on_the_floor_asked_about"] = True
            out.append(line)
        return sorted(out, key=lambda r: "on_the_floor_asked_about" not in r)

    async def _said_in_the_question(
        self, have: Sequence[Dict[str, Any]], text: str
    ) -> List[Dict[str, Any]]:
        """Topics the whole question names and the words looked up did not reach, at most two.

        "Who should I contact about a lift out of order?" was looked up as "lift", which finds
        the lifts and not the topic "Lift out of order" that says whom to call.
        """
        if not (self._capabilities and self.question) or reg.plain(text) == reg.plain(
            self.question
        ):
            return []
        try:
            facts = await self._capabilities(self.question)
        except Exception as exc:  # an extra: the lookup asked for has already answered
            logger.debug(f"[agent.toolbox] question topics: {type(exc).__name__}: {exc}")
            return []
        known = {str(r.get("label") or "") for r in have}
        rows = [asdict(f) if is_dataclass(f) else dict(f) for f in facts]
        return [r for r in rows if r.get("answer") and str(r.get("label") or "") not in known][:2]

    async def search_everything(self, text: str) -> Dict[str, Any]:
        """The nearest few of all topics, records and logs, found by meaning."""
        held = self._found_by_meaning.get(text)
        if held is not None:
            return held
        found = by_meaning.in_order(await by_meaning.nearest(self, text))
        if not found and by_meaning.ready(self, getattr(self, "embed_many", None)) is None:
            # Just after a start "nothing held is near 'green roof'" was said of an empty index.
            return {
                "status": FAILED,
                "error": "this search is still being made ready, and that says nothing of what is "
                "held; use find_facility_or_topic, find_record or search_documents",
            }
        if not found:
            return {"status": NOTHING_MATCHED, "note": f"nothing held is near '{text}'"}
        out = {
            "status": OK,
            "found": found,
            "read_this": "found by meaning. What answers the question may be used as it stands, "
            "and what is about something else is passed over. These are the nearest few and not "
            "all there are: for a count, a list, a period, the newest state or a reading make the "
            "lookup for it",
        }
        whole = await self._registers_found(found)
        if whole:
            out["whole_registers"] = whole
        self._found_by_meaning[text] = out
        return out

    def _day_gone_by(self) -> str:
        """The one day before today that the question names and asks about as past, or ""."""
        from orchestrator.services import requested_interval as ri

        said = self.in_full or self.question or ""
        if not _TOLD_AS_PAST_RE.search(said):
            return ""
        try:
            here = {"tz_name": self.tz, "now": datetime.fromisoformat(self._to_local(self._now()))}
            bounds = ri.explicit_date_bounds(said, **here) or ri.calendar_day_bounds(said, **here)
            first, last = (self._to_local(b)[:10] for b in bounds)
        except (TypeError, ValueError):
            return ""
        return first if first == last < self._to_local(self._now())[:10] else ""

    async def _registers_found(self, found: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """The registers the question names and those a search landed in, in a few lines each."""
        try:
            book, _classes = await self._book()
        except Exception as exc:  # what was found stands without it
            logger.warning(f"[agent.toolbox] no registers beside the search: {exc}")
            return {}
        by_title = {book.titles.get(name, name): name for name in book.rows}
        out: Dict[str, Any] = {}
        now = self._to_local(self._now())
        for name in book.named_by(self.in_full or self.question)[:2]:
            # "Anything to worry about in the contracts?" was answered from the three rows that
            # were nearest: "all others are active". Three had ended (BUG-2372).
            glance = book.at_a_glance(name, self._day_gone_by(), now)
            if glance:
                out[book.titles.get(name, name)] = glance
        for group in found[:3]:
            title = str(group.get("register") or "")
            # The register itself was near the question, or several of its rows were.
            itself = any("rows" in row and "id" not in row for row in group.get("nearest") or ())
            if title in by_title and (itself or len(group.get("nearest") or ()) > 1):
                glance = book.at_a_glance(by_title[title], self._day_gone_by(), now)
                if glance:
                    out.setdefault(title, glance)
        return dict(list(out.items())[:2])


def _most_rooms_unread(read: "_Read") -> Dict[str, int]:
    """How many of a floor's rooms with a sensor held no reading, when that is most of them.

    "Which floor was the warmest yesterday?" was answered with the averages of two floors, and
    each was one room of its twenty.
    """
    detail = read.detail or {}
    unread = detail.get("rooms_without_a_reading") or 0
    found = re.match(r"(\d+) rooms?\b", str(detail.get("read_as") or ""))
    if not found or unread <= int(found.group(1)):
        return {}
    return {"rooms_with_a_sensor_and_no_reading": unread}


def _rooms_read(read: "_Read") -> int:
    """Of how many rooms a floor's or the building's figure is the average, or 0."""
    found = re.match(r"(\d+) rooms?\b", str((read.detail or {}).get("read_as") or ""))
    return int(found.group(1)) if found else 0


def few_rooms_speak(read: "_Read", figure: Optional[float] = None) -> Dict[str, Any]:
    """What an answer must say of a building's figure that few of its rooms were read for.

    "The building is usually 20.7 °C in the morning" was the average of three rooms: the other 129
    had begun to send that day (BUG-2389).
    """
    unread = _most_rooms_unread(read)
    if not unread:
        return {}
    few = _rooms_read(read)
    of = few + unread["rooms_with_a_sensor_and_no_reading"]
    goes = {
        "unless": rf"\b{few}\b[^.]{{0,24}}\brooms?\b|\bfew\s+rooms\b|\bmost\s+rooms\b",
        "text": f"That is read from {few} of the {of} rooms with a sensor for it: the others hold "
        "no reading for that time, so it may not be the whole place's.",
    }
    return {
        **({"_goes_with": {**goes, "figure": figure}} if figure is not None else {}),
        "read_from": f"{few} room{'s' if few > 1 else ''} of {of} with a sensor for it",
        "say_this_too": "most rooms with a sensor for it held no reading then: say from how many "
        "rooms the figure is, and that it may not be the whole place's",
    }


def _on_floors(per_floor: Dict[int, int], matched: int) -> Dict[str, str]:
    """That the things found are on several floors, said before the first few are listed.

    "Where can I fill my water bottle?" was answered with floor 0 alone: the eight entries shown
    of sixteen began there, and there is one on every floor.
    """
    if len(per_floor) < 2 or matched <= 8:
        return {}
    where = [str(n) for n in sorted(per_floor)]
    return {
        "they_are_on": f"floors {', '.join(where[:-1])} and {where[-1]}: name these floors, since "
        "the entries below are only the first of them"
    }


async def outline(tools: Any) -> str:
    """What this building keeps, in a few lines, so a lookup starts in the right place.

    Read from the graph: the registers it holds. Without it a model asked the booking log what
    was timetabled, and guessed register names from the question.
    """
    try:
        book, _classes = await tools._book()
        named = sorted(
            f"{book.titles.get(name, name)} ({len(rows)})" for name, rows in book.rows.items()
        )
    except Exception as exc:  # the lookups say for themselves what they cannot reach
        logger.warning(f"[agent.toolbox] no outline: {type(exc).__name__}: {exc}")
        return ""
    if not named:
        return ""
    return "Registers this building keeps, with how many records (query_records): " + "; ".join(
        named
    )


def forget_graph() -> None:
    """Drop everything held from the graph, after the graph was changed."""
    from orchestrator.services import record_registry
    from orchestrator.services.agent import tables

    cat.invalidate()
    reg.invalidate()
    suitable.invalidate()
    opening.invalidate()
    instruments.invalidate()
    measured.forget()
    next_to.invalidate()
    tables.forget()
    by_meaning.forget()
    running_total.forget()
    record_registry.clear_cache()


async def warm() -> None:
    """Read the building's map, registers and capacities now, so that no question waits."""
    try:
        tools = await Toolbox.live()
        await asyncio.gather(
            tools._map(), tools._book(), suitable.capacities(tools._sparql, tools.namespace)
        )
        if by_meaning_on():
            await by_meaning.warm(tools, getattr(tools, "embed_many", None))
        await measured.look(tools)  # the first reading of each quantity, which is slow to find
    except Exception as exc:  # a question then reads them itself, or says it could not look
        logger.warning(f"[agent.toolbox] warm start failed: {exc}")
