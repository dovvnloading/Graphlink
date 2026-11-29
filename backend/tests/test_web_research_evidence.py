"""Evidence report tests use recorded HTML pages and prohibit socket connections."""
from __future__ import annotations

import json
from pathlib import Path
import socket

import pytest
from bs4 import BeautifulSoup

from graphlink_plugins.web_research.domain import (
    CancellationToken, FetchedDocument, FetchedPayload, ResearchSource,
    SearchResult, SourceAssessment, WebResearchRequest,
)
from graphlink_plugins.web_research.evidence_report import find_duplicate, quote_appears, validate_report
from graphlink_plugins.web_research.source_metadata import html_provenance
from graphlink_plugins.web_research.service import WebResearchService
from graphlink_plugins.web_research.providers import BeautifulSoupContentExtractor

FIXTURES = Path(__file__).with_name("test_web_research_fixtures")


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Fixture tests must not touch the network")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def _page(name, source_id, quality="high"):
    soup = BeautifulSoup((FIXTURES / name).read_text(encoding="utf-8"), "html.parser")
    publisher, published_at = html_provenance(soup, f"https://fixture.example/{source_id}")
    body = soup.find("main")
    text = "\n".join(item.get_text(" ", strip=True) for item in body.find_all(["h1", "p"]))
    doc = FetchedDocument(
        source_id=source_id, title=soup.title.get_text(" ", strip=True),
        final_url=f"https://fixture.example/{source_id}", content_type="text/html", text=text,
    )
    source = ResearchSource(
        source_id=source_id, title=doc.title, url=doc.final_url,
        canonical_url=doc.final_url, final_url=doc.final_url,
        publisher=publisher, published_at=published_at,
        fetched_at="2026-11-18T17:00:00Z", quality=quality, status="accepted",
    )
    return doc, source


def _run(claims, *pairs):
    docs, sources = zip(*pairs)
    return validate_report(json.dumps({"claims": claims}), list(sources), docs, CancellationToken())


def _claim(value="42", ref="s1", quote="The city budget for water projects in 2025 was 42 million dollars.", **kwargs):
    return dict(
        text=f"The 2025 water budget was {value} million dollars.",
        topic="2025 water budget", value=value,
        evidence=[dict(source_id=ref, quote=quote)], **kwargs,
    )


def test_recorded_html_provides_publisher_publication_date_and_text():
    doc, source = _page("report_primary.html", "s1")
    assert source.publisher == "River Research Board"
    assert source.published_at == "2025-08-17"
    assert "2025 was 42 million" in doc.text


def test_exact_quote_must_appear_in_page():
    doc, _ = _page("report_primary.html", "s1")
    assert quote_appears("The city budget for water projects in 2025 was 42 million dollars.", doc)
    assert not quote_appears("The city budget for water projects in 2025 was 45 million dollars.", doc)


def test_alternate_publisher_and_date_metadata():
    _, source = _page("report_conflict.html", "s3")
    assert (source.publisher, source.published_at) == ("City Audit Office", "2025-09-02")


def test_near_duplicate_is_merged():
    first, _ = _page("report_primary.html", "s1")
    duplicate, _ = _page("report_copy.html", "s2")
    assert find_duplicate(duplicate, [first]) == "s1"


def test_different_numbers_are_not_merged():
    first, _ = _page("report_primary.html", "s1")
    other, _ = _page("report_conflict.html", "s3")
    assert find_duplicate(other, [first]) is None


def test_high_quality_source_with_verified_quote_is_supported():
    answer, claims, citations, warnings = _run([_claim()], _page("report_primary.html", "s1"))
    assert claims[0].status == "supported"
    assert citations[0].quote == "The city budget for water projects in 2025 was 42 million dollars."
    assert "[s1](https://fixture.example/s1)" in answer and "River Research Board" in answer
    assert not warnings


def test_one_medium_quality_source_is_qualified():
    answer, claims, citations, _ = _run([_claim()], _page("report_primary.html", "s1", quality="medium"))
    assert claims[0].status == "qualified"
    assert "single_weak_source" in claims[0].flags
    assert "Uncertain" in answer and len(citations) == 1


