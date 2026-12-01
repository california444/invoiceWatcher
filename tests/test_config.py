import pytest

import config
from config import ConfigError, Features

WATCHER_ONLY = Features(mail_watcher=True, http_api=False)
API_ONLY = Features(mail_watcher=False, http_api=True)


def set_account(env, suffix="_0", **overrides):
    values = {"HOST": "imap.example.invalid", "USER": "user", "PASSWORD": "pw", **overrides}
    for key, value in values.items():
        env.setenv(f"IMAP_{key}{suffix}", value)


# ---------------------------------------------------------------------------
# Feature-Schalter
# ---------------------------------------------------------------------------

def test_features_defaults_keep_previous_behaviour():
    assert config.features() == WATCHER_ONLY


@pytest.mark.parametrize("value, expected", [
    ("true", True), ("TRUE", True), ("1", True), ("yes", True), ("on", True),
    ("false", False), ("0", False), ("No", False), ("off", False), (" true ", True),
])
def test_features_parses_bool(base_env, value, expected):
    base_env.setenv("ENABLE_HTTP_API", value)
    assert config.features().http_api is expected


def test_features_empty_value_uses_default(base_env):
    base_env.setenv("ENABLE_MAIL_WATCHER", "")
    assert config.features().mail_watcher is True


def test_features_invalid_value(base_env):
    base_env.setenv("ENABLE_MAIL_WATCHER", "vielleicht")
    with pytest.raises(ConfigError, match="ENABLE_MAIL_WATCHER"):
        config.features()


# ---------------------------------------------------------------------------
# SMTP und LLM
# ---------------------------------------------------------------------------

def test_smtp_sender_defaults_to_user(base_env):
    smtp = config.smtp()
    assert (smtp.port, smtp.sender) == (587, "watcher@example.invalid")
    base_env.setenv("SMTP_FROM", "rechnung@example.invalid")
    assert config.smtp().sender == "rechnung@example.invalid"


def test_smtp_reports_all_missing(base_env):
    base_env.delenv("SMTP_HOST")
    base_env.delenv("SMTP_PASSWORD")
    with pytest.raises(ConfigError, match="SMTP_HOST, SMTP_PASSWORD"):
        config.smtp()


def test_llm_optional(base_env):
    assert config.llm().model == "test-model"
    base_env.delenv("LLM_API_KEY")
    assert config.llm() is None


def test_llm_invalid_max_pages(base_env):
    base_env.setenv("LLM_MAX_PAGES", "drei")
    with pytest.raises(ConfigError, match="LLM_MAX_PAGES"):
        config.llm()


# ---------------------------------------------------------------------------
# IMAP-Konten
# ---------------------------------------------------------------------------

def test_load_accounts_numbered(base_env):
    for i in (0, 1):
        set_account(base_env, f"_{i}", HOST=f"imap{i}.example.invalid", USER=f"user{i}")
    base_env.setenv("IMAP_PORT_1", "143")
    base_env.setenv("IMAP_TARGET_RECIPIENT_1", "rechnung@example.invalid")

    a, b = config.load_accounts()
    assert (a.host, a.port, a.mailbox, a.target_recipient) == ("imap0.example.invalid", 993, "INBOX", None)
    assert (b.host, b.port, b.target_recipient) == ("imap1.example.invalid", 143, "rechnung@example.invalid")


def test_load_accounts_single_fallback(base_env):
    set_account(base_env, "")
    [account] = config.load_accounts()
    assert account.host == "imap.example.invalid"


def test_load_accounts_none_configured():
    with pytest.raises(ConfigError, match="Keine IMAP-Konten"):
        config.load_accounts()


def test_load_accounts_reports_all_missing(base_env):
    set_account(base_env, "_0")
    base_env.delenv("IMAP_PASSWORD_0")
    base_env.setenv("IMAP_HOST_1", "imap1.example.invalid")
    with pytest.raises(ConfigError, match="IMAP_PASSWORD_0, IMAP_USER_1, IMAP_PASSWORD_1"):
        config.load_accounts()


# ---------------------------------------------------------------------------
# Gesamtprüfung
# ---------------------------------------------------------------------------

def test_validate_watcher_ok(base_env):
    set_account(base_env)
    assert config.validate(WATCHER_ONLY) == []


def test_validate_nothing_enabled():
    [problem] = config.validate(Features(mail_watcher=False, http_api=False))
    assert "Kein Feature aktiv" in problem


def test_validate_watcher_collects_problems(base_env):
    base_env.delenv("SMTP_USER")
    problems = config.validate(WATCHER_ONLY)
    assert len(problems) == 2
    assert "Keine IMAP-Konten" in problems[0]
    assert "SMTP_USER" in problems[1]


def test_validate_api_needs_no_watcher_settings(base_env):
    base_env.delenv("SMTP_HOST")
    base_env.delenv("LLM_API_KEY")
    assert config.validate(API_ONLY) == []


# ---------------------------------------------------------------------------
# HTTP-API
# ---------------------------------------------------------------------------

def test_api_defaults():
    api = config.api()
    assert (api.port, api.token, api.max_upload_bytes) == (8000, None, 10 * 1024 * 1024)


def test_api_token_and_limits(base_env):
    base_env.setenv("API_TOKEN", "geheim")
    base_env.setenv("API_PORT", "8080")
    base_env.setenv("MAX_UPLOAD_MB", "2")
    api = config.api()
    assert (api.port, api.token, api.max_upload_bytes) == (8080, "geheim", 2 * 1024 * 1024)


@pytest.mark.parametrize("name, value", [
    ("API_PORT", "0"), ("API_PORT", "70000"), ("API_PORT", "http"), ("MAX_UPLOAD_MB", "0"),
])
def test_api_invalid_values(base_env, name, value):
    base_env.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        config.api()


def test_validate_api_reports_invalid_port(base_env):
    base_env.setenv("API_PORT", "x")
    [problem] = config.validate(API_ONLY)
    assert problem.startswith("HTTP-API:")
