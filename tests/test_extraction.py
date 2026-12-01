import pytest

import extraction
from conftest import EXPECTED, make_mail, make_pdf
from llm_extractor import LlmApiError


@pytest.fixture
def no_llm(monkeypatch):
    """Schlägt fehl, sobald der LLM-Fallback aufgerufen wird."""
    def fail(*args, **kwargs):
        pytest.fail("LLM-Fallback aufgerufen, obwohl er nicht dran ist")
    monkeypatch.setattr(extraction, "extract_from_pdf", fail)


# ---------------------------------------------------------------------------
# Anhänge
# ---------------------------------------------------------------------------

def test_extract_attachments(cii):
    pdf = make_pdf()
    pdfs, xmls = extraction.extract_attachments(make_mail(pdfs=[pdf], xmls=[cii]))
    assert pdfs == [pdf]
    assert xmls == [cii]


def test_extract_attachments_ignores_body():
    assert extraction.extract_attachments(make_mail()) == ([], [])


# ---------------------------------------------------------------------------
# Reihenfolge der Quellen: XRechnung-XML → ZUGFeRD → LLM
# ---------------------------------------------------------------------------

def test_payment_data_from_xml_attachment(no_llm, cii):
    assert extraction.extract_payment_data([make_pdf()], [cii]) == (EXPECTED, "XRechnung")


def test_payment_data_from_zugferd(no_llm, cii):
    pdf = make_pdf({"factur-x.xml": cii})
    assert extraction.extract_payment_data([pdf], []) == (EXPECTED, "ZUGFeRD/Factur-X")


def test_payment_data_falls_back_to_llm(monkeypatch):
    calls = []

    def fake_llm(pdf_bytes, base_url, api_key, model, max_pages):
        calls.append((api_key, model, max_pages))
        return EXPECTED

    monkeypatch.setattr(extraction, "extract_from_pdf", fake_llm)
    data, source = extraction.extract_payment_data([make_pdf()], [])
    assert data == EXPECTED
    assert source == "LLM (test-model)"
    assert calls == [("test", "test-model", 3)]


def test_payment_data_nothing_found(monkeypatch):
    monkeypatch.setattr(extraction, "extract_from_pdf", lambda *a: None)
    assert extraction.extract_payment_data([make_pdf()], []) == (None, "")


def test_payment_data_without_llm_key_skips_llm(no_llm, base_env):
    base_env.delenv("LLM_API_KEY")
    assert extraction.extract_payment_data([make_pdf()], []) == (None, "")


def test_payment_data_without_llm_key_still_parses_structured(no_llm, base_env, cii):
    base_env.delenv("LLM_API_KEY")
    assert extraction.extract_payment_data([], [cii]) == (EXPECTED, "XRechnung")


def test_payment_data_llm_api_error_propagates(monkeypatch):
    def broken(*a):
        raise LlmApiError("down")

    monkeypatch.setattr(extraction, "extract_from_pdf", broken)
    with pytest.raises(LlmApiError):
        extraction.extract_payment_data([make_pdf()], [])


# ---------------------------------------------------------------------------
# IBAN fürs Log
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("iban, expected", [
    ("DE89370400440532013000", "DE89…3000"),
    ("DE89 3704 0044 0532 0130 00", "DE89…3000"),
    ("DE89", "…"),
    ("", "-"),
    (None, "-"),
])
def test_mask_iban(iban, expected):
    assert extraction.mask_iban(iban) == expected