def test_hallucinated_quote_rejected_and_claim_omitted():
    answer, claims, citations, warnings = _run(
        [_claim(quote="An imaginary and unsupported quotation.")],
        _page("report_primary.html", "s1"),
    )
    assert claims[0].status == "unverified"
    assert not citations
    assert "No claims could be verified" in answer
    assert "42 million dollars" not in answer.split("### Sources")[0]
    assert any("rejected" in warning for warning in warnings)


def test_a_quote_on_a_different_page_does_not_count():
    _, claims, citations, _ = _run(
        [_claim(ref="s3")], _page("report_primary.html", "s1"), _page("report_conflict.html", "s3"),
    )
    assert not citations and claims[0].status == "unverified"


def test_conflicting_claim_values_are_flagged_even_without_model_dispute_hint():
    first = _claim()
    second = _claim(
        value="39", ref="s3",
        quote="The city budget for water projects in 2025 was 39 million dollars.",
    )
    answer, claims, citations, _ = _run(
        [first, second], _page("report_primary.html", "s1"), _page("report_conflict.html", "s3"),
    )
    assert [claim.status for claim in claims] == ["conflicted", "conflicted"]
    assert len(citations) == 2 and "Disputed" in answer


def test_explicit_dispute_requires_real_opposing_quote():
    claim = _claim(conflicts=[dict(
        source_id="s3", quote="The city budget for water projects in 2025 was 39 million dollars.",
    )])
    _, claims, citations, _ = _run(
        [claim], _page("report_primary.html", "s1"), _page("report_conflict.html", "s3"),
    )
    assert claims[0].status == "conflicted"
    assert {citation.role for citation in citations} == {"support", "conflict"}


def test_unstructured_markdown_cannot_bypass_verification():
    doc, source = _page("report_primary.html", "s1")
    answer, claims, citations, warnings = validate_report(
        "The 2025 water budget was 999 million dollars [s1].",
        [source], [doc], CancellationToken(),
    )
    assert not claims and not citations
    assert "999 million" not in answer and warnings


def test_unknown_source_reference_is_rejected():
    _, claims, citations, _ = _run([_claim(ref="s999")], _page("report_primary.html", "s1"))
    assert claims[0].status == "unverified"
    assert not citations


def test_fabricated_dispute_quote_cannot_turn_into_a_fact():
    claim = _claim(conflicts=[dict(source_id="s3", quote="Fabricated quote claims 80 million dollars.")])
    _, claims, citations, _ = _run(
        [claim], _page("report_primary.html", "s1"), _page("report_conflict.html", "s3"),
    )
    assert claims[0].status == "conflicted"
    assert [citation.role for citation in citations] == ["support"]


def test_complete_pipeline_uses_only_recorded_fixtures_and_merges_duplicates():
    names = ["report_primary.html", "report_copy.html", "report_conflict.html"]
    ids = ["s1", "s2", "s3"]

    class FixtureSearch:
        name = "fixture"
        def search(self, query, *, limits, token):
            return [SearchResult(source_id=source_id, title="fixture", url=f"https://fixture.example/{source_id}",
                                 canonical_url=f"https://fixture.example/{source_id}")
                    for source_id in ids]

    class FixtureFetcher:
        def fetch(self, result, *, limits, token):
            name = names[ids.index(result.source_id)]
            return FetchedPayload(
                source_id=result.source_id, requested_url=result.url, final_url=result.url,
                content_type="text/html", body=(FIXTURES / name).read_bytes(),
                fetched_at="2026-11-18T17:00:00Z",
            )

    class FixtureModel:
        def refine_query(self, query, history, *, limits, token):
            return query
        def assess_source(self, query, document, *, limits, token):
            return SourceAssessment(True, "allow", "high", "high")
        def summarize(self, query, history, evidence, *, limits, token):
            assert not any(chunk.startswith("[s2]") for chunk in evidence)
            return json.dumps({"claims": [_claim(conflicts=[{
                "source_id": "s3",
                "quote": "The city budget for water projects in 2025 was 39 million dollars.",
            }])]})

    service = WebResearchService(
        search_provider=FixtureSearch(), fetcher=FixtureFetcher(),
        extractor=BeautifulSoupContentExtractor(), model=FixtureModel(),
    )
    result = service.run(WebResearchRequest(
        request_id="r-fixture", node_id="n-fixture", chat_epoch=1,
        original_query="water budget", 
    ))
    sources = {source.source_id: source for source in result.sources}
    assert sources["s1"].status == "accepted"
    assert sources["s2"].status == "duplicate" and sources["s2"].merged_into == "s1"
    assert sources["s3"].status == "accepted"
    assert sources["s1"].publisher == "River Research Board"
    assert sources["s1"].published_at == "2025-08-17"
    assert sources["s1"].fetched_at == "2026-11-18T17:00:00Z"
    assert result.claims[0].status == "conflicted"
    assert {citation.source_id for citation in result.citations} == {"s1", "s3"}
    assert sources["s2"].citation_count == 0


