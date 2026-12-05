"""Draw the writeup figures from the per-trial CSVs in eval/results/.

    python3 scripts/make_figures.py

Writes docs/figures/runs.png, outcomes.png and tokens.png. Every full run is
89 Terminal-Bench 2.1 tasks, one attempt each. A run whose CSV is missing
(for example a run that has not finished) is left out.
"""

import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results"
OUT = ROOT / "docs" / "figures"

# Colors: the validated categorical order (blue, orange, aqua, yellow), text in
# ink tokens, recessive grid. Families keep the same color in every figure.
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
GRID = "#e4e3df"
TEXT_AGENT, CAP_AGENT, TOOL_AGENT = "#2a78d6", "#eb6834", "#1baf7a"
FAMILIES = {
    "text": ("Text ReAct agent (starter-based)", TEXT_AGENT),
    "cap": ("Text ReAct + thinking cap (arm C)", CAP_AGENT),
    "tool": ("Tool-calling agent (submitted)", TOOL_AGENT),
}

# (csv name, date its data was committed, family, time multiplier), in the order
# we ran them. Double-time runs were capped: 60 minutes for x2-1, 54 WSL minutes
# for tool-1 (so tasks with limits of an hour or more got less than their own).
RUNS = [
    ("full-run-1", "10/08", "text", 1),
    ("full-run-2", "10/11", "text", 1),
    ("full-run-3", "10/11", "text", 1),
    ("full-run-4", "10/17", "text", 1),
    ("full-run-5", "10/22", "text", 1),
    ("full-run-6", "10/26", "text", 1),
    ("full-run-7", "10/28", "text", 1),
    ("full-run-8", "11/02", "text", 1),
    ("final-run", "11/05", "text", 1),
    ("effort-default", "11/19", "text", 1),
    ("effort-switch-full", "11/21", "text", 1),
    ("effort-switch-confirm", "11/22", "text", 1),
    ("cmp-final-1", "11/27", "cap", 1),
    ("cmp-final-2", "11/28", "cap", 1),
    ("x2-1", "11/29", "cap", 2),
    ("tool-1", "12/01", "tool", 2),
    ("tool1x-1", "12/02", "tool", 1),
    ("tool1x-2", "12/03", "tool", 1),
    ("tool1x-3", "12/05", "tool", 1),
]
SUBMITTED = "tool1x-1"  # the median of the three 1x tool-agent runs (58, 61, 57)
OUTCOMES = [  # (CSV value, legend name, color): the same fixed order everywhere
    ("pass", "Passed", "#2a78d6"),
    ("wrong_answer", "Wrong answer", "#eb6834"),
    ("timeout", "Timed out", "#1baf7a"),
    ("gave_up", "Gave up", "#eda100"),
]


def load(name: str) -> list[dict] | None:
    path = RESULTS / f"{name}.csv"
    if not path.exists():
        return None
    with path.open() as f:
        return list(csv.DictReader(f))


def summarize(rows: list[dict]) -> dict:
    passes = sum(float(r["reward"] or 0) >= 1 for r in rows)
    tokens = sum(int(float(r["input_tokens"] or 0)) + int(float(r["output_tokens"] or 0)) for r in rows)
    counts = {key: sum(r["outcome"] == key for r in rows) for key, _, _ in OUTCOMES}
    counts["other"] = len(rows) - sum(counts.values())
    return {"passes": passes, "tokens": tokens, "outcomes": counts, "n": len(rows)}


def style(ax) -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK_2, labelsize=9)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def marker_kwargs(family: str, multiplier: int, size: float = 9) -> dict:
    color = FAMILIES[family][1]
    face = color if multiplier == 1 else SURFACE
    return dict(marker="o", markersize=size, markerfacecolor=face, markeredgecolor=color,
                markeredgewidth=2, linestyle="none")


def family_legend(ax, loc: str) -> None:
    handles = [plt.Line2D([], [], **marker_kwargs(key, 1), label=name) for key, (name, _) in FAMILIES.items()]
    handles.append(plt.Line2D([], [], marker="o", markersize=9, markerfacecolor=SURFACE, markeredgecolor=INK_2,
                              markeredgewidth=2, linestyle="none", label="Hollow: capped double time (not valid)"))
    ax.legend(handles=handles, loc=loc, fontsize=8.5, frameon=False, labelcolor=INK)


