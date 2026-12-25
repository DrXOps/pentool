"""Unit tests: export/_base.py — data models, conversion and exporter base."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from pentool.export import SEVERITY_COLOR, SEVERITY_EMOJI, BaseExporter, FindingData, ReportData


def _finding(**kwargs) -> FindingData:
    data = {"title": "SQLi", "severity": "high", "url": "http://t.test/q?id=1"}
    data.update(kwargs)
    return FindingData(**data)


def test_finding_data_defaults_and_to_dict():
    f = _finding()
    assert f.cwe is None
    assert f.cvss is None
    assert f.parameter == ""
    assert f.payload == ""
    assert f.evidence == ""
    assert f.description == ""
    assert f.remediation == ""
    assert f.confidence == "firm"
    assert f.request_raw == ""
    assert f.response_raw == ""
    assert f.type == ""
    assert f.timestamp == ""
    assert f.to_dict() == {
        "title": "SQLi",
        "severity": "high",
        "url": "http://t.test/q?id=1",
        "cwe": None,
        "cvss": None,
        "parameter": "",
        "payload": "",
        "evidence": "",
        "description": "",
        "remediation": "",
        "confidence": "firm",
        "request_raw": "",
        "response_raw": "",
        "type": "",
        "timestamp": "",
    }


def test_from_finding_extracts_attributes():
    source = SimpleNamespace(
        name="Reflected XSS",
        severity="medium",
        url="http://t.test/search?q=x",
        cwe="CWE-79",
        cvss_score=6.1,
        parameter="q",
        payload="<script>alert(1)</script>",
        evidence="reflected",
        description="desc",
        remediation="encode",
        ai_confidence=0.95,
        request_raw="GET /?q=x HTTP/1.1",
        response_raw="HTTP/1.1 200 OK",
        type="xss",
        timestamp=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    )
    f = FindingData.from_finding(source)
    assert f.title == "Reflected XSS"
    assert f.severity == "medium"
    assert f.url == "http://t.test/search?q=x"
    assert f.cwe == 79
    assert f.cvss == 6.1
    assert f.parameter == "q"
    assert f.payload == "<script>alert(1)</script>"
    assert f.evidence == "reflected"
    assert f.description == "desc"
    assert f.remediation == "encode"
    assert f.confidence == "firm"
    assert f.request_raw == "GET /?q=x HTTP/1.1"
    assert f.response_raw == "HTTP/1.1 200 OK"
    assert f.type == "xss"
    assert f.timestamp == "2026-01-02T03:04:05+00:00"


def test_from_finding_fallbacks_and_bad_cwe():
    source = SimpleNamespace(
        title="Info leak",
        severity="low",
        url="http://t.test/",
        cwe="not-a-cwe",
        cvss_score=0,
        ai_confidence=0.7,
        timestamp=None,
    )
    f = FindingData.from_finding(source)
    assert f.title == "Info leak"
    assert f.cwe is None
    assert f.cvss is None
    assert f.confidence == "tentative"
    assert f.timestamp  # generated current UTC timestamp
    assert "T" in f.timestamp


@pytest.mark.parametrize(
    ("ai_confidence", "expected"),
    [(0.9, "firm"), (0.95, "firm"), (0.5, "tentative"), (0.7, "tentative"), (0.49, "weak"), (0.0, "weak")],
)
def test_from_finding_confidence_thresholds(ai_confidence, expected):
    source = SimpleNamespace(name="T", severity="info", url="", ai_confidence=ai_confidence)
    assert FindingData.from_finding(source).confidence == expected


def test_report_data_recalculates_summary_from_findings():
    report = ReportData(
        target="t.test",
        findings=[
            _finding(severity="critical"),
            _finding(severity="high"),
            _finding(severity="high"),
            _finding(severity="unknown-severity"),
        ],
    )
    assert report.summary == {"critical": 1, "high": 2, "medium": 0, "low": 0, "info": 0}


def test_report_data_preserves_explicit_summary():
    report = ReportData(
        target="t.test",
        findings=[_finding(severity="critical")],
        summary={"critical": 5, "high": 1, "medium": 0, "low": 0, "info": 0},
    )
    assert report.summary["critical"] == 5
    assert report.summary["high"] == 1


def test_report_data_empty_defaults():
    report = ReportData(target="t.test")
    assert report.findings == []
    assert report.summary == {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    assert report.tool_version == ""
    assert report.start_time == ""
    assert report.end_time == ""
    assert report.scope == []
    assert report.scan_checks == []


def test_severity_maps_cover_all_levels():
    expected = {"critical", "high", "medium", "low", "info"}
    assert set(SEVERITY_EMOJI) == expected
    assert set(SEVERITY_COLOR) == expected
    assert SEVERITY_EMOJI["critical"] == "🔴"
    assert SEVERITY_COLOR["medium"] == "#ffc107"


def test_base_exporter_default_extension_and_abstract_contract():
    class _PlainExporter(BaseExporter):
        def export(self, report: ReportData) -> str:
            return f"plain:{report.target}"

    plain = _PlainExporter()
    assert plain.extension() == "txt"
    assert plain.export(ReportData(target="t.test")) == "plain:t.test"
    with pytest.raises(TypeError):
        BaseExporter()  # abstract export() cannot be instantiated
