"""
Gemeinsame Fixtures: erzeugt Test-Rechnungen (CII, UBL, PDF) zur Laufzeit,
damit keine Binärdateien im Repo liegen müssen.
"""
import os
import sys
from email.message import EmailMessage
from pathlib import Path

import pymupdf
import pytest

# Module liegen im Repo-Root, nicht in einem Paket
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

IBAN = "DE89370400440532013000"
BIC = "COBADEFFXXX"
NAME = "Muster GmbH"
AMOUNT = 119.0
REFERENCE = "RE-2026-042"

EXPECTED = {
    "name": NAME,
    "iban": IBAN,
    "bic": BIC,
    "amount": AMOUNT,
    "reference": REFERENCE,
}


def make_cii(iban: str = "DE89 3704 0044 0532 0130 00", amount: str = "119.00") -> bytes:
    """Minimale CII-Rechnung (ZUGFeRD 2 / Factur-X / XRechnung CII)."""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice
  xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
  xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
  xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
  <rsm:ExchangedDocumentContext>
    <ram:GuidelineSpecifiedDocumentContextParameter>
      <ram:ID>urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0</ram:ID>
    </ram:GuidelineSpecifiedDocumentContextParameter>
  </rsm:ExchangedDocumentContext>
  <rsm:SupplyChainTradeTransaction>
    <ram:ApplicableHeaderTradeAgreement>
      <ram:SellerTradeParty><ram:Name>{NAME}</ram:Name></ram:SellerTradeParty>
    </ram:ApplicableHeaderTradeAgreement>
    <ram:ApplicableHeaderTradeSettlement>
      <ram:PaymentReference>{REFERENCE}</ram:PaymentReference>
      <ram:SpecifiedTradeSettlementPaymentMeans>
        <ram:PayeePartyCreditorFinancialAccount>
          <ram:IBANID>{iban}</ram:IBANID>
        </ram:PayeePartyCreditorFinancialAccount>
        <ram:PayeeSpecifiedCreditorFinancialInstitution>
          <ram:BICID>{BIC}</ram:BICID>
        </ram:PayeeSpecifiedCreditorFinancialInstitution>
      </ram:SpecifiedTradeSettlementPaymentMeans>
      <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
        <ram:GrandTotalAmount>{amount}</ram:GrandTotalAmount>
      </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    </ram:ApplicableHeaderTradeSettlement>
  </rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>""".encode("utf-8")


def make_ubl(iban: str = IBAN) -> bytes:
    """Minimale UBL-Rechnung (XRechnung UBL)."""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
  xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
  xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cac:AccountingSupplierParty><cac:Party><cac:PartyName>
    <cbc:Name>{NAME}</cbc:Name>
  </cac:PartyName></cac:Party></cac:AccountingSupplierParty>
  <cac:PaymentMeans>
    <cbc:PaymentID>{REFERENCE}</cbc:PaymentID>
    <cac:PayeeFinancialAccount>
      <cbc:ID>{iban}</cbc:ID>
      <cac:FinancialInstitutionBranch><cbc:ID>{BIC}</cbc:ID></cac:FinancialInstitutionBranch>
    </cac:PayeeFinancialAccount>
  </cac:PaymentMeans>
  <cac:LegalMonetaryTotal>
    <cbc:PayableAmount currencyID="EUR">119.00</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
</Invoice>""".encode("utf-8")


def make_pdf(attachments: dict[str, bytes] | None = None, pages: int = 1) -> bytes:
    """PDF mit `pages` Seiten und optional eingebetteten Dateien."""
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"Rechnung, Seite {i + 1}")
    for filename, content in (attachments or {}).items():
        doc.embfile_add(filename, content)
    data = doc.tobytes()
    doc.close()
    return data


def make_mail(*, pdfs=(), xmls=(), to="rechnung@example.invalid", cc=None,
              sender="Muster GmbH <buchhaltung@muster.invalid>") -> EmailMessage:
    """Rechnungsmail mit den angegebenen PDF- und XML-Anhängen."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = "Ihre Rechnung"
    msg["Message-ID"] = "<rechnung-1@muster.invalid>"
    msg.set_content("Anbei die Rechnung.")
    for i, pdf in enumerate(pdfs):
        msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=f"rechnung{i}.pdf")
    for i, xml in enumerate(xmls):
        msg.add_attachment(xml, maintype="application", subtype="xml", filename=f"rechnung{i}.xml")
    return msg


@pytest.fixture
def cii() -> bytes:
    return make_cii()


@pytest.fixture
def ubl() -> bytes:
    return make_ubl()


# Präfixe aller Variablen, die config.py liest
_CONFIG_PREFIXES = ("IMAP_", "SMTP_", "LLM_", "ENABLE_", "API_", "MAX_UPLOAD_")


@pytest.fixture(autouse=True)
def base_env(monkeypatch):
    """Definierte Umgebung für jeden Test: nichts aus Shell oder .env, nur Dummy-Werte.

    Seit config.py Werte erst beim Aufruf liest, lassen sich Variablen pro Test
    mit monkeypatch.setenv/delenv ändern.
    """
    for key in list(os.environ):
        if key.startswith(_CONFIG_PREFIXES):
            monkeypatch.delenv(key)
    for key, value in {
        "SMTP_HOST": "smtp.example.invalid",
        "SMTP_USER": "watcher@example.invalid",
        "SMTP_PASSWORD": "test",
        "LLM_API_KEY": "test",
        "LLM_MODEL": "test-model",
    }.items():
        monkeypatch.setenv(key, value)
    return monkeypatch
