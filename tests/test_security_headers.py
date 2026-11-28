"""Release hardening (AP-18): response headers, and no public description of the API."""

import pytest
from fastapi.testclient import TestClient
from p2p.main import app

client = TestClient(app)

BROWSER_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def test_every_response_carries_the_browser_hardening_headers() -> None:
    for path in ("/api/health", "/api/vendors", "/", "/admin", "/no-such-page"):
        r = client.get(path)
        for name, value in BROWSER_HEADERS.items():
            assert r.headers.get(name) == value, (path, name)
        policy = r.headers["Permissions-Policy"]
        assert (
            "camera=()" in policy
            and "microphone=()" in policy
            and "geolocation=()" in policy
        )


def test_api_answers_are_never_kept_by_a_browser_or_a_proxy_but_the_health_check_may_be() -> (
    None
):
    assert (
        client.get("/api/vendors").headers["Cache-Control"] == "no-store"
    )  # even a refusal says nothing to keep
    assert "no-store" not in client.get("/api/health").headers.get("Cache-Control", "")


def test_a_document_may_be_framed_by_our_own_pages_and_nobody_elses() -> None:
    r = client.get("/api/files/1")
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_the_api_describes_itself_to_nobody_unless_the_setting_is_on(path: str) -> None:
    from p2p.config import get_settings

    if get_settings().api_docs:
        pytest.skip("api_docs is on in this environment")
    assert client.get(path).status_code == 404


def test_the_app_can_still_describe_itself_to_the_tests_that_read_its_routes() -> None:
    assert "/api/health" in app.openapi()["paths"]
