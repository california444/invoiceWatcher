"""
main.py – Einstiegspunkt

Startet je nach Feature-Schalter:
  ENABLE_MAIL_WATCHER=true  → je IMAP-Konto ein Daemon-Thread (invoice_watcher.run)
  ENABLE_HTTP_API=true      → HTTP-API (uvicorn) im Hauptthread

Läuft nur der Watcher, wartet der Hauptthread auf SIGTERM/SIGINT. Python als
PID 1 im Container ignoriert SIGTERM sonst, und docker stop wartet bis zum
SIGKILL. Mit API übernimmt uvicorn das Signal-Handling.

Starten:
  cp .env.example .env   # Zugangsdaten eintragen
  pip install -r requirements.txt
  python main.py
"""
import logging
import os
import signal
import sys
import threading

import config

logger = logging.getLogger("main")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    config.load_env()

    # Vom Docker-Build gesetzt (siehe Dockerfile); lokal leer.
    if os.getenv("APP_REVISION"):
        logger.info("Revision %s (Basis-Image %s)",
                    os.getenv("APP_REVISION"), os.getenv("APP_BASE_IMAGE") or "?")

    try:
        active = config.features()
    except config.ConfigError as exc:
        logger.error("%s", exc)
        return 1

    problems = config.validate(active)
    if problems:
        logger.error("Konfiguration unvollständig – Start abgebrochen:")
        for problem in problems:
            logger.error("  %s", problem)
        return 1

    logger.info("Aktiv: Mail-Watcher %s, HTTP-API %s",
                "an" if active.mail_watcher else "aus",
                "an" if active.http_api else "aus")
    if config.llm() is None:
        logger.warning("Kein LLM_API_KEY gesetzt – nur strukturierte E-Rechnungen "
                       "(XRechnung, ZUGFeRD/Factur-X) werden verarbeitet.")

    if active.mail_watcher:
        start_watchers()

    if active.http_api:
        run_api()
    else:
        wait_for_signal()
    logger.info("Beendet.")
    return 0


def start_watchers() -> None:
    """Startet je IMAP-Konto einen Daemon-Thread; sie enden mit dem Hauptthread."""
    from invoice_watcher import run

    accounts = config.load_accounts()
    logger.info("%d IMAP-Konto/Konten geladen.", len(accounts))
    for account in accounts:
        threading.Thread(target=run, args=(account,), daemon=True, name=account.user).start()


def _skip_health_check(record: logging.LogRecord) -> bool:
    """Unterdrückt Access-Logs für GET /health (Docker-Healthcheck alle paar Sekunden)."""
    # uvicorn.access: args = (client_addr, method, path, http_version, status_code)
    args = record.args
    return not (isinstance(args, tuple) and len(args) >= 3 and args[2] == "/health")


def run_api() -> None:
    """Blockiert, bis uvicorn per SIGTERM/SIGINT beendet wird."""
    import uvicorn

    from api import app

    api = config.api()
    if api.token is None:
        logger.warning("HTTP-API ohne Authentifizierung (kein API_TOKEN) – "
                       "nur im vertrauenswürdigen Netz betreiben.")
    logger.info("HTTP-API auf Port %d.", api.port)
    logging.getLogger("uvicorn.access").addFilter(_skip_health_check)
    uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=api.port, log_config=None)).run()


def wait_for_signal() -> None:
    """Blockiert den Hauptthread, bis SIGTERM oder SIGINT eintrifft."""
    stop = threading.Event()

    def handle(signum, _frame):
        logger.info("%s empfangen – beende.", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    stop.wait()


if __name__ == "__main__":
    sys.exit(main())
