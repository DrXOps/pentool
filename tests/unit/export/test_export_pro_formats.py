"""Unit tests: PRO export formats — HackerOne JSON, Bugcrowd CSV, DefectDojo JSON."""

from __future__ import annotations

import csv
import io
import json

import pytest

from pentool.export import FindingData, ReportData
from pentool.export.bugcrowd import BugcrowdExporter
from pentool.export.defectdojo import DefectDojoExporter
from pentool.export.hackerone import HackerOneExporter

_IMPACT = {
    "critical": "Complete compromise of confidentiality, integrity, and availability",
    "high": "Significant impact on data security or system availability",
    "medium": "Moderate security impact under specific conditions",
    "low": "Minor security concern, limited impact",
    "info": "Informational issue",
}


def _full_finding(**overrides) -> FindingData:
    data = {
        "title": "SQL Injection — login",
        "severity": "critical",
        "url": "http://t.test/login?id=1",
        "cwe": 89,
        "cvss": 9.8,
        "parameter": "id",
        "payload": "' OR 1=1 --",
        "evidence": "V" * 1500,
        "description": "DB error reflected",
        "remediation": "Use parameters",
        "confidence": "firm",
        "request_raw": "R" * 2500,
        "response_raw": "S" * 2500,
        "type": "sqli",
        "timestamp": "2026-01-02T00:00:00+00:00",
    }
    data.update(overrides)
    return FindingData(**data)


def _minimal_finding(**overrides) -> FindingData:
    data = {"title": "Info leak", "severity": "info", "url": ""}
    data.update(overrides)
    return FindingData(**data)


# ── HackerOne ─────────────────────────────────────────────────────────────────


def test_hackerone_extension():
    assert HackerOneExporter().extension() == "json"


def test_hackerone_export_full_payload():
    report = ReportData(
        target="t.test",
        findings=[
            _full_finding(),
            _minimal_finding(confidence="tentative"),
            FindingData(title="", severity="low", url="http://t.test/ignored"),
        ],
    )
    payload = json.loads(HackerOneExporter().export(report))

    assert payload["data"]["type"] == "report"
    attrs = payload["data"]["attributes"]
    assert attrs["team_handle"] == ""
    assert attrs["title"] == "Pentool Scan: t.test"
    assert attrs["severity_rating"] == "critical"
    assert attrs["weakness_id"] == 89
    assert attrs["custom_fields"] == {}
    info = attrs["vulnerability_information"]
    assert "# Pentool Scan: t.test" in info
    assert "**Total findings:** 3" in info
    assert "- **Critical:** 1" in info
    assert "- **Low:** 1" in info
    assert "- **Info:** 1" in info
    assert "- **High:**" not in info

    assert len(payload["included"]) == 2  # empty-title finding is skipped
    full = payload["included"][0]["attributes"]
    assert payload["included"][0]["type"] == "vulnerability"
    assert full["title"] == "SQL Injection — login"
    assert full["severity_rating"] == "critical"
    assert full["weakness_id"] == 89
    assert full["cvss_vector"] is None
    assert "**URL:** `http://t.test/login?id=1`" in full["vulnerability_information"]
    assert "**Parameter:** `id`" in full["vulnerability_information"]
    assert "**Payload:** `' OR 1=1 --`" in full["vulnerability_information"]
    assert "**CWE:** 89" in full["vulnerability_information"]
    assert "DB error reflected" in full["vulnerability_information"]
    assert "V" * 500 in full["vulnerability_information"]
    assert "V" * 501 not in full["vulnerability_information"]
    assert "**Remediation:** Use parameters" in full["vulnerability_information"]

    minimal = payload["included"][1]["attributes"]
    assert minimal["title"] == "Info leak"
    assert minimal["weakness_id"] is None
    assert "**URL:**" not in minimal["vulnerability_information"]
    assert "**Parameter:**" not in minimal["vulnerability_information"]
    assert "**Payload:**" not in minimal["vulnerability_information"]
    assert "**CWE:**" not in minimal["vulnerability_information"]
    assert "**Evidence:**" not in minimal["vulnerability_information"]
    assert "**Remediation:**" not in minimal["vulnerability_information"]
    assert "Info leak" in minimal["vulnerability_information"]


def test_hackerone_empty_findings_and_no_cwe():
    report = ReportData(target="empty.test")
    payload = json.loads(HackerOneExporter().export(report))
    attrs = payload["data"]["attributes"]
    assert payload["included"] == []
    assert attrs["severity_rating"] == "info"
    assert attrs["weakness_id"] is None
    assert "**Total findings:** 0" in attrs["vulnerability_information"]


@pytest.mark.parametrize(
    ("severity", "expected"),
    [("critical", "critical"), ("high", "high"), ("medium", "medium"), ("low", "low"), ("info", "info")],
)
def test_hackerone_overall_severity_priority(severity, expected):
    report = ReportData(target="t.test", findings=[_minimal_finding(severity=severity)])
    payload = json.loads(HackerOneExporter().export(report))
    assert payload["data"]["attributes"]["severity_rating"] == expected


def test_hackerone_severity_priority_prefers_critical():
    report = ReportData(
        target="t.test",
        findings=[
            _minimal_finding(severity="low"),
            _minimal_finding(severity="critical"),
            _minimal_finding(severity="high"),
        ],
    )
    payload = json.loads(HackerOneExporter().export(report))
    assert payload["data"]["attributes"]["severity_rating"] == "critical"


# ── Bugcrowd ──────────────────────────────────────────────────────────────────


def test_bugcrowd_extension():
    assert BugcrowdExporter().extension() == "csv"


