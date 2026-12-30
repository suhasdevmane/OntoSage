# -*- coding: utf-8 -*-
"""Write the documentation site's reference pages about what a building manager can send.

    python scripts/files_reference.py --to ../OntoSage-docs.github.io/_docs

Two pages come out: every file a building can have, with a first version of each that can be
written by hand, and every register with its columns. Both are made from what the admin console
itself reads (config/building_files.yaml, config/record_columns.yaml, config/file_templates/,
ontology/record_documents/ and the columns of the three lists), so the site cannot describe a file
or a column that the console does not have. Run it again after any of those has changed.

Nothing has to be running, and no building has to be active.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List, Sequence

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

# The settings are read when these are imported, and a waiting building has no .env in use.
os.environ.setdefault("STRICT_SECRETS", "false")

from orchestrator.services import building_files as files  # noqa: E402
from orchestrator.services import model_tables, register_tables  # noqa: E402
from orchestrator.services.sheets import Column  # noqa: E402

APPLIES = {
    files.NOW: "At once",
    files.INDEXED: "In about a minute",
    files.RESTART: "After a restart",
}
LISTS = {
    model_tables.ROOMS: "Rooms",
    model_tables.EQUIPMENT: "Equipment",
    model_tables.SENSORS: "Sensors",
}

_HEAD = """---
title: {title}
description: "{description}"
layout: post
category: docs
permalink: /docs/{link}/
date: {date}
---

<!-- Made by scripts/files_reference.py in the OntoSage repository. Change it there. -->
"""

_FILES = """
This page lists every file that OntoSage reads for a building, what each one gives, and when a new
version is used. All of them can be sent, changed, downloaded and taken away on the **Files** page of
the [admin console]({{{{ '/docs/admin-console/' | relative_url }}}}); each new version is checked before it
is saved, and the one before it is kept.

You need very few of them to begin. The console writes several for you:

| What you do in the console | The file it writes |
|---|---|
| Fill in the three lists on **Model from lists** | `<building id>_model.ttl` |
| Set hours and closures on **Opening hours** | `<building id>_calendar.ttl` |
| Send a spreadsheet on **Records** | `documents/<register>.md` |
| Set rules on **Access rules** | `<building id>_policies.ttl` |
| Send an export on **Readings** | none: readings go into the database, never into a file |

To set up a building step by step, start with
[Set up a new building]({{{{ '/docs/new-building/' | relative_url }}}}).

## How a file finds its place

OntoSage knows a file by its **name**. A `*` below stands for any words. A drawing is recognised by the
floor in its name, so `Riverside level 1.pdf` is kept as the plan of floor 1, and a PDF with no floor in
its name is kept as a document. You can also send a `.zip` of several files. A file whose name fits
nothing on this page is refused, with a sentence that says so.

"Applies" says when a new version is used. "After a restart" means the **Restart service** button that
the console then shows; the system is back after a minute or two.
"""

_LISTS = """
## The three lists that make a model

The console's **Model from lists** page turns three lists into the building's model, so that nobody has to
write Brick by hand. Download the form as an Excel file, fill it in, and send it back; or send three
`.csv` files. A list that you do not send stays as it is. A star marks a column that every line needs.
"""

_REGISTERS = """
A register is a table with one kind of record in it: contracts, work orders, bookings, checks that are
due. Once a register is filled in, people can ask about its rows, count them and compare them, and each
answer names the register it came from.

## How to fill one in

1. Open **Records** in the [admin console]({{{{ '/docs/admin-console/' | relative_url }}}}) and choose the register.
2. Download the form as Excel, or use a spreadsheet of your own with the same column names.
3. Send it back with **Check** to see what would be read, then **Save**. A cell that cannot be used is
   named, with what it should hold.

You can also add or change one row on the page itself, with no spreadsheet.

- The **first column names a row**. A row that is sent again under the same name takes the place of the
  old one.
- **Dates** can be written as 2027-03-31 or as 31/03/2027. When every date in the file could be read
  either way, such as 04/05/2027, the page asks which one you mean.
- A column that asks for a **place** takes the name or number that the room or floor has in the building's
  model, so that "which jobs are open on floor 2?" can be answered.
