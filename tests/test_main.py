import os
import signal
import threading

import pytest

import main


@pytest.fixture
def started(monkeypatch):
    """Ersetzt die blockierenden Teile von main() und merkt sich, was gestartet wurde."""
    calls = []
    monkeypatch.setattr(main, "start_watchers", lambda: calls.append("watcher"))
    monkeypatch.setattr(main, "run_api", lambda: calls.append("api"))
    monkeypatch.setattr(main, "wait_for_signal", lambda: calls.append("wait"))
    return calls


@pytest.fixture
def imap_account(base_env):
    base_env.setenv("IMAP_HOST_0", "imap.example.invalid")
    base_env.setenv("IMAP_USER_0", "user")
    base_env.setenv("IMAP_PASSWORD_0", "pw")
    return base_env


def test_watcher_only_by_default(started, imap_account):
    assert main.main() == 0
    assert started == ["watcher", "wait"]


def test_api_only(started, base_env):
    base_env.setenv("ENABLE_MAIL_WATCHER", "false")
    base_env.setenv("ENABLE_HTTP_API", "true")
    assert main.main() == 0
    assert started == ["api"]


def test_both_features(started, imap_account):
    imap_account.setenv("ENABLE_HTTP_API", "true")
    assert main.main() == 0
    assert started == ["watcher", "api"]


def test_nothing_enabled_aborts(started, base_env, caplog):
    base_env.setenv("ENABLE_MAIL_WATCHER", "false")
    assert main.main() == 1
    assert started == []
    assert "Kein Feature aktiv" in caplog.text


def test_missing_settings_abort_before_start(started, caplog):
    assert main.main() == 1
    assert started == []
    assert "Keine IMAP-Konten" in caplog.text


def test_invalid_switch_aborts(started, base_env, caplog):
    base_env.setenv("ENABLE_HTTP_API", "jein")
    assert main.main() == 1
    assert started == []
    assert "ENABLE_HTTP_API" in caplog.text


def test_warns_without_llm_key(started, imap_account, caplog):
    imap_account.delenv("LLM_API_KEY")
    assert main.main() == 0
    assert "Kein LLM_API_KEY" in caplog.text


def test_start_watchers_one_thread_per_account(monkeypatch, imap_account):
    imap_account.setenv("IMAP_HOST_1", "imap1.example.invalid")
    imap_account.setenv("IMAP_USER_1", "user1")
    imap_account.setenv("IMAP_PASSWORD_1", "pw")
    seen = []
    done = threading.Barrier(3)

    def fake_run(account):
        seen.append(account.user)
        done.wait(timeout=5)

    monkeypatch.setattr("invoice_watcher.run", fake_run)
    main.start_watchers()
    done.wait(timeout=5)
    assert sorted(seen) == ["user", "user1"]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_wait_for_signal_returns_on_signal(signum):
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    timer = threading.Timer(0.2, os.kill, args=(os.getpid(), signum))
    try:
        timer.start()
        main.wait_for_signal()  # hängt ohne funktionierenden Handler
    finally:
        timer.cancel()
        for s, handler in previous.items():
            signal.signal(s, handler)
