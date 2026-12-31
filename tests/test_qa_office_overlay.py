from pathlib import Path
from unittest.mock import patch

import pytest

from safety_report.enterprise_ingest import parse


@pytest.mark.parametrize("suffix", ["docx", "XLSX"])
@pytest.mark.parametrize("remote_only", [True, False])
def test_optional_overlay_preserves_native_and_count_review(monkeypatch, suffix, remote_only):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    if remote_only:
        monkeypatch.setenv("ANSHE_QA_OFFICE_OVERLAY", "0")
    else:
        monkeypatch.delenv("ANSHE_QA_OFFICE_OVERLAY", raising=False)
    path = Path("sample." + suffix)
    with (
        patch("safety_report.enterprise_ingest._parse_native", return_value=["native"]),
        patch("safety_report.qa_docling.parse_with_docling", return_value=(["overlay"], {})) as overlay,
        patch("safety_report.qa_table_totals.seal_count_scope", return_value=["checked"]) as check,
    ):
        result = parse(path)
        if remote_only:
            overlay.assert_not_called()
        else:
            overlay.assert_called_once_with(path, ["native"])
        rows = ["native"] if remote_only else ["overlay"]
        if suffix == "XLSX":
            check.assert_called_once_with(rows)
            assert result == ["checked"]
        else:
            check.assert_not_called()
            assert result == rows
