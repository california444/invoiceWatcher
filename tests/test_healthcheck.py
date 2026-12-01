import io

import pytest

import healthcheck


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeServer:
    """Ersetzt urlopen: merkt sich die URLs und liefert `answer` (Bytes oder Ausnahme)."""

    def __init__(self):
        self.urls: list[str] = []
        self.answer: bytes | Exception = b"ok"

    def urlopen(self, url, timeout):
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return FakeResponse(self.answer)


@pytest.fixture
def server(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", fake.urlopen)
    return fake


def test_without_api_always_healthy(server):
    assert healthcheck.main() == 0
    assert server.urls == []


def test_api_ok(server, base_env):
    base_env.setenv("ENABLE_HTTP_API", "true")
    base_env.setenv("API_PORT", "8080")
    assert healthcheck.main() == 0
    assert server.urls == ["http://127.0.0.1:8080/health"]


@pytest.mark.parametrize("answer", [b"kaputt", ConnectionRefusedError("refused")])
def test_api_unhealthy(server, base_env, answer):
    base_env.setenv("ENABLE_HTTP_API", "true")
    server.answer = answer
    assert healthcheck.main() == 1


def test_invalid_config_is_unhealthy(server, base_env):
    base_env.setenv("ENABLE_HTTP_API", "kaputt")
    assert healthcheck.main() == 1
