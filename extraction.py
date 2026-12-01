"""
extraction.py – Zahlungsdaten aus Rechnungsdateien gewinnen

Gemeinsam genutzt vom Mail-Watcher und der HTTP-API.
Reihenfolge: XRechnung-XML → ZUGFeRD/Factur-X → LLM-Fallback (falls konfiguriert).
"""
import logging
from email.message import Message
from typing import Optional

import config
from epc_qr import PaymentData
from invoice_parser import parse_pdf, parse_xml_attachment
from llm_extractor import extract_from_pdf

logger = logging.getLogger(__name__)


def extract_payment_data(
    pdfs: list[bytes],
    xmls: list[bytes],
) -> tuple[Optional[dict], str]:
    """
    Extrahiert Zahlungsdaten aus PDFs/XMLs einer Rechnung.
    Gibt (payment_data, source_name) zurück, bzw. (None, "") wenn nichts gefunden.

    Raises:
        llm_extractor.LlmApiError: Die LLM-API war nicht erreichbar oder lieferte einen Fehler.
    """
    # 1. XRechnung als standalone XML
    for xml_bytes in xmls:
        data = parse_xml_attachment(xml_bytes)
        if data:
            return data, "XRechnung"

    # 2. ZUGFeRD / Factur-X (XML eingebettet in PDF)
    for pdf_bytes in pdfs:
        data = parse_pdf(pdf_bytes)
        if data:
            return data, "ZUGFeRD/Factur-X"

    # 3. LLM-Fallback via API
    if pdfs:
        llm = config.llm()
        if llm is None:
            logger.info("Kein strukturiertes Format gefunden – LLM-Fallback deaktiviert (kein LLM_API_KEY).")
            return None, ""
        logger.info("Kein strukturiertes Format gefunden – starte LLM-Analyse…")
        for pdf_bytes in pdfs:
            data = extract_from_pdf(pdf_bytes, llm.base_url, llm.api_key, llm.model, llm.max_pages)
            if data:
                return data, f"LLM ({llm.model})"

    return None, ""


def extract_attachments(msg: Message) -> tuple[list[bytes], list[bytes]]:
    """
    Extrahiert PDF- und XML-Anhänge aus einer E-Mail-Nachricht.
    Gibt (pdf_list, xml_list) zurück.
    """
    pdfs: list[bytes] = []
    xmls: list[bytes] = []

    for part in msg.walk():
        content_type = part.get_content_type()
        disposition = part.get("Content-Disposition", "")
        filename = (part.get_filename() or "").lower()

        payload = part.get_payload(decode=True)
        if not payload:
            continue

        is_pdf = content_type == "application/pdf" or filename.endswith(".pdf")
        is_xml = (
            content_type in ("application/xml", "text/xml")
            or filename.endswith(".xml")
        ) and "attachment" in disposition

        if is_pdf:
            pdfs.append(payload)
        elif is_xml:
            xmls.append(payload)

    return pdfs, xmls


def to_payment(data: dict) -> PaymentData:
    """Wandelt das Ergebnis von extract_payment_data() in PaymentData für den GiroCode um."""
    return PaymentData(
        name=data.get("name") or "",
        iban=data["iban"],
        bic=data.get("bic") or "",
        amount=float(data.get("amount") or 0),
        reference=data.get("reference") or "",
    )


def mask_iban(iban: Optional[str]) -> str:
    """Kürzt eine IBAN fürs Log, z. B. DE89370400440532013000 → DE89…3000."""
    iban = (iban or "").replace(" ", "")
    if not iban:
        return "-"
    if len(iban) <= 8:
        return "…"
    return f"{iban[:4]}…{iban[-4:]}"
