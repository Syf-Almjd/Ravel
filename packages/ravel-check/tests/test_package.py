"""The installed distribution: one version, typed, licensed, and what it exports."""

import typing
from importlib import metadata, resources

import ravel


def test_the_version_is_written_once():
    assert metadata.version("ravel-security") == ravel.__version__ == "0.3.0"


def test_the_package_is_typed_and_ships_its_data():
    files = resources.files("ravel")
    assert files.joinpath("py.typed").is_file()
    assert files.joinpath("data", "keyword_blocklist.json").is_file()
    assert {p.name for p in files.joinpath("models").iterdir() if p.name.endswith(".pkl")} == {"guard_svm.pkl", "tfidf_vectorizer.pkl"}


def test_the_distribution_carries_the_licence_and_classifiers():
    meta = metadata.metadata("ravel-security")
    assert meta["License-Expression"] == "MIT" and meta.get_all("License-File") == ["LICENSE"]
    assert {"Typing :: Typed", "Topic :: Security", "Programming Language :: Python :: 3.12"} <= set(meta.get_all("Classifier"))
    assert meta["Requires-Python"] == ">=3.11"


def test_the_annotations_of_the_public_api_resolve():
    hints = typing.get_type_hints(ravel.check)
    assert hints["return"] is ravel.Verdict and hints["policy"] == ravel.Policy | None
    assert hints["direction"] == typing.Literal["input", "output"]
    assert typing.get_type_hints(ravel.Verdict)["reasons"] == tuple[ravel.Finding, ...]


def test_the_public_names():
    assert ravel.__all__ == ["Finding", "ModelIntegrityError", "Policy", "StreamBlocked", "StreamDone", "StreamEvent",
                             "StreamText", "Verdict", "check", "check_stream", "check_stream_async", "__version__"]
    assert ravel.DIRECTIONS == ("input", "output")
