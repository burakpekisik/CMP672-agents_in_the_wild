import pandas as pd
import pytest
from openpyxl import load_workbook

from agents_in_the_wild.pilot import verdict_sheets as vs


@pytest.fixture
def sample_csv(tmp_path):
    p = tmp_path / "apr_precision_sample.csv"
    pd.DataFrame({
        "pr_url": ["https://github.com/o/r/pull/1", "https://github.com/o/r/pull/2"],
        "repo": ["o/r", "o/r"], "number": ["1", "2"], "agent_tool": ["claude_code", "copilot"],
        "label": ["apr", "apr"], "marker_evidence": ["abc:claude_code/coauthor_email/x", ""],
        "verdict": ["", ""], "note": ["", ""],
    }).to_csv(p, index=False)  # fmt: skip
    return p


def _set(xlsx, row, verdict, note):
    wb = load_workbook(xlsx)
    ws = wb["Verdicts"]
    head = [c.value for c in ws[1]]
    ws.cell(row=row, column=head.index("VERDICT") + 1, value=verdict)
    ws.cell(row=row, column=head.index("Note") + 1, value=note)
    wb.save(xlsx)


def test_export_import_round_trip(sample_csv):
    xlsx = vs.export(sample_csv)
    assert xlsx.exists() and vs.export(sample_csv) is None  # never overwrites an existing workbook
    _set(xlsx, 2, "Agent", "footer present")
    counts = vs.import_verdicts(sample_csv)
    df = pd.read_csv(sample_csv, dtype=str).fillna("")
    assert list(df["verdict"]) == ["agent", ""] and df.loc[0, "note"] == "footer present"
    assert counts["agent"] == 1 and counts[""] == 1


def test_invalid_verdict_is_rejected(sample_csv):
    xlsx = vs.export(sample_csv)
    _set(xlsx, 3, "maybe", "")
    with pytest.raises(SystemExit):
        vs.import_verdicts(sample_csv)


def test_workbook_has_dropdown_and_links(sample_csv):
    ws = load_workbook(vs.export(sample_csv))["Verdicts"]
    assert ws["A2"].hyperlink.target == "https://github.com/o/r/pull/1"
    assert any('"agent,not_agent,unclear"' in dv.formula1 for dv in ws.data_validations.dataValidation)
