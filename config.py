"""
config.py – Konfiguration aus Umgebungsvariablen (bzw. .env)

Alle Werte werden erst beim Aufruf gelesen, nicht beim Import. So lässt sich
jedes Modul ohne Zugangsdaten importieren, und validate() kann fehlende
Variablen gesammelt melden statt beim ersten Zugriff mit KeyError abzubrechen.
"""
import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv


class ConfigError(Exception):
    """Ungültige oder unvollständige Konfiguration."""


def load_env() -> None:
    """Liest eine lokale .env ein. Bereits gesetzte Variablen haben Vorrang."""
    load_dotenv()


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    value = _get(name).lower()
    if not value:
        return default
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name}={os.getenv(name)!r} ist kein Wahrheitswert (true/false/1/0/yes/no).")


def _int(name: str, default: int) -> int:
    value = _get(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name}={value!r} ist keine Zahl.") from None


# ---------------------------------------------------------------------------
# Feature-Schalter
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Features:
    mail_watcher: bool
    http_api: bool


def features() -> Features:
    """Defaults entsprechen dem bisherigen Verhalten: nur der Mail-Watcher läuft."""
    return Features(
        mail_watcher=_bool("ENABLE_MAIL_WATCHER", True),
        http_api=_bool("ENABLE_HTTP_API", False),
    )


# ---------------------------------------------------------------------------
# SMTP (nur Mail-Watcher)
# ---------------------------------------------------------------------------

_SMTP_REQUIRED = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD")


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    user: str
    password: str
    sender: str


def smtp() -> SmtpConfig:
    missing = [name for name in _SMTP_REQUIRED if not _get(name)]
    if missing:
        raise ConfigError("Fehlende Variable(n): " + ", ".join(missing))
    user = _get("SMTP_USER")
    return SmtpConfig(
        host=_get("SMTP_HOST"),
        port=_int("SMTP_PORT", 587),
        user=user,
        password=os.environ["SMTP_PASSWORD"],  # Passwort nicht trimmen
        sender=_get("SMTP_FROM") or user,
    )


# ---------------------------------------------------------------------------
# LLM-Fallback (optional)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LlmConfig:
    base_url: str
    api_key: str
    model: str
    max_pages: int  # 0 = alle Seiten


def llm() -> Optional[LlmConfig]:
    """None, wenn kein LLM_API_KEY gesetzt ist: dann nur strukturierte E-Rechnungen."""
    api_key = _get("LLM_API_KEY")
    if not api_key:
        return None
    return LlmConfig(
        base_url=_get("LLM_API_BASE_URL") or "https://openrouter.ai/api/v1",
        api_key=api_key,
        model=_get("LLM_MODEL") or "qwen/qwen3-vl-8b-instruct",
        max_pages=_int("LLM_MAX_PAGES", 3),
    )


# ---------------------------------------------------------------------------
# HTTP-API
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ApiConfig:
    port: int
    token: Optional[str]  # None = keine Authentifizierung
    max_upload_bytes: int


def api() -> ApiConfig:
    port = _int("API_PORT", 8000)
    if not 1 <= port <= 65535:
        raise ConfigError(f"API_PORT={port} liegt nicht zwischen 1 und 65535.")
    max_mb = _int("MAX_UPLOAD_MB", 10)
    if max_mb < 1:
        raise ConfigError(f"MAX_UPLOAD_MB={max_mb} muss mindestens 1 sein.")
    return ApiConfig(
        port=port,
        token=_get("API_TOKEN") or None,
        max_upload_bytes=max_mb * 1024 * 1024,
    )


# ---------------------------------------------------------------------------
# IMAP-Konten (nur Mail-Watcher)
# ---------------------------------------------------------------------------

@dataclass
class ImapAccount:
    host: str
    port: int
    user: str
    password: str
    mailbox: str
    target_recipient: Optional[str] = None


def _account(suffix: str, missing: list[str]) -> Optional[ImapAccount]:
    for name in (f"IMAP_USER{suffix}", f"IMAP_PASSWORD{suffix}"):
        if not _get(name):
            missing.append(name)
    if missing:
        return None
    return ImapAccount(
        host=_get(f"IMAP_HOST{suffix}"),
        port=_int(f"IMAP_PORT{suffix}", 993),
        user=_get(f"IMAP_USER{suffix}"),
        password=os.environ[f"IMAP_PASSWORD{suffix}"],  # Passwort nicht trimmen
        mailbox=_get(f"IMAP_MAILBOX{suffix}") or "INBOX",
        target_recipient=_get(f"IMAP_TARGET_RECIPIENT{suffix}") or None,
    )


def load_accounts() -> list[ImapAccount]:
    """
    Lädt IMAP-Konten aus nummerierten Env-Vars (IMAP_HOST_0, IMAP_HOST_1, …).
    Fallback: IMAP_HOST (ohne Suffix) für ein einzelnes Konto.
    Meldet alle fehlenden Variablen auf einmal (ConfigError).
    """
    suffixes: list[str] = []
    index = 0
    while _get(f"IMAP_HOST_{index}"):
        suffixes.append(f"_{index}")
        index += 1
    if not suffixes and _get("IMAP_HOST"):
        suffixes.append("")
    if not suffixes:
        raise ConfigError(
            "Keine IMAP-Konten konfiguriert. "
            "Bitte IMAP_HOST_0 / IMAP_USER_0 / … oder IMAP_HOST / IMAP_USER / … setzen."
        )

    missing: list[str] = []
    accounts = [_account(suffix, missing) for suffix in suffixes]
    if missing:
        raise ConfigError("Fehlende Variable(n): " + ", ".join(missing))
    return accounts


# ---------------------------------------------------------------------------
# Gesamtprüfung beim Start
# ---------------------------------------------------------------------------

def validate(active: Features) -> list[str]:
    """Prüft die Konfiguration für die aktiven Features; leere Liste = alles in Ordnung."""
    problems: list[str] = []
    if not (active.mail_watcher or active.http_api):
        problems.append("Kein Feature aktiv: ENABLE_MAIL_WATCHER und/oder ENABLE_HTTP_API auf true setzen.")

    if active.mail_watcher:
        for check in (load_accounts, smtp):
            try:
                check()
            except ConfigError as exc:
                problems.append(f"Mail-Watcher: {exc}")

    if active.http_api:
        try:
            api()
        except ConfigError as exc:
            problems.append(f"HTTP-API: {exc}")

    try:
        llm()
    except ConfigError as exc:
        problems.append(f"LLM: {exc}")

    return problems
