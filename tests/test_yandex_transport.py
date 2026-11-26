"""Transport contract tests do not claim access to a live Yandex account."""
import logging

import httpx

from rail_tracker.yandex import station_schedule


def test_success_uses_authorization_and_never_logs_key(monkeypatch, caplog):
    secret = "test-secret-do-not-log"
    original_client = httpx.Client

    def upstream(request):
        assert request.headers["Authorization"] == secret
        assert "apikey" not in request.url.params
        assert secret not in str(request.url)
        assert request.url.host == "api.rasp.yandex.net"
        return httpx.Response(200, json={"schedule": [], "pagination": {"total": 0}})

    def client(**kwargs):
        return original_client(transport=httpx.MockTransport(upstream), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    with caplog.at_level(logging.INFO, logger="httpx"):
        result = station_schedule(secret, "s2006004", "2026-11-25")
    assert result["schedule"] == []
    assert secret not in caplog.text
