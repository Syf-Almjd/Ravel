"""
The files the server writes (its database, its signing key and its security policy) go to RAVEL_DATA_DIR when it is
set, and nothing is written into the source tree: the tests run with a data directory of their own.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import config
import database
import middleware
import policy_engine

BACKEND = Path(__file__).resolve().parent.parent
WRITTEN = (".secret_key", "ravel.db", "security_policy.yaml")


def test_the_tests_write_no_file_into_the_source_tree():
    data = Path(os.environ["RAVEL_DATA_DIR"]).resolve()
    assert not data.is_relative_to(BACKEND)
    for path in (database.DB_PATH, middleware.SECRET_KEY_PATH, policy_engine.POLICY_FILE_PATH, config.CHROMA_PERSIST_DIR):
        assert Path(path).resolve().parent == data


def test_a_server_started_with_a_data_directory_writes_its_files_there_and_nowhere_else(tmp_path):
    shipped = BACKEND / "data"
    before = {path.name: path.stat().st_mtime_ns for path in shipped.iterdir()}
    unset = ("RAVEL_JWT_SECRET", "RAVEL_ADMIN_EMAIL", "RAVEL_ADMIN_PASSWORD")
    env = {key: value for key, value in os.environ.items() if key not in unset}
    env["RAVEL_DATA_DIR"] = str(tmp_path)
    started = "from fastapi.testclient import TestClient\nimport app\nwith TestClient(app.app): pass\n"
    subprocess.run([sys.executable, "-c", started], cwd=BACKEND, env=env, check=True, capture_output=True)
    assert {name for name in WRITTEN if (tmp_path / name).is_file()} == set(WRITTEN)
    assert {path.name: path.stat().st_mtime_ns for path in shipped.iterdir()} == before


@pytest.mark.parametrize("left", ["ravel.db", ".secret_key", "security_policy.yaml", "chroma_db"])
def test_a_server_moved_to_a_new_data_directory_does_not_start_while_its_files_are_in_the_old_one(
    tmp_path, monkeypatch, left
):
    old, new = tmp_path / "backend-data", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / left).mkdir() if left == "chroma_db" else (old / left).write_text("x")
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", str(old))
    monkeypatch.setattr(config, "DATA_DIR", str(new))
    with pytest.raises(RuntimeError) as refused:
        config.check_data_dir()
    assert str(refused.value) == (
        f"RAVEL_DATA_DIR is {new}, but {left} is still in {old}: stop the server, move ravel.db, .secret_key, "
        f"security_policy.yaml and chroma_db from {old} into {new}, then start it again."
    )
    (new / left).mkdir() if left == "chroma_db" else (new / left).write_text("x")
    config.check_data_dir()  # once the new directory has its own, the server starts


def test_the_default_data_directory_is_never_refused(monkeypatch, tmp_path):
    (tmp_path / "ravel.db").write_text("x")
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    config.check_data_dir()


def test_a_refused_start_names_the_signing_key_and_writes_no_new_one(tmp_path):
    old, new = tmp_path / "backend-data", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "ravel.db").write_text("x")
    (old / ".secret_key").write_text("k" * 64)
    unset = ("RAVEL_JWT_SECRET", "RAVEL_ADMIN_EMAIL", "RAVEL_ADMIN_PASSWORD")
    env = {key: value for key, value in os.environ.items() if key not in unset}
    env["RAVEL_DATA_DIR"] = str(new)
    # A directory of the test's own stands in for backend/data, which holds the old database and signing key
    started = (f"import config\nconfig.DEFAULT_DATA_DIR = {str(old)!r}\n"
               "from fastapi.testclient import TestClient\nimport app\nwith TestClient(app.app): pass\n")
    run = subprocess.run([sys.executable, "-c", started], cwd=BACKEND, env=env, capture_output=True, text=True)
    assert run.returncode != 0
    assert f"RAVEL_DATA_DIR is {new}, but ravel.db, .secret_key are still in {old}" in run.stderr
    assert sorted(path.name for path in new.iterdir()) == []
