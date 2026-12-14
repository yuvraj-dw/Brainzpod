import requests

import sync


def test_get_with_retries_recovers_from_tls_errors(monkeypatch):
    attempts = []

    class Response:
        status_code = 200

    def fake_get(url, **kwargs):
        attempts.append(url)
        if len(attempts) < 3:
            raise requests.exceptions.SSLError("tlsv1 alert internal error")
        return Response()

    monkeypatch.setattr(sync.requests, "get", fake_get)
    monkeypatch.setattr(sync.time, "sleep", lambda _seconds: None)

    result = sync._get_with_retries("https://example.com", label="Test")
    assert result is not None
    assert len(attempts) == 3


def test_get_with_retries_gives_up_after_three(monkeypatch):
    attempts = []

    def fake_get(url, **kwargs):
        attempts.append(url)
        raise requests.exceptions.SSLError("tlsv1 alert internal error")

    monkeypatch.setattr(sync.requests, "get", fake_get)
    monkeypatch.setattr(sync.time, "sleep", lambda _seconds: None)

    assert sync._get_with_retries("https://example.com", label="Test") is None
    assert len(attempts) == 3