def test_two_verified_quotes_with_different_numbers_flag_a_conflict():
    claim = _claim()
    claim["evidence"].append(dict(
        source_id="s3", quote="The city budget for water projects in 2025 was 39 million dollars.",
    ))
    answer, claims, citations, _ = _run(
        [claim], _page("report_primary.html", "s1"), _page("report_conflict.html", "s3"),
    )
    assert claims[0].status == "conflicted"
    assert "numeric_value_not_quoted" in claims[0].flags
    assert len(citations) == 2


def test_jsonld_null_graph_uses_article_metadata():
    html = ('<html><head><script type="application/ld+json">'
            + json.dumps({'@graph': None, 'publisher': {'name': 'Journal of Water'},
                          'datePublished': '2025-08-17'})
            + '</script></head></html>')
    publisher, published_at = html_provenance(BeautifulSoup(html, 'html.parser'), 'https://fixture.example/story')
    assert publisher == 'Journal of Water'
    assert published_at == '2025-08-17'


_CALIBRATION = (
    "The calibration report states that the measured voltage offset was {} "
    "volts at the reference station. The test was repeated independently."
)
_LONG_CONTEXT = (
    " The technicians recorded the conditions at the reference station and reviewed "
    "the instrument setup, the reference procedure, the environmental conditions, "
    "the independent verification process, and the reporting methods. The laboratory "
    "maintained detailed notes on the equipment, the calibration procedure, the "
    "reference standards, the observation period, and the records used for the review."
)


def _calibration_text(value, long):
    return _CALIBRATION.format(value) + (_LONG_CONTEXT if long else "")


def _document(source_id, text):
    return FetchedDocument(
        source_id=source_id, title="Calibration report",
        final_url=f"https://fixture.example/{source_id}", content_type="text/plain", text=text,
    )


@pytest.mark.parametrize("long", [False, True], ids=["short", "long"])
@pytest.mark.parametrize(("left", "right"), [
    ("+5", "9"),
    ("+5", "-5"),
    ("+5", "−5"),
    ("5.1", "5.2"),
    ("5.1", "51"),
    ("5,1", "5.1"),
    ("5e+2", "5e-2"),
    ("<5", ">5"),
    ("≤5", "<5"),
    ("5", "not 5"),
    ("5", "5 milli"),
    ("5 mV or 5", "5 MV or 5"),
    ("5 or 9", "9 or 5"),
])
def test_near_identical_conflicting_measurements_are_not_merged(long, left, right):
    first = _document("s1", _calibration_text(left, long))
    second = _document("s2", _calibration_text(right, long))
    assert find_duplicate(second, [first]) is None
    assert find_duplicate(first, [second]) is None


@pytest.mark.parametrize("long", [False, True], ids=["short", "long"])
@pytest.mark.parametrize("suffix", ["", "\nCopy prepared for archive.", "\nRepublished with permission."])
def test_actual_copies_merge_in_both_orders(long, suffix):
    text = _calibration_text("+5", long)
    first = _document("s1", text)
    second = _document("s2", text.replace(" ", "  \n") + suffix)
    assert find_duplicate(second, [first]) == "s1"
    assert find_duplicate(first, [second]) == "s2"


def test_copy_notices_cannot_hide_other_content_changes():
    text = _calibration_text("+5", True)
    first = _document("s1", text)
    for altered in (
        _calibration_text("-5", True) + "\nCopy prepared for archive.",
        text + " The offset was subsequently corrected.",
        text + "\nCopy prepared for archive.\nThe offset was subsequently corrected.",
        text + " Copy prepared for archive.",  # Not a standalone notice.
    ):
        second = _document("s2", altered)
        assert find_duplicate(second, [first]) is None
        assert find_duplicate(first, [second]) is None