- Write **roles, not people's names**: "Facilities Manager", not who that is at present. Answers are read by
  everybody who may see the register.
- Leave a cell **empty** when you do not know. An empty cell is said to be not recorded; it is never guessed.

A star marks a column that every row needs. The {n} registers are listed below in alphabetical order.
"""


def _cell(text: str) -> str:
    """Text that cannot break a table or be taken for a Liquid tag."""
    out = " ".join(str(text).split()).replace("|", "\\|").replace("{{", "{ {").replace("{%", "{ %")
    return out.replace("<", "&lt;").replace(">", "&gt;")


def _table(heads: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in rows]) + "\n"


def _columns(columns: Sequence[Column]) -> str:
    def said(column: Column) -> str:
        choices = ", ".join(f"*{_cell(c)}*" for c in column.choices)
        return " ".join(
            p for p in (_cell(column.says), f"One of {choices}." if choices else "") if p
        )

    rows = [[f"`{c.name}`" + (" ★" if c.needed else ""), said(c)] for c in columns]
    return _table(["Column", "What to write"], rows)


def _starter(kind: files.Kind) -> str:
    """The first version the console offers of a file, folded away."""
    path = files.config_file("file_templates") / kind.start
    language = {"yaml": "yaml", "ttl": "turtle"}.get(path.suffix.lstrip("."), "markdown")
    text = path.read_text(encoding="utf-8").rstrip()
    return (
        f'\n<details markdown="1"><summary>A first version of <code>{_cell(kind.match)}</code></summary>'
        f"\n\n{{% raw %}}\n```{language}\n{text}\n```\n{{% endraw %}}\n\n</details>\n"
    )


def files_page() -> str:
    """Every kind of file, by group, and the columns of the three lists."""
    groups, kinds = files.catalogue()
    parts = [
        _HEAD.format(
            title="Files of a Building",
            description="Every file a building can have: what it gives, whether it is needed, and "
            "when a change is used.",
            link="building-files",
            date="2026-07-12",
        ),
        _FILES.format(),
    ]
    for group in groups:
        held = [k for k in kinds if k.group == group["id"]]
        rows = [
            [
                f"`{_cell(k.match).replace('&lt;', '<').replace('&gt;', '>')}`",
                f"**{_cell(k.title)}.** {_cell(k.gives)}",
                {"yes": "Yes", "no": ""}.get(k.needed, _cell(k.needed)),
                APPLIES[k.applies],
            ]
            for k in held
        ]
        parts.append(f"\n## {group['title']}\n\n{group['about']}\n")
        parts.append("\n" + _table(["File", "What it gives", "Needed", "Applies"], rows))
        parts += [_starter(k) for k in held if k.start]
    parts.append(_LISTS)
    parts += [f"\n### {LISTS[k]}\n\n{_columns(c)}" for k, c in model_tables.COLUMNS.items()]
    return "".join(parts)


def registers_page() -> str:
    """Every register and its columns."""
    kinds: Dict[str, str] = {
        p.stem: register_tables._title(p) for p in sorted(files.mappings_dir().glob("*.yaml"))
    }
    parts: List[str] = [
        _HEAD.format(
            title="Registers",
            description=f"The {len(kinds)} kinds of record a building can keep, and what to write in "
            "each column.",
            link="registers",
            date="2026-07-12",
        ),
        _REGISTERS.format(n=len(kinds)),
    ]
    for kind, title in sorted(kinds.items(), key=lambda k: k[1].lower()):
        mapping = register_tables._mapping(kind)
        columns = [register_tables._column(kind, n, s) for n, s in mapping.columns.items()]
        parts.append(f"\n## {title}\n\n{_columns(columns)}")
    return "".join(parts)


PAGES = {"building-files.md": files_page, "registers.md": registers_page}


def main(argv: Sequence[str]) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--to", required=True, type=Path, help="the site's _docs folder")
    args = ap.parse_args(argv)
    if not args.to.is_dir():
        sys.stderr.write(f"{args.to} is not a folder\n")
        return 1
    for name, page in PAGES.items():
        (args.to / name).write_text(page(), encoding="utf-8", newline="\n")
        sys.stdout.write(f"{args.to / name}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
