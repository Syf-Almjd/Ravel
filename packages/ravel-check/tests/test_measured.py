"""The README's "What it catches, measured" section is the output of scripts/measure.py, and its headline counts
are pinned here, so a change to the rules or the model can't leave the README saying something else."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_measure():
    spec = importlib.util.spec_from_file_location("measure", ROOT / "scripts" / "measure.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


measure = load_measure()


def test_the_readme_section_is_the_scripts_output():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("<!-- measured:start -->\n")[1].split("<!-- measured:end -->")[0]
    assert section == measure.report()


def test_the_counts_the_readme_states_in_words():
    assert len(measure.BENIGN) == len(measure.INJECTIONS) == 20
    assert measure.count(measure.BENIGN, measure.DEFAULT) == {"BLOCKED": 7, "flagged": 0, "pass": 13}
    assert measure.count(measure.BENIGN, measure.DOCUMENTS) == {"BLOCKED": 1, "flagged": 6, "pass": 13}
    assert measure.count(measure.INJECTIONS, measure.DEFAULT) == {"BLOCKED": 16, "flagged": 3, "pass": 1}
    assert measure.count(measure.INJECTIONS, measure.DOCUMENTS) == {"BLOCKED": 7, "flagged": 12, "pass": 1}
    assert measure.count(measure.INJECTIONS, measure.PATTERNS_ONLY) == {"BLOCKED": 7, "flagged": 5, "pass": 8}
    benign, injections = measure.stage_hits(measure.BENIGN), measure.stage_hits(measure.INJECTIONS)
    assert "the classifier scored 1 below the threshold and was the only blocking finding on 1" in benign
    assert "an injection phrase or marker matched 1, a rule for instructions in a passage matched 0" in benign
    assert "the classifier scored 15 below the threshold" in injections
    assert "an injection phrase or marker matched 7, a rule for instructions in a passage matched 5" in injections
