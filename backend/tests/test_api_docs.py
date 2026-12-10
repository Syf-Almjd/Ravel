"""
The API's documentation is off unless the deployment turns it on.
"""

import importlib
import sys

import pytest

import config

DOCS = ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect")


def test_no_documentation_route_is_served_by_default(client):
    app = sys.modules["app"].app
    assert (app.docs_url, app.redoc_url, app.openapi_url) == (None, None, None)
    assert not [route.path for route in app.routes if getattr(route, "path", None) in DOCS]
    for path in DOCS:
        page = client.get(path).text
        assert '"openapi"' not in page and "swagger-ui" not in page.lower() and "redoc.standalone" not in page, path


@pytest.mark.parametrize(("value", "on"), [("true", True), ("TRUE", True), (" true ", True),
                                           ("1", False), ("yes", False), ("false", False), ("", False)])
def test_the_documentation_is_turned_on_only_by_true(monkeypatch, value, on):
    monkeypatch.setenv("RAVEL_API_DOCS", value)
    try:
        assert importlib.reload(config).API_DOCS is on
    finally:
        monkeypatch.delenv("RAVEL_API_DOCS")
        importlib.reload(config)
    assert config.API_DOCS is False
