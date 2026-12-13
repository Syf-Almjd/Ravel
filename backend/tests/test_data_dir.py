"""
The files the server writes (its database, its signing key and its security policy) go to RAVEL_DATA_DIR when it is
set, and nothing is written into the source tree: the tests run with a data directory of their own.
"""

import os
import subprocess
import sys
from pathlib import Path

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