def test_bugcrowd_csv_rows_and_impacts():
    findings = [
        _full_finding(severity=sev, title=f"Title, {sev}")
        for sev in ("critical", "high", "medium", "low", "info", "weird")
    ]
    findings.append(_minimal_finding(title="Minimal", severity="low", cwe=None, evidence=""))
    report = ReportData(target="t.test", findings=findings)
    rows = list(csv.reader(io.StringIO(BugcrowdExporter().export(report))))

    assert rows[0] == [
        "Title",
        "Vulnerability Type",
        "URL",
        "Severity",
        "Description",
        "Remediation",
        "Proof of Concept",
        "Impact",
        "Reference",
    ]
    assert len(rows) == 8
    by_title = {row[0]: row for row in rows[1:]}

    critical = by_title["Title, critical"]
    assert critical[1] == "sqli"  # type wins over title
    assert critical[2] == "http://t.test/login?id=1"
    assert critical[3] == "critical"
    assert critical[4] == "DB error reflected"
    assert critical[5] == "Use parameters"
    assert critical[6] == "V" * 500
    assert critical[7] == _IMPACT["critical"]
    assert critical[8] == "https://cwe.mitre.org/data/definitions/89.html"

    assert by_title["Title, high"][7] == _IMPACT["high"]
    assert by_title["Title, medium"][7] == _IMPACT["medium"]
    assert by_title["Title, low"][7] == _IMPACT["low"]
    assert by_title["Title, info"][7] == _IMPACT["info"]
    assert by_title["Title, weird"][7] == _IMPACT["info"]

    minimal = by_title["Minimal"]
    assert minimal[1] == "Minimal"  # empty type falls back to title
    assert minimal[2] == ""
    assert minimal[6] == ""
    assert minimal[8] == ""  # no CWE -> no reference


def test_bugcrowd_empty_report_has_header_only():
    rows = list(csv.reader(io.StringIO(BugcrowdExporter().export(ReportData(target="t.test")))))
    assert len(rows) == 1
    assert rows[0][0] == "Title"


# ── DefectDojo ────────────────────────────────────────────────────────────────


def test_defectdojo_extension():
    assert DefectDojoExporter().extension() == "json"


def test_defectdojo_export_full_and_minimal_findings():
    report = ReportData(
        target="t.test",
        findings=[
            _full_finding(),
            _minimal_finding(severity="low", confidence="tentative", type="", cwe=None),
        ],
        end_time="2026-01-02 10:00",
    )
    payload = json.loads(DefectDojoExporter().export(report))

    assert payload["product_name"] == "Pentool: t.test"
    assert payload["engagement_name"] == "Pentool Scan — 2026-01-02 10:00"
    assert len(payload["findings"]) == 2

    full = payload["findings"][0]
    assert full["title"] == "SQL Injection — login"
    assert full["severity"] == "Critical"
    assert full["cwe"] == 89
    assert full["cvssv3_score"] == 9.8
    assert full["references"] == "https://cwe.mitre.org/data/definitions/89.html"
    assert full["mitigation"] == "Use parameters"
    assert full["vuln_id_from_tool"] == "sqli"
    assert full["impact"] == _IMPACT["critical"]
    assert full["active"] is True
    assert full["verified"] is True
    assert full["unsaved_request_resp"] == ["R" * 2000, "S" * 2000]
    description = full["description"]
    assert description.startswith("## SQL Injection — login")
    assert "**URL:** `http://t.test/login?id=1`" in description
    assert "**Parameter:** `id`" in description
    assert "**Payload:** `' OR 1=1 --`" in description
    assert "**CWE:** 89" in description
    assert "DB error reflected" in description
    assert "V" * 1000 in description
    assert "V" * 1001 not in description

    minimal = payload["findings"][1]
    assert minimal["title"] == "Info leak"
    assert minimal["severity"] == "Low"
    assert minimal["cwe"] is None
    assert minimal["cvssv3_score"] is None
    assert minimal["references"] == ""
    assert minimal["unsaved_request_resp"] == ["", ""]
    assert minimal["vuln_id_from_tool"] == ""
    assert minimal["impact"] == _IMPACT["low"]
    assert minimal["verified"] is False
    assert "**URL:**" not in minimal["description"]
    assert "**Parameter:**" not in minimal["description"]
    assert "**Payload:**" not in minimal["description"]
    assert "**CWE:**" not in minimal["description"]
    assert "**Evidence:**" not in minimal["description"]


@pytest.mark.parametrize(
    ("severity", "expected"),
    [
        ("critical", _IMPACT["critical"]),
        ("high", _IMPACT["high"]),
        ("medium", _IMPACT["medium"]),
        ("low", _IMPACT["low"]),
        ("info", _IMPACT["info"]),
        ("weird", _IMPACT["info"]),
    ],
)
def test_defectdojo_impact_messages(severity, expected):
    report = ReportData(target="t.test", findings=[_minimal_finding(severity=severity)])
    payload = json.loads(DefectDojoExporter().export(report))
    assert payload["findings"][0]["impact"] == expected


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"end_time": "end"}, "Pentool Scan — end"),
        ({"start_time": "start"}, "Pentool Scan — start"),
        ({}, "Pentool Scan — N/A"),
    ],
)
def test_defectdojo_engagement_name_date_fallback(kwargs, expected):
    payload = json.loads(DefectDojoExporter().export(ReportData(target="t.test", **kwargs)))
    assert payload["engagement_name"] == expected


def test_defectdojo_empty_report():
    payload = json.loads(DefectDojoExporter().export(ReportData(target="t.test")))
    assert payload["findings"] == []
    assert payload["product_name"] == "Pentool: t.test"
    assert payload["engagement_name"] == "Pentool Scan — N/A"
