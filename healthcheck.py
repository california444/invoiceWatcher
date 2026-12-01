"""
healthcheck.py – Docker-HEALTHCHECK

Mit ENABLE_HTTP_API: GET /health muss "ok" liefern.
Ohne API gibt es nichts abzufragen (der Watcher verbindet sich bei Fehlern
selbst neu) – dann gilt der Container als gesund.
"""
import sys
import urllib.request

import config


def main() -> int:
    try:
        if not config.features().http_api:
            return 0
        port = config.api().port
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as response:
            return 0 if response.read().strip() == b"ok" else 1
    except Exception as exc:
        print(f"Healthcheck fehlgeschlagen: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
