import pytest

import extraction
import invoice_watcher
from config import ImapAccount
from conftest import EXPECTED, make_cii, make_mail, make_pdf
from llm_extractor import LlmApiError

ACCOUNT = ImapAccount(host="imap.example.invalid", port=993, user="watcher@example.invalid",
                      password="pw", mailbox="INBOX")


@pytest.fixture
def no_llm(monkeypatch):
    """Schlägt fehl, sobald der LLM-Fallback aufgerufen wird."""
    def fail(*args, **kwargs):
        pytest.fail("LLM-Fallback aufgerufen, obwohl strukturierte Daten vorliegen")
    monkeypatch.setattr(extraction, "extract_from_pdf", fail)


@pytest.fixture
def sent_mails(monkeypatch):
    sent = []
    monkeypatch.setattr(invoice_watcher, "send_girocode", lambda **kwargs: sent.append(kwargs))
    return sent


# ---------------------------------------------------------------------------
# Empfängerfilter
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("to, cc, target, expected", [
    ("rechnung@example.invalid", None, "rechnung@example.invalid", True),
    ("Rechnung <RECHNUNG@example.invalid>", None, " rechnung@example.invalid ", True),
    ("andere@example.invalid", "rechnung@example.invalid", "rechnung@example.invalid", True),
    ("andere@example.invalid", None, "rechnung@example.invalid", False),
])
def test_matches_target_recipient(to, cc, target, expected):
    assert invoice_watcher._matches_target_recipient(make_mail(to=to, cc=cc), target) is expected


# ---------------------------------------------------------------------------
# Kompletter Ablauf einer Rechnungsmail
# ---------------------------------------------------------------------------

def test_handle_message_zugferd_end_to_end(no_llm, sent_mails, cii):
    raw = make_mail(pdfs=[make_pdf({"factur-x.xml": cii})]).as_bytes()

    assert invoice_watcher._handle_message(1, raw, ACCOUNT) is True

    [mail] = sent_mails
    assert mail["recipient"] == "buchhaltung@muster.invalid"
    assert mail["subject"] == "Ihre Rechnung"
    assert mail["source"] == "ZUGFeRD/Factur-X"
    assert mail["payment_data"] == EXPECTED
    assert mail["reply_to_message_id"] == "<rechnung-1@muster.invalid>"
    assert mail["qr_png"].startswith(b"\x89PNG")


def test_handle_message_skips_other_recipients(no_llm, sent_mails, cii):
    account = ImapAccount(**{**ACCOUNT.__dict__, "target_recipient": "nur-das@example.invalid"})
    raw = make_mail(pdfs=[make_pdf({"factur-x.xml": cii})]).as_bytes()

    assert invoice_watcher._handle_message(1, raw, account) is False
    assert sent_mails == []


def test_handle_message_without_attachments(no_llm, sent_mails):
    assert invoice_watcher._handle_message(1, make_mail().as_bytes(), ACCOUNT) is True
    assert sent_mails == []


def test_handle_message_without_iban(no_llm, sent_mails, monkeypatch):
    monkeypatch.setattr(extraction, "extract_from_pdf", lambda *a: None)
    raw = make_mail(pdfs=[make_pdf({"factur-x.xml": make_cii(iban="")})]).as_bytes()

    assert invoice_watcher._handle_message(1, raw, ACCOUNT) is True
    assert sent_mails == []


def test_handle_message_uses_smtp_config(no_llm, sent_mails, base_env, cii):
    base_env.setenv("SMTP_PORT", "465")
    base_env.setenv("SMTP_FROM", "rechnung@example.invalid")
    raw = make_mail(xmls=[cii]).as_bytes()

    assert invoice_watcher._handle_message(1, raw, ACCOUNT) is True

    [mail] = sent_mails
    assert (mail["smtp_host"], mail["smtp_port"], mail["smtp_from"]) == (
        "smtp.example.invalid", 465, "rechnung@example.invalid")


# ---------------------------------------------------------------------------
# Als gelesen markieren (Seen-Flag) – auch bei LLM-Ausfall
# ---------------------------------------------------------------------------

class _FetchClient:
    """IMAPClient-Ersatz für _process_unseen: eine ungelesene Mail, merkt sich add_flags()."""

    def __init__(self, raw: bytes):
        self._raw = raw
        self.flagged: list[int] = []

    def search(self, criteria):
        return [7]

    def fetch(self, uids, parts):
        return {7: {b"BODY[]": self._raw}}

    def add_flags(self, uids, flags):
        self.flagged.extend(uids)


def test_process_unseen_marks_handled_mail_seen(no_llm, sent_mails, cii):
    client = _FetchClient(make_mail(xmls=[cii]).as_bytes())
    invoice_watcher._process_unseen(client, set(), ACCOUNT)
    assert client.flagged == [7]
    assert len(sent_mails) == 1


def test_process_unseen_keeps_mail_unseen_on_llm_outage(sent_mails, monkeypatch):
    def outage(*a):
        raise LlmApiError("503 Service Unavailable")

    monkeypatch.setattr(extraction, "extract_from_pdf", outage)
    client = _FetchClient(make_mail(pdfs=[make_pdf()]).as_bytes())

    invoice_watcher._process_unseen(client, set(), ACCOUNT)

    assert client.flagged == []
    assert sent_mails == []


# ---------------------------------------------------------------------------
# IDLE-Schleife
# ---------------------------------------------------------------------------

class _FakeIdleClient:
    """Minimaler IMAPClient-Ersatz für _idle_session; idle_check() liefern die Unterklassen."""

    def __init__(self, *args, **kwargs):
        self.idle_checks = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, *a): pass
    def select_folder(self, *a, **k): pass
    def search(self, *a): return []
    def noop(self): pass
    def idle(self): pass
    def idle_done(self): pass


class _ClosedConnectionClient(_FakeIdleClient):
    """Verhält sich wie IMAPClient nach einem serverseitigen Verbindungsabbruch:
    idle_check() kehrt sofort mit [] zurück (imapclient schluckt das EOF)."""

    def idle_check(self, timeout=None):
        self.idle_checks += 1
        if self.idle_checks > 1000:
            pytest.fail("IDLE-Schleife dreht ohne Pause (Busy Loop)")
        return []


def test_idle_session_reconnects_on_closed_connection(monkeypatch):
    monkeypatch.setattr(invoice_watcher, "IMAPClient", _ClosedConnectionClient)
    with pytest.raises(ConnectionError):
        invoice_watcher._idle_session(ACCOUNT)


class _StopIdle(Exception):
    """Beendet die sonst endlose IDLE-Schleife im Test."""


class _FakeClock:
    """Ersetzt das time-Modul in invoice_watcher, damit Timeouts ohne Warten vergehen."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


def test_idle_session_keeps_connection_on_regular_timeout(monkeypatch):
    """Gegenprobe: Ein leeres Ergebnis nach regulär abgelaufenem Timeout ist der
    Normalfall (keine neue Mail) und darf keinen Reconnect auslösen."""
    clock = _FakeClock()

    class _QuietServerClient(_FakeIdleClient):
        def idle_check(self, timeout=None):
            self.idle_checks += 1
            if self.idle_checks > 2:
                raise _StopIdle
            clock.now += timeout  # Timeout läuft komplett ab, ohne Antwort
            return []

    monkeypatch.setattr(invoice_watcher, "IMAPClient", _QuietServerClient)
    monkeypatch.setattr(invoice_watcher, "time", clock)
    # Ohne Reconnect erreicht die Schleife den dritten idle_check()-Aufruf.
    with pytest.raises(_StopIdle):
        invoice_watcher._idle_session(ACCOUNT)
