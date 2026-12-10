"""
The training script writes the model into the ravel-check package together with the hashes the package checks.
"""

import hashlib
import importlib.util
import os

from ravel import guard as ravel_guard

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "train_guard.py")


def load_script():
    spec = importlib.util.spec_from_file_location("train_guard", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_writes_into_the_package_and_its_hash_file_is_the_packaged_one():
    script = load_script()
    packaged = os.path.dirname(ravel_guard.__file__)
    repo_copy = os.path.realpath(script.MODELS_DIR)
    assert repo_copy.endswith(os.path.join("packages", "ravel-check", "src", "ravel", "models"))
    with open(os.path.join(repo_copy, "__init__.py"), encoding="utf-8") as f:
        assert f.read() == script.HASHES_SOURCE.format(
            svm=ravel_guard.SHA256["guard_svm.pkl"], vectorizer=ravel_guard.SHA256["tfidf_vectorizer.pkl"]
        )
    assert os.path.isdir(packaged)


def test_a_training_run_writes_both_files_and_the_hashes_of_exactly_those_files(tmp_path, capsys):
    script = load_script()
    script.train(models_dir=str(tmp_path))
    capsys.readouterr()

    written = {}
    exec((tmp_path / "__init__.py").read_text(encoding="utf-8"), written)
    assert written["SHA256"] == {
        name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        for name in ("guard_svm.pkl", "tfidf_vectorizer.pkl")
    }
    assert sorted(p.name for p in tmp_path.iterdir()) == ["__init__.py", "guard_svm.pkl", "tfidf_vectorizer.pkl"]
