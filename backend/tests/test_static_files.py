"""
Static files are served only from the built frontend directory.
"""

import os
import sys

import pytest

SECRET = "not for the browser"


@pytest.fixture
def build(tmp_path, monkeypatch):
    """A built frontend with one asset, beside a file that isn't part of it."""
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text("<html>index</html>")
    (public / "favicon.ico").write_text("icon")
    (public / "sub").mkdir()
    (public / "sub" / "page.html").write_text("<html>page</html>")
    (tmp_path / "private.txt").write_text(SECRET)
    monkeypatch.setattr(sys.modules["app"], "nuxt_output_path", str(public))
    return public


def test_a_file_of_the_build_is_served(client, build):
    assert client.get("/favicon.ico").text == "icon"
    assert client.get("/sub/page.html").text == "<html>page</html>"


def test_a_page_route_gets_the_index(client, build):
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    assert resp.text == "<html>index</html>"


@pytest.mark.parametrize(
    "path",
    [
        "/%2e%2e/private.txt",
        "/%2e%2e%2fprivate.txt",
        "/..%2fprivate.txt",
        "/sub/%2e%2e/%2e%2e/private.txt",
        "/%252e%252e%252fprivate.txt",
        "/..%5cprivate.txt",
        "/%2e%2e%5cprivate.txt",
        "/favicon.ico%00/../../private.txt",
    ],
)
def test_a_path_that_leaves_the_build_gets_the_index(client, build, path):
    resp = client.get(path)
    assert SECRET not in resp.text
    assert resp.text == "<html>index</html>"


@pytest.mark.parametrize(
    "fallback_path",
    [
        "../private.txt",
        "../public/../private.txt",
        "sub/../../private.txt",
        "..\\private.txt",
        "{outside}",
        "/{outside}",
        "\x00",
    ],
)
def test_the_handler_itself_keeps_to_the_build(build, fallback_path):
    """What the route receives after decoding, whatever the server in front normalised."""
    import asyncio

    outside = str(build.parent / "private.txt")
    resp = asyncio.run(sys.modules["app"].serve_nuxt_spa(fallback_path.replace("{outside}", outside)))
    assert os.path.realpath(resp.path) == os.path.realpath(build / "index.html")


def test_a_link_in_the_build_that_points_outside_it_is_not_followed(client, build):
    os.symlink(build.parent / "private.txt", build / "link.txt")
    resp = client.get("/link.txt")
    assert SECRET not in resp.text
    assert resp.text == "<html>index</html>"


def test_a_link_that_stays_inside_the_build_is_served(client, build):
    os.symlink(build / "favicon.ico", build / "icon-link.ico")
    assert client.get("/icon-link.ico").text == "icon"


def test_a_build_directory_reached_through_a_link_is_served(client, build, monkeypatch):
    os.symlink(build, build.parent / "current")
    monkeypatch.setattr(sys.modules["app"], "nuxt_output_path", str(build.parent / "current"))
    assert client.get("/favicon.ico").text == "icon"
    assert SECRET not in client.get("/%2e%2e/private.txt").text


def test_a_directory_of_the_build_gets_the_index(client, build):
    assert client.get("/sub").text == "<html>index</html>"