def test_same_final_url_still_merges_even_with_different_text():
    from dataclasses import replace

    first = _document("s1", _calibration_text("+5", False))
    second = replace(first, source_id="s2", text=_calibration_text("-5", False))
    assert find_duplicate(second, [first]) == "s1"


def test_empty_copy_bodies_do_not_merge_across_urls():
    assert find_duplicate(_document("s2", "  "), [_document("s1", "")]) is None
    assert find_duplicate(
        _document("s2", "Republished with permission."),
        [_document("s1", "Copy prepared for archive.")],
    ) is None


def test_legacy_section_only_document_uses_same_copy_rules():
    from dataclasses import replace

    text = _calibration_text("+5", False)
    first = replace(_document("s1", ""), sections=(text,))
    second = _document("s2", text + "\nReprinted with permission.")
    assert find_duplicate(second, [first]) == "s1"
    assert find_duplicate(first, [second]) == "s2"


@pytest.mark.parametrize("long", [False, True], ids=["short", "long"])
@pytest.mark.parametrize("reverse", [False, True], ids=["positive-first", "negative-first"])
def test_conflicting_measurements_survive_synthesis_and_retention(monkeypatch, long, reverse):
    pages = {
        "s1": _calibration_text("+5", long),
        "s2": _calibration_text("-5", long),
    }
    pages["s3"] = pages["s1"] + "\nCopy prepared for archive."
    ids = ["s2", "s1", "s3"] if reverse else ["s1", "s2", "s3"]

    class FixtureSearch:
        name = "fixture"

        def search(self, query, *, limits, token):
            return [
                SearchResult(
                    source_id=source_id, title="Calibration report",
                    url=f"https://fixture.example/{source_id}",
                    canonical_url=f"https://fixture.example/{source_id}",
                )
                for source_id in ids
            ]

    class FixtureFetcher:
        def fetch(self, result, *, limits, token):
            return FetchedPayload(
                source_id=result.source_id, requested_url=result.url, final_url=result.url,
                content_type="text/plain", body=pages[result.source_id].encode("utf-8"),
            )

    class FixtureModel:
        def refine_query(self, query, history, *, limits, token):
            return query

        def assess_source(self, query, document, *, limits, token):
            return SourceAssessment(True, "allow", "high", "high")

        def summarize(self, query, history, evidence, *, limits, token):
            assert {chunk.partition("]")[0] for chunk in evidence} == {"[s1", "[s2"}
            assert any(chunk.startswith("[s1]") and "+5 volts" in chunk for chunk in evidence)
            assert any(chunk.startswith("[s2]") and "-5 volts" in chunk for chunk in evidence)
            return json.dumps({"claims": [{
                "text": "The reported offset was +5 volts.",
                "topic": "voltage offset",
                "value": "+5",
                "evidence": [{"source_id": "s1", "quote": _CALIBRATION.format("+5")}],
                "conflicts": [{"source_id": "s2", "quote": _CALIBRATION.format("-5")}],
            }]})

    ingested = []

    def record_ingest(text, **kwargs):
        ingested.append((text, kwargs))

    monkeypatch.setattr("backend.knowledge_ingest.ingest_text", record_ingest)
    service = WebResearchService(
        search_provider=FixtureSearch(), fetcher=FixtureFetcher(),
        extractor=BeautifulSoupContentExtractor(), model=FixtureModel(),
    )
    result = service.run(WebResearchRequest(
        request_id="r-calibration", node_id="n-calibration", chat_epoch=1,
        original_query="voltage offset", retain_to_knowledge=True, knowledge_collection_id=42,
    ))
    sources = {source.source_id: source for source in result.sources}
    assert sources["s1"].status == sources["s2"].status == "accepted"
    assert sources["s3"].status == "duplicate" and sources["s3"].merged_into == "s1"
    assert sources["s3"].citation_count == 0
    assert len(result.claims) == 1 and result.claims[0].status == "conflicted"
    assert {(citation.source_id, citation.role) for citation in result.citations} == {
        ("s1", "support"), ("s2", "conflict"),
    }
    assert "Disputed" in result.answer_markdown
    assert len(ingested) == 2
    assert {kwargs["source_uri"]: text for text, kwargs in ingested} == {
        f"https://fixture.example/{source_id}": pages[source_id]
        for source_id in ("s1", "s2")
    }
    assert all(kwargs["collection_id"] == 42 for _, kwargs in ingested)
