import base64

import pytest
from fastapi.testclient import TestClient

import api
import extraction
from conftest import EXPECTED, IBAN, make_cii, make_pdf, make_ubl
from llm_extractor import LlmApiError


@pytest.fixture
def client():
    return TestClient(api.app)


@pytest.fixture
def no_llm(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("LLM-Fallback aufgerufen, obwohl er nicht dran ist")
    monkeypatch.setattr(extraction, "extract_from_pdf", fail)


def post(client, *files, headers=None):
    return client.post("/girocode", files=[("file", f) for f in files], headers=headers or {})


def assert_girocode(response, source):
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == EXPECTED["name"]
    assert body["iban"] == IBAN
    assert body["bic"] == EXPECTED["bic"]
    assert body["amount"] == "119.00"
    assert body["reference"] == EXPECTED["reference"]
    assert body["source"] == source
    assert base64.b64decode(body["png"]).startswith(b"\x89PNG")


# ---------------------------------------------------------------------------
# Quellen
# ---------------------------------------------------------------------------

def test_zugferd_pdf(client, no_llm):
    pdf = make_pdf({"factur-x.xml": make_cii()})
    assert_girocode(post(client, ("rechnung.pdf", pdf, "application/pdf")), "ZUGFeRD/Factur-X")


@pytest.mark.parametrize("xml", [make_cii(), make_ubl()], ids=["cii", "ubl"])
def test_xrechnung_xml(client, no_llm, xml):
    assert_girocode(post(client, ("rechnung.xml", xml, "application/xml")), "XRechnung")


def test_xml_with_bom_and_wrong_content_type(client, no_llm):
    xml = b"\xef\xbb\xbf\n" + make_cii()
    assert_girocode(post(client, ("upload", xml, "application/octet-stream")), "XRechnung")


def test_pdf_and_xml_together(client, no_llm):
    response = post(client, ("rechnung.pdf", make_pdf(), "application/pdf"),
                    ("rechnung.xml", make_cii(), "application/xml"))
    assert_girocode(response, "XRechnung")


def test_llm_fallback(client, monkeypatch):
    monkeypatch.setattr(extraction, "extract_from_pdf", lambda *a: dict(EXPECTED))
    assert_girocode(post(client, ("scan.pdf", make_pdf(), "application/pdf")), "LLM (test-model)")


def test_amount_zero_is_formatted(client, monkeypatch):
    monkeypatch.setattr(extraction, "extract_from_pdf", lambda *a: {**EXPECTED, "amount": 0.0})
    response = post(client, ("scan.pdf", make_pdf(), "application/pdf"))
    assert response.json()["amount"] == "0.00"


# ---------------------------------------------------------------------------
# Fehlerfälle
# ---------------------------------------------------------------------------

def test_llm_api_error_is_502(client, monkeypatch):
    def outage(*a):
        raise LlmApiError("down")

    monkeypatch.setattr(extraction, "extract_from_pdf", outage)
    response = post(client, ("scan.pdf", make_pdf(), "application/pdf"))
    assert response.status_code == 502
    assert "LLM" in response.json()["error"]


def test_not_an_invoice_is_422(client, monkeypatch):
    monkeypatch.setattr(extraction, "extract_from_pdf", lambda *a: None)
    response = post(client, ("brief.pdf", make_pdf(), "application/pdf"))
    assert response.status_code == 422
    assert "error" in response.json()


def test_without_llm_key_plain_pdf_is_422(client, no_llm, base_env):
    base_env.delenv("LLM_API_KEY")
    response = post(client, ("scan.pdf", make_pdf(), "application/pdf"))
    assert response.status_code == 422


def test_missing_iban_is_422(client, no_llm, monkeypatch):
    monkeypatch.setattr(extraction, "extract_from_pdf", lambda *a: None)
    response = post(client, ("rechnung.xml", make_cii(iban=""), "application/xml"))
    assert response.status_code == 422


def test_wrong_file_type_is_400(client, no_llm):
    response = post(client, ("bild.png", b"\x89PNG\r\n\x1a\n...", "image/png"))
    assert response.status_code == 400
    assert "bild.png" in response.json()["error"]


def test_no_file_is_400(client):
    response = client.post("/girocode", data={"andere": "x"})
    assert response.status_code == 400
    assert "file" in response.json()["error"]


def test_too_large_is_413(client, no_llm, base_env):
    base_env.setenv("MAX_UPLOAD_MB", "1")
    big = b"%PDF-1.7\n" + b"0" * (1024 * 1024)
    response = post(client, ("gross.pdf", big, "application/pdf"))
    assert response.status_code == 413
    assert "1 MB" in response.json()["error"]


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
def test_no_api_docs(client, path):
    assert client.get(path).status_code == 404


# ---------------------------------------------------------------------------
# Authentifizierung
# ---------------------------------------------------------------------------

def xml_file():
    return ("rechnung.xml", make_cii(), "application/xml")


def test_without_token_setting_no_auth_needed(client, no_llm):
    assert post(client, xml_file()).status_code == 200


@pytest.mark.parametrize("headers", [
    None,
    {"Authorization": "Bearer falsch"},
    {"Authorization": "geheim"},
    {"Authorization": "Basic geheim"},
])
def test_token_set_rejects_missing_or_wrong(client, no_llm, base_env, headers):
    base_env.setenv("API_TOKEN", "geheim")
    response = post(client, xml_file(), headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "error" in response.json()


def test_token_set_accepts_correct(client, no_llm, base_env):
    base_env.setenv("API_TOKEN", "geheim")
    response = post(client, xml_file(), headers={"Authorization": "Bearer geheim"})
    assert response.status_code == 200


def test_health_needs_no_token(client, base_env):
    base_env.setenv("API_TOKEN", "geheim")
    response = client.get("/health")
    assert (response.status_code, response.text) == (200, "ok")


# ---------------------------------------------------------------------------
# Typerkennung
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("data, expected", [
    (b"%PDF-1.7\n...", "pdf"),
    (b"\x00" * 500 + b"%PDF-1.4", "pdf"),
    (b"<?xml version='1.0'?><a/>", "xml"),
    (b"\xef\xbb\xbf  <Invoice/>", "xml"),
    (b"\x89PNG", None),
    (b"", None),
])
def test_classify(data, expected):
    assert api.classify(data) == expected


# ---------------------------------------------------------------------------
# Web-Oberfläche
# ---------------------------------------------------------------------------

def test_index_serves_web_ui_without_token(client, base_env):
    base_env.setenv("API_TOKEN", "geheim")
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'type="file"' in response.text
    assert 'fetch("girocode"' in response.text
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_index_has_no_external_resources(client):
    html = client.get("/").text
    for marker in ("http://", "https://", 'src="//', 'href="//'):
        assert marker not in html