def fig_runs(data: dict) -> None:
    fig, ax = plt.subplots(figsize=(8, 4.2), facecolor=SURFACE)
    style(ax)
    names = [r for r in RUNS if r[0] in data]
    # Spread of the text agent after its early fixes (runs 3 to 14, default limits).
    band = [data[n]["passes"] for n, _, fam, mult in names[2:] if fam in ("text", "cap") and mult == 1]
    if band:
        ax.axhspan(min(band), max(band), color="#eef3fa", zorder=0)
        mean = sum(band) / len(band)
        ax.axhline(mean, color=TEXT_AGENT, linewidth=1, linestyle=(0, (4, 3)), zorder=1)
        ax.text(0.2, max(band) + 0.6, f"text agents, {len(band)} runs at default limits: "
                f"{min(band)}–{max(band)}, mean {mean:.1f}", fontsize=8.5, color=INK_2)
    for i, (name, _, fam, mult) in enumerate(names):
        ax.plot(i, data[name]["passes"], **marker_kwargs(fam, mult), zorder=3)
        if name == SUBMITTED or fam == "tool" or name in ("full-run-1", "effort-switch-full"):
            label = f"{data[name]['passes']}" + (" submitted" if name == SUBMITTED else "")
            ax.annotate(label, (i, data[name]["passes"]), xytext=(0, 9), textcoords="offset points",
                        ha="center", fontsize=8.5, color=INK, fontweight="bold" if name == SUBMITTED else "normal")
    ax.set_xticks(range(len(names)), [label for _, label, _, _ in names], rotation=60, fontsize=8)
    ax.set_xlim(-0.6, len(names) - 0.4)
    ax.set_ylim(35, 66)
    ax.set_ylabel("Tasks passed (of 89)", color=INK, fontsize=9.5)
    ax.set_title(f"Our {len(names)} full Terminal-Bench 2.1 runs, in the order we ran them", loc="left",
                 fontsize=11, color=INK)
    family_legend(ax, "lower right")
    fig.tight_layout()
    fig.savefig(OUT / "runs.png", dpi=200, facecolor=SURFACE)
    plt.close(fig)


def fig_outcomes(data: dict) -> None:
    rows = [
        ("cmp-final-1", "Thinking cap, 1x, run 1"),
        ("cmp-final-2", "Thinking cap, 1x, run 2"),
        ("tool1x-1", "Tool agent, 1x, run 1 (submitted)"),
        ("tool1x-2", "Tool agent, 1x, run 2"),
        ("tool1x-3", "Tool agent, 1x, run 3"),
        ("tool-1", "Tool agent, capped 2x (not valid)"),
    ]
    rows = [(n, label) for n, label in rows if n in data]
    fig, ax = plt.subplots(figsize=(8, 0.62 * len(rows) + 1.3), facecolor=SURFACE)
    style(ax)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.grid(axis="y", visible=False)
    for y, (name, _) in enumerate(reversed(rows)):
        left = 0
        for key, _, color in OUTCOMES:
            count = data[name]["outcomes"][key]
            if count:
                ax.barh(y, count - 0.25, left=left, height=0.55, color=color, edgecolor="none")
                if count >= 3:
                    ax.text(left + (count - 0.25) / 2, y, str(count), ha="center", va="center",
                            fontsize=8.5, color="white" if key == "pass" else INK)
                left += count
    ax.set_yticks(range(len(rows)), [label for _, label in reversed(rows)], fontsize=9, color=INK)
    ax.set_xlim(0, 89)
    ax.set_xlabel("Tasks (of 89)", color=INK, fontsize=9.5)
    ax.set_title("What happened to each task", loc="left", fontsize=11, color=INK, pad=26)
    handles = [plt.Rectangle((0, 0), 1, 1, color=color) for _, _, color in OUTCOMES]
    ax.legend(handles, [name for _, name, _ in OUTCOMES], ncol=4, loc="lower left",
              bbox_to_anchor=(0, 1.0), fontsize=8.5, frameon=False, labelcolor=INK)
    fig.tight_layout()
    fig.savefig(OUT / "outcomes.png", dpi=200, facecolor=SURFACE)
    plt.close(fig)


def fig_tokens(data: dict) -> None:
    fig, ax = plt.subplots(figsize=(8, 4.2), facecolor=SURFACE)
    style(ax)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    for name, _, fam, mult in RUNS:
        if name not in data:
            continue
        x, y = data[name]["tokens"] / 1e6, data[name]["passes"]
        ax.plot(x, y, **marker_kwargs(fam, mult), zorder=3)
        if fam == "tool" or name == "x2-1":
            label = "submitted" if name == SUBMITTED else ("2x" if mult == 2 else "")
            if label:
                ax.annotate(label, (x, y), xytext=(8, -3), textcoords="offset points", fontsize=8.5, color=INK)
    sub = data[SUBMITTED]
    penalty = min(0.01, 0.01 * sub["tokens"] / 89 / 100_000_000)
    ax.text(0.02, 0.04, f"Token penalty of the submitted run: {penalty:.5f}; one task is worth {1 / 89:.5f}",
            transform=ax.transAxes, fontsize=8.5, color=INK_2)
    ax.set_xlim(0, None)
    ax.set_ylim(35, 66)
    ax.set_xlabel("Total tokens in the run (millions, input + output)", color=INK, fontsize=9.5)
    ax.set_ylabel("Tasks passed (of 89)", color=INK, fontsize=9.5)
    ax.set_title("Score against tokens, one dot per full run", loc="left", fontsize=11, color=INK)
    family_legend(ax, "center right")
    fig.tight_layout()
    fig.savefig(OUT / "tokens.png", dpi=200, facecolor=SURFACE)
    plt.close(fig)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    data = {}
    for name, *_ in RUNS:
        rows = load(name)
        if rows is not None:
            data[name] = summarize(rows)
            assert data[name]["n"] == 89, f"{name}: {data[name]['n']} rows, expected 89"
    fig_runs(data)
    fig_outcomes(data)
    fig_tokens(data)
    for name, *_ in RUNS:
        if name in data:
            d = data[name]
            print(f"{name:22} {d['passes']:2d}/89  {d['tokens']:>11,} tokens  {d['outcomes']}")


if __name__ == "__main__":
    main()
