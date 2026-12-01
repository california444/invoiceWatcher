"""
api.py – HTTP-API (Feature ENABLE_HTTP_API)

  POST /girocode  Rechnung (PDF und/oder XML, Feld "file", mehrfach erlaubt)
                  → Zahlungsdaten + GiroCode als Base64-PNG (JSON)
  GET  /          → Web-Oberfläche (static/index.html, Drag & Drop)
  GET  /health    → "ok"

Authentifizierung: Ist API_TOKEN gesetzt, verlangt POST /girocode den Header
"Authorization: Bearer <API_TOKEN>". Ohne API_TOKEN ist die API offen.

Fehler kommen immer als {"error": "..."} mit passendem HTTP-Status.
"""
import base64
import hmac
import json
import logging
from pathlib import Path
from typing import Annotated, Optional

from fastapi import Depends, FastAPI, File, Header, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException

import config
from epc_qr import generate_epc_qr
from extraction import extract_payment_data, mask_iban, to_payment
from llm_extractor import LlmApiError

logger = logging.getLogger(__name__)

_INDEX_HTML = Path(__file__).resolve().parent / "static" / "index.html"

# Keine automatische Doku (/docs, /openapi.json): nicht nötig und würde
# ohne Token die Endpunkte offenlegen.
app = FastAPI(title="GiroCode", docs_url=None, redoc_url=None, openapi_url=None)


def _error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


@app.exception_handler(HTTPException)
async def _http_error(_request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def _validation_error(_request, _exc) -> JSONResponse:
    # Einziger Pflichtparameter ist das Feld "file"
    return JSONResponse({"error": "Keine Datei im Formularfeld 'file' gefunden."}, status_code=400)


# ---------------------------------------------------------------------------
# Größenlimit – greift vor dem Multipart-Parsing
# ---------------------------------------------------------------------------

class UploadSizeLimit:
    """ASGI-Middleware: lehnt POST-Requests über MAX_UPLOAD_MB ab, bevor der Body gelesen wird.

    Verlässt sich auf Content-Length; uvicorn (h11) bricht ab, wenn der Body
    länger ist als angegeben. Requests ohne Content-Length (chunked) werden
    abgelehnt – Browser und Kurzbefehle senden ihn immer.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return

        limit = config.api().max_upload_bytes
        length: Optional[str] = None
        for name, value in scope["headers"]:
            if name == b"content-length":
                length = value.decode("latin-1")
                break

        if length is None or not length.isdigit():
            await _send_json(send, 411, "Content-Length fehlt.")
        elif int(length) > limit:
            await _send_json(send, 413, f"Datei zu groß (maximal {limit // (1024 * 1024)} MB).")
        else:
            await self.app(scope, receive, send)


async def _send_json(send, status: int, message: str) -> None:
    body = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [(b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
    })
    await send({"type": "http.response.body", "body": body})


app.add_middleware(UploadSizeLimit)


# ---------------------------------------------------------------------------
# Authentifizierung
# ---------------------------------------------------------------------------

def check_token(authorization: Annotated[Optional[str], Header()] = None) -> None:
    token = config.api().token
    if token is None:
        return
    scheme, _, given = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
        raise HTTPException(status_code=401, detail="Token fehlt oder ist falsch.",
                            headers={"WWW-Authenticate": "Bearer"})


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------

def classify(data: bytes) -> Optional[str]:
    """Erkennt den Dateityp am Inhalt: "pdf", "xml" oder None."""
    # %PDF muss laut Spezifikation nur in den ersten 1024 Bytes stehen
    if b"%PDF-" in data[:1024]:
        return "pdf"
    head = data[:256].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<"):
        return "xml"
    return None


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    # Ohne Token erreichbar: Die Seite enthält keine Daten, geschützt ist der Upload.
    return HTMLResponse(
        _INDEX_HTML.read_text(encoding="utf-8"),
        headers={
            "Cache-Control": "no-cache",
            # Nur eigene Inhalte; Bilder als data:-URL für den QR-Code
            "Content-Security-Policy": (
                "default-src 'self'; img-src 'self' data:; "
                "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/health", response_class=PlainTextResponse)
def health() -> str:
    return "ok"


# Bewusst "def" statt "async def": Extraktion und LLM-Aufruf blockieren
# (bis 120 s je Seite); FastAPI führt def-Endpunkte im Threadpool aus.
@app.post("/girocode", dependencies=[Depends(check_token)])
def girocode(file: Annotated[list[UploadFile], File()]) -> dict:
    pdfs: list[bytes] = []
    xmls: list[bytes] = []
    for upload in file:
        data = upload.file.read()
        kind = classify(data)
        if kind == "pdf":
            pdfs.append(data)
        elif kind == "xml":
            # BOM/Leerraum vor "<?xml" macht das Dokument für lxml ungültig
            xmls.append(data.lstrip(b"\xef\xbb\xbf \t\r\n"))
        else:
            raise _error(400, f"'{upload.filename or 'Datei'}' ist weder PDF noch XML.")

    try:
        payment, source = extract_payment_data(pdfs, xmls)
    except LlmApiError as exc:
        logger.error("%s", exc)
        raise _error(502, "LLM-API nicht erreichbar oder fehlerhaft – später erneut versuchen.") from exc

    if not payment:
        raise _error(422, "Keine Zahlungsdaten gefunden – ist das eine Rechnung?")
    if not payment.get("iban"):
        raise _error(422, "Rechnung erkannt, aber keine IBAN gefunden.")

    pd = to_payment(payment)
    png = generate_epc_qr(pd)
    logger.info("GiroCode erzeugt (Quelle: %s, IBAN %s, EUR %.2f)", source, mask_iban(pd.iban), pd.amount)

    return {
        "name": pd.name,
        "iban": pd.iban,
        "bic": pd.bic,
        "amount": f"{pd.amount:.2f}",
        "reference": pd.reference,
        "source": source,
        "png": base64.b64encode(png).decode("ascii"),
    }
