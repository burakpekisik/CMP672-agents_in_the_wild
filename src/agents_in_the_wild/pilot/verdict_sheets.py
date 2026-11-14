"""Excel editing surface for the T06 manual verdict sheets.

The CSV files in validation/pilot/ stay the canonical, script-read source. This module
- exports each sample CSV to an .xlsx with a verdict drop-down, clickable PR links and a fill-in guide
  (never overwriting an existing .xlsx, which may hold the user's work), and
- imports `verdict` / `note` from the .xlsx back into the CSV, matched by `pr_url`.

Usage: python -m agents_in_the_wild.pilot.verdict_sheets [export|import]   (validate.py calls both)
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from agents_in_the_wild import config

VERDICTS = ("agent", "not_agent", "unclear")
SHEETS = {
    "apr_precision_sample": "Is each PR really agent-authored? (6.1 APR precision)",
    "mixed_sample": "Is each PR a human PR whose only agent trace is an accepted Copilot review suggestion? (6.3)",
}
QUESTION = {
    "apr_precision_sample": "agent = an AI coding agent authored the PR; not_agent = a human (or bot) authored it.",
    "mixed_sample": "agent = the agent did substantial authoring (label should be APR); "
    "not_agent = human PR, the Copilot trace is only an accepted review suggestion (label mixed is right).",
}
# column -> (header shown, width)
COLUMNS = {
    "pr_url": ("PR (click to open)", 46),
    "repo": ("Repository", 28),
    "number": ("PR #", 8),
    "agent_tool": ("Agent tool (git)", 14),
    "label": ("Git label", 10),
    "verdict": ("VERDICT", 13),
    "note": ("Note", 40),
    "api_author_login": ("API author", 18),
    "api_head_ref": ("Head branch (API)", 30),
    "api_labels": ("Labels (API)", 18),
    "api_body_agent_footer": ("Agent footer in body", 11),
    "api_state": ("State", 8),
    "api_merged": ("Merged", 8),
    "api_draft": ("Draft", 7),
    "api_base_ref": ("Base branch", 14),
    "api_commits": ("Commits (API)", 9),
    "marker_evidence": ("Git marker evidence (commit: tool/field/pattern)", 70),
}
FONT = "Arial"
INPUT_FILL = PatternFill("solid", start_color="FFFF00")
HEAD_FILL = PatternFill("solid", start_color="D9D9D9")
THIN = Border(bottom=Side(style="thin", color="BFBFBF"))


def _xlsx(csv_path: Path) -> Path:
    return csv_path.with_suffix(".xlsx")


def export(csv_path: Path, force: bool = False) -> Path | None:
    out = _xlsx(csv_path)
    if out.exists() and not force:
        return None
    df = pd.read_csv(csv_path, dtype=str).fillna("")
    name = csv_path.stem
    wb = Workbook()
    ws = wb.active
    ws.title = "Verdicts"
    cols = [c for c in COLUMNS if c in df.columns]
    for j, c in enumerate(cols, 1):
        cell = ws.cell(row=1, column=j, value=COLUMNS[c][0])
        cell.font = Font(name=FONT, bold=True)
        cell.fill = INPUT_FILL if c in ("verdict", "note") else HEAD_FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(j)].width = COLUMNS[c][1]
    ws.cell(row=1, column=cols.index("verdict") + 1).comment = Comment(
        "Pick from the drop-down: " + ", ".join(VERDICTS), "pilot"
    )
    for i, row in enumerate(df.itertuples(index=False), 2):
        rec = row._asdict()
        for j, c in enumerate(cols, 1):
            v = rec[c]
            cell = ws.cell(
                row=i, column=j, value=int(v) if c in ("number", "api_commits") and v.isdigit() else v
            )
            cell.font = Font(name=FONT)
            cell.alignment = Alignment(vertical="top", wrap_text=c in ("marker_evidence", "note"))
            cell.border = THIN
            if c == "pr_url" and v:
                cell.hyperlink = v
                cell.font = Font(name=FONT, color="0563C1", underline="single")
            if c in ("verdict", "note"):
                cell.fill = INPUT_FILL
    last = len(df) + 1
    vcol = get_column_letter(cols.index("verdict") + 1)
    dv = DataValidation(
        type="list",
        formula1='"' + ",".join(VERDICTS) + '"',
        allow_blank=True,
        showErrorMessage=True,
        errorTitle="Invalid verdict",
        error="Use agent, not_agent or unclear.",
    )
    ws.add_data_validation(dv)
    dv.add(f"{vcol}2:{vcol}{last}")
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{last}"
    ws.row_dimensions[1].height = 32

    g = wb.create_sheet("How to fill")
    rng = f"Verdicts!{vcol}2:{vcol}{last}"
    lines = [
        (SHEETS[name], True),
        ("", False),
        (
            "Edit only the yellow columns on the 'Verdicts' sheet: VERDICT (drop-down) and Note (free text).",
            False,
        ),
        (QUESTION[name], False),
        ("unclear = the evidence is not enough to decide; explain why in Note.", False),
        (
            "Open each PR with the link in column A; the other columns are evidence from git and the GitHub API.",
            False,
        ),
        ("Save the file in .xlsx format, then run:  make pilot-validate pilot-report", False),
        (
            "The verdicts are copied into the CSV next to this file (matched by PR URL); do not rename or reorder PRs.",
            False,
        ),
        ("", False),
        ("Example of a filled row", True),
    ]
    for r, (text, bold) in enumerate(lines, 1):
        c = g.cell(row=r, column=1, value=text)
        c.font = Font(name=FONT, bold=bold)
    ex_row = len(lines) + 1
    example = [
        ("PR", "https://github.com/owner/repo/pull/123"),
        ("VERDICT", "not_agent"),
        ("Note", "Author is a human; the Claude co-author trailer only appears in a later fix-up commit."),
    ]
    for k, (h, v) in enumerate(example):
        g.cell(row=ex_row, column=1 + 2 * k, value=h).font = Font(name=FONT, bold=True)
        cell = g.cell(row=ex_row, column=2 + 2 * k, value=v)
        cell.font = Font(name=FONT, italic=True, color="808080")
    s = ex_row + 2
    g.cell(row=s, column=1, value="Progress (updates as you fill in)").font = Font(name=FONT, bold=True)
    stats = [
        ("PRs in sample", f"=COUNTA(Verdicts!A2:A{last})"),
        ("agent", f'=COUNTIF({rng},"agent")'),
        ("not_agent", f'=COUNTIF({rng},"not_agent")'),
        ("unclear", f'=COUNTIF({rng},"unclear")'),
        ("still empty", f"=B{s + 1}-B{s + 2}-B{s + 3}-B{s + 4}"),
        (
            "share agent = agent / (agent + not_agent)",
            f'=IF(B{s + 2}+B{s + 3}=0,"",B{s + 2}/(B{s + 2}+B{s + 3}))',
        ),
    ]
    for k, (label, formula) in enumerate(stats, 1):
        g.cell(row=s + k, column=1, value=label).font = Font(name=FONT)
        c = g.cell(row=s + k, column=2, value=formula)
        c.font = Font(name=FONT)
        if label.startswith("share"):
            c.number_format = "0.0%"
    g.cell(
        row=s + len(stats) + 2,
        column=1,
        value="The official figure (with a Wilson 95% interval) is computed by the scripts, "
        "not by this sheet.",
    ).font = Font(name=FONT, italic=True, color="808080")
    g.column_dimensions["A"].width = 44
    g.column_dimensions["B"].width = 40
    g.column_dimensions["D"].width = 14
    g.column_dimensions["F"].width = 80
    wb.calculation.fullCalcOnLoad = (
        True  # formulas have no cached values until a spreadsheet app opens the file
    )
    wb.save(out)
    return out


def import_verdicts(csv_path: Path) -> dict | None:
    """Copy verdict/note from the .xlsx into the CSV (by pr_url). Returns counts, or None without .xlsx."""
    src = _xlsx(csv_path)
    if not src.exists():
        return None
    wb = load_workbook(src, data_only=True, read_only=True)
    rows = list(wb["Verdicts"].iter_rows(values_only=True))
    head = list(rows[0])
    idx = {
        h: head.index(COLUMNS[c][0])
        for c, h in (("pr_url", "pr_url"), ("verdict", "verdict"), ("note", "note"))
    }
    got = {}
    for r in rows[1:]:
        url = r[idx["pr_url"]]
        if url:
            v = (r[idx["verdict"]] or "").strip().lower()
            got[url] = (v, (r[idx["note"]] or "").strip())
    df = pd.read_csv(csv_path, dtype=str).fillna("")
    bad = sorted({v for v, _ in got.values() if v and v not in VERDICTS})
    if bad:
        raise SystemExit(f"{src.name}: invalid verdicts {bad}; use {', '.join(VERDICTS)}")
    unknown = sorted(set(got) - set(df["pr_url"]))
    if unknown:
        raise SystemExit(f"{src.name}: PR URLs not in {csv_path.name}: {unknown[:3]}")
    df["verdict"] = [
        got.get(u, (v, n))[0] for u, v, n in zip(df["pr_url"], df["verdict"], df["note"], strict=True)
    ]
    df["note"] = [
        got.get(u, (v, n))[1] for u, v, n in zip(df["pr_url"], df["verdict"], df["note"], strict=True)
    ]
    df.to_csv(csv_path, index=False)
    return {v: int((df["verdict"] == v).sum()) for v in (*VERDICTS, "")}


def sample_csvs() -> list[Path]:
    return [
        config.PILOT_VALIDATION / f"{n}.csv"
        for n in SHEETS
        if (config.PILOT_VALIDATION / f"{n}.csv").exists()
    ]


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "export"
    for csv_path in sample_csvs():
        if action == "export":
            out = export(csv_path, force="--force" in sys.argv)
            print(
                f"{csv_path.name}: "
                + (f"wrote {out.name}" if out else f"{_xlsx(csv_path).name} exists, kept")
            )
        elif action == "import":
            print(f"{csv_path.name}: {import_verdicts(csv_path)}")
        else:
            raise SystemExit("usage: verdict_sheets [export|import] [--force]")


if __name__ == "__main__":
    main()
