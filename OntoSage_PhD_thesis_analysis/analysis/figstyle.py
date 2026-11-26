from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

MM = 1 / 25.4
WIDTH_MM = 145.0
WIDTH = WIDTH_MM * MM
MIN_PT = 7.0

INK, INK2, MUTED, GRID = "#1a1a1a", "#4d4d4d", "#808080", "#e6e6e6"
OKABE = {"blue": "#0072B2", "orange": "#E69F00", "green": "#009E73", "vermillion": "#D55E00",
         "sky": "#56B4E9", "purple": "#CC79A7", "grey": "#BDBDBD"}

KIND_COL = {"real": OKABE["blue"], "generated": OKABE["orange"], "constructed": OKABE["green"],
            "none": OKABE["grey"]}
LANE_COL = {"paper": OKABE["blue"], "system": OKABE["vermillion"], "survey": OKABE["orange"],
            "study": OKABE["green"], "ethics": INK2}

SEQ_BLUE = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95"]


def setup() -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 7.5, "axes.titlesize": 8, "axes.labelsize": 7.5,
        "xtick.labelsize": MIN_PT, "ytick.labelsize": MIN_PT, "legend.fontsize": MIN_PT, "legend.frameon": False,
        "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
        "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
        "text.color": INK, "xtick.major.width": 0.6, "ytick.major.width": 0.6, "xtick.major.size": 2.5,
        "ytick.major.size": 2.5, "lines.linewidth": 1.2, "pdf.fonttype": 42, "ps.fonttype": 42,
        "figure.dpi": 150, "axes.grid": False, "grid.color": GRID, "grid.linewidth": 0.5, "grid.linestyle": "-",
    })


def relative_luminance(hex_colour: str) -> float:
    rgb = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((relative_luminance(a), relative_luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def text_on(fill: str) -> str:
    return "#ffffff" if contrast("#ffffff", fill) >= contrast(INK, fill) else INK


def save(fig, path_pdf: Path) -> Path:
    path_pdf.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path_pdf, metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)
    return path_pdf


def smallest_font(fig) -> float:
    sizes = [t.get_fontsize() for t in fig.findobj(matplotlib.text.Text) if t.get_visible() and t.get_text().strip()]
    return min(sizes) if sizes else MIN_PT
