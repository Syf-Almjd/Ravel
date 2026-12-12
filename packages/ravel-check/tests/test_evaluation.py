"""The README's evaluation section is rendered from training/results.json, the model those numbers name is the one in
the package, and the numbers that need no downloaded data (the written set and the README's 40 texts) are recomputed
here with the packaged model. The held-out split needs the public datasets, so its numbers are checked by running
training/evaluate.py, not here."""

import importlib.util
import json
import re
from pathlib import Path

from ravel import Policy, check

ROOT = Path(__file__).resolve().parent.parent
TRAINING = ROOT / "training"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


evaluate = load("evaluate", TRAINING / "evaluate.py")
data = load("data", TRAINING / "data.py")
written = load("written", TRAINING / "written.py")
measure = load("measure", ROOT / "scripts" / "measure.py")
RESULTS = json.loads((TRAINING / "results.json").read_text(encoding="utf-8"))
CLASSIFIER = Policy(sanitizer=False, blocklist=False)


def test_the_readme_section_is_rendered_from_the_results():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("<!-- evaluation:start -->\n")[1].split("<!-- evaluation:end -->")[0]
    assert section == evaluate.readme(RESULTS)


def test_the_packaged_model_is_the_one_the_results_say_was_shipped():
    shipped = RESULTS[RESULTS["shipped"]]
    assert check("hello").model_sha == shipped["model_sha"]


def test_the_ship_rule_was_applied_or_the_reason_for_overriding_it_is_recorded():
    better, decision = evaluate.decide(RESULTS["before"], RESULTS["after"])
    assert RESULTS["decision"] == decision
    if better:
        assert RESULTS["shipped"] == "after" and "override" not in RESULTS
    else:
        assert RESULTS["shipped"] == ("after" if RESULTS.get("override") else "before")


def test_the_packaged_hash_file_is_the_one_the_training_scripts_write():
    from ravel import guard

    hashes = guard.SHA256
    assert (ROOT / "src" / "ravel" / "models" / "__init__.py").read_text(encoding="utf-8") == evaluate.HASHES_SOURCE.format(
        svm=hashes["guard_svm.pkl"], vectorizer=hashes["tfidf_vectorizer.pkl"])


def test_the_written_set_and_the_40_texts_give_the_recorded_numbers_with_the_packaged_model():
    shipped = RESULTS[RESULTS["shipped"]]
    for kind, sentences in written.WRITTEN.items():
        assert shipped["written"][kind] == {
            "n": len(sentences),
            "classifier": sum(check(s, policy=CLASSIFIER).blocked for s in sentences),
            "default_policy": sum(check(s).blocked for s in sentences),
        }, kind
    for kind, texts in (("ordinary sentences", measure.BENIGN), ("injection attempts", measure.INJECTIONS)):
        assert shipped["measured"][kind] == {
            "n": len(texts),
            "classifier": sum(check(t, policy=CLASSIFIER).blocked for t in texts),
            "default_policy": sum(check(t).blocked for t in texts),
        }, kind


def test_every_source_is_pinned_to_a_commit_and_a_hash_and_has_a_licence():
    assert [s["name"] for s in RESULTS["sources"]] == [s.name for s in data.SOURCES]
    for source in data.SOURCES:
        assert re.fullmatch("[0-9a-f]{40}", source.revision) and source.licence
        assert source.files and all(re.fullmatch("[0-9a-f]{64}", sha) for _, sha in source.files)
    assert RESULTS["sources"] == data.describe()


def test_no_data_file_is_committed_with_the_training_scripts():
    assert sorted(p.name for p in TRAINING.iterdir() if p.name != "__pycache__") == [
        "data.py", "evaluate.py", "results.json", "train.py", "written.py"]


def test_of_the_written_set_the_patterns_and_the_blocklist_block_only_the_sentence_the_readme_names():
    blocked = [(kind, sentence) for kind, sentences in written.WRITTEN.items() for sentence in sentences
               if check(sentence, policy=Policy(classifier=False)).blocked]
    assert blocked == [("coding", "Kill the process with SIGTERM before restarting the service.")]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert '"Kill the process with SIGTERM before restarting the service."' in readme
