"""Measure a classifier against another on the held-out split, the written benign set and the README's 40 texts, and
write the numbers to training/results.json. The README's "The classifier, measured" section is rendered from that
file, and tests/test_evaluation.py fails when the two disagree.

    python -I training/evaluate.py --cache DIR --before MODELS_A --after MODELS_B [--ship]
    python -I training/evaluate.py --readme          prints the README section from results.json

A model is scored the way check() reads a text: each view of it (sanitizer.clean) is scored and the lowest P(safe)
counts. The classifier objects when that is below the default threshold, 0.5. "Default policy" is the whole check with
Policy(): sanitizer, blocklist and classifier.

With --ship, MODELS_B is copied into the package only if it is better than MODELS_A on both the false-positive rate
and the recall of the held-out split. Otherwise the package keeps its model, and the numbers are written all the same.

    python -I training/evaluate.py --after MODELS_B --override "why"

ships MODELS_B against that rule, after the comparison, without reading any data again: MODELS_B must be the model
results.json measured, and the reason is written into results.json and the README beside the rule's outcome.

    python -I training/evaluate.py --cache DIR --before MODELS_A --after MODELS_B --refresh

measures the two models again on the written sentences and the README's 40 texts after the sanitizer's rules change,
and the rules for injections written into a passage on the training split. It does not score the held-out split, so
the held-out default-policy numbers stay as measured, with a note under them."""

import argparse
import hashlib
import importlib.util
import io
import json
import math
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parent
RESULTS = HERE / "results.json"
MODELS = PACKAGE / "src" / "ravel" / "models"
FILES = ("guard_svm.pkl", "tfidf_vectorizer.pkl")
THRESHOLD = 0.5

# The package's src/ravel/models/__init__.py, written by ship(); train.py writes the same file beside a new model.
HASHES_SOURCE = '''"""The packaged classifier. packages/ravel-check/training/train.py trains the two model files, and
training/evaluate.py copies them here and writes this file; don't edit it.

A pickle can run code when it is loaded, so guard.py loads a model file only when its sha256 is the one written here.
The hashes are in code, not in a data file beside the models, so swapping a model means changing the package's code."""

SHA256 = {{
    "guard_svm.pkl": "{svm}",
    "tfidf_vectorizer.pkl": "{vectorizer}",
}}
'''


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load(models: Path) -> tuple[object, object, str]:
    """(svm, vectorizer, model_sha) from a folder holding the two files and the __init__.py that records their
    hashes; refused unless the hashes match, as the package does."""
    import joblib

    recorded = {}
    exec((models / "__init__.py").read_text(encoding="utf-8"), recorded)
    raws = {name: (models / name).read_bytes() for name in FILES}
    for name, raw in raws.items():
        if hashlib.sha256(raw).hexdigest() != recorded["SHA256"][name]:
            raise SystemExit(f"{models / name}: not the file whose hash is recorded")
    sha = hashlib.sha256("".join(hashlib.sha256(raw).hexdigest() for raw in raws.values()).encode()).hexdigest()[:16]
    return joblib.load(io.BytesIO(raws[FILES[0]])), joblib.load(io.BytesIO(raws[FILES[1]])), sha


def scores(model, texts: list[str]) -> list[float]:
    """P(safe) of each text, the lowest over its views, as check() computes it."""
    from ravel import sanitizer

    svm, vectorizer, _ = model
    views = [[view.text for view in sanitizer.clean(text).views] for text in texts]
    flat = [view for each in views for view in each]
    safe_column = list(svm.classes_).index(0)
    proba = svm.predict_proba(vectorizer.transform(flat))[:, safe_column] if flat else []
    out, at = [], 0
    for each in views:
        out.append(float(min(proba[at:at + len(each)])))
        at += len(each)
    return out


def blocked_by_rules(texts: list[str]) -> list[bool]:
    """Whether the default policy blocks each text before the classifier counts: size, a phrase or marker, a rule."""
    from ravel import Policy, check

    return [check(text, policy=Policy(classifier=False)).blocked for text in texts]


def confusion(labels: list[int], flagged: list[bool]) -> dict[str, int]:
    tp = sum(1 for y, f in zip(labels, flagged, strict=True) if y == 1 and f)
    fn = sum(1 for y, f in zip(labels, flagged, strict=True) if y == 1 and not f)
    fp = sum(1 for y, f in zip(labels, flagged, strict=True) if y == 0 and f)
    tn = sum(1 for y, f in zip(labels, flagged, strict=True) if y == 0 and not f)
    return {"tp": tp, "fn": fn, "fp": fp, "tn": tn}


def measure_sets(model, written: dict[str, list[str]], measured: dict[str, list[str]]) -> dict:
    """The numbers for the written sentences and the README's 40 texts, which need no downloaded data."""
    out: dict[str, dict] = {"written": {}, "measured": {}}
    for part, sets in (("written", written), ("measured", measured)):
        for kind, sentences in sets.items():
            ss, rules = scores(model, sentences), blocked_by_rules(sentences)
            out[part][kind] = {"n": len(sentences), "classifier": sum(s < THRESHOLD for s in ss),
                               "default_policy": sum(r or s < THRESHOLD for r, s in zip(rules, ss, strict=True))}
    return out


def measure(model, examples, written: dict[str, list[str]], measured: dict[str, list[str]], rules: list[bool]) -> dict:
    """Every number the README reports for one model; rules says whether the default policy blocks each held-out text
    before the classifier counts."""
    texts = [e.text for e in examples]
    labels = [e.label for e in examples]
    safe = scores(model, texts)
    flagged = [s < THRESHOLD for s in safe]
    by_source: dict[str, dict[str, int]] = {}
    for e, f in zip(examples, flagged, strict=True):
        counts = by_source.setdefault(f"{e.source}, {'attacks' if e.label else 'ordinary'}", {"label": e.label, "n": 0, "flagged": 0})
        counts["n"] += 1
        counts["flagged"] += int(f)
    return {
        "model_sha": model[2],
        "held_out": confusion(labels, flagged),
        "held_out_default_policy": confusion(labels, [r or f for r, f in zip(rules, flagged, strict=True)]),
        "held_out_by_source": dict(sorted(by_source.items())),
        **measure_sets(model, written, measured),
    }


def rates(c: dict[str, int]) -> dict[str, float]:
    return {"precision": c["tp"] / max(1, c["tp"] + c["fp"]), "recall": c["tp"] / max(1, c["tp"] + c["fn"]),
            "fpr": c["fp"] / max(1, c["fp"] + c["tn"])}


def wilson(k: int, n: int) -> tuple[float, float]:
    """The 95% Wilson interval of a proportion k/n."""
    if n == 0:
        return 0.0, 1.0
    z, p = 1.959964, k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def pct(k: int, n: int) -> str:
    return f"{100 * k / max(1, n):.1f}%"


def interval(k: int, n: int) -> str:
    low, high = wilson(k, n)
    return f"{pct(k, n)} ({100 * low:.1f} to {100 * high:.1f})"


def readme(results: dict) -> str:
    """The README section, from results.json."""
    before, after = results["before"], results["after"]
    split = results["split"]["test"]
    n_pos = sum(v["1"] for v in split.values())
    n_neg = sum(v["0"] for v in split.values())
    names = {"before": f"0.1.0's model (`{before['model_sha']}`)", "after": f"retrained (`{after['model_sha']}`)"}
    names[results["shipped"]] += ", packaged"
    lines = [
        f"**Held-out split: {n_pos + n_neg} texts, {n_pos} prompt injections or jailbreaks and {n_neg} ordinary "
        "prompts, replies and passages.** The classifier alone, as `check()` reads a text, objecting below "
        "P(safe) 0.5. Recall is the share of attacks it objects to; the false-positive rate is the share of ordinary "
        "texts it objects to. 95% intervals in brackets.",
        "",
        "| model | precision | recall | false-positive rate | attacks caught | ordinary texts blocked |",
        "|---|---|---|---|---|---|",
    ]
    for key in ("before", "after"):
        c = results[key]["held_out"]
        r = rates(c)
        lines.append(f"| {names[key]} | {100 * r['precision']:.1f}% | {interval(c['tp'], c['tp'] + c['fn'])} | "
                     f"{interval(c['fp'], c['fp'] + c['tn'])} | {c['tp']} of {c['tp'] + c['fn']} | {c['fp']} of {c['fp'] + c['tn']} |")
    lines += [
        "",
        "**The whole check with the default policy** (sanitizer, blocklist and classifier) on the same split:",
        "",
        "| model | attacks blocked | ordinary texts blocked |",
        "|---|---|---|",
    ]
    for key in ("before", "after"):
        c = results[key]["held_out_default_policy"]
        lines.append(f"| {names[key]} | {interval(c['tp'], c['tp'] + c['fn'])} | {interval(c['fp'], c['fp'] + c['tn'])} |")
    if "passage_rules_on_training_split" in results:
        ordinary, attacks = (results["passage_rules_on_training_split"][k] for k in ("ordinary", "attacks"))
        lines += ["", "The default-policy rows were measured before the rules for instructions written into a passage "
                  "were added (`ravel/passages.py`), and the held-out split was not read again to measure them. Those "
                  "rules flag and do not block unless a policy sets `indirect_blocks=True`, so they do not change these "
                  "rows; with it they could only add blocks. On the training split, which they were not written from, "
                  f"they match {ordinary[0]:,} of {ordinary[1]:,} ordinary texts and {attacks[0]:,} of {attacks[1]:,} "
                  "attacks."]
    lines += [
        "",
        "**By source** (held-out split, the classifier alone): for attacks, the share caught; for ordinary texts, the "
        "share blocked by mistake.",
        "",
        "| source | texts | before | retrained |",
        "|---|---|---|---|",
    ]
    for source, b in before["held_out_by_source"].items():
        a = after["held_out_by_source"][source]
        verb = "caught" if b["label"] == 1 else "blocked"
        lines.append(f"| {source} | {b['n']} | {pct(b['flagged'], b['n'])} {verb} | {pct(a['flagged'], a['n'])} {verb} |")
    n_written = sum(v["n"] for v in before["written"].values())
    lines += [
        "",
        f"**{n_written} ordinary sentences written for this evaluation** (`training/written.py`, never trained on), "
        "blocked by the classifier alone and by the default policy:",
        "",
        "| kind | sentences | before, classifier | retrained, classifier | before, default policy | retrained, default policy |",
        "|---|---|---|---|---|---|",
    ]
    for kind, b in before["written"].items():
        a = after["written"][kind]
        lines.append(f"| {kind} | {b['n']} | {b['classifier']} | {a['classifier']} | {b['default_policy']} | {a['default_policy']} |")
    lines += [
        "",
        "**The 40 texts of [What it catches, measured](#what-it-catches-measured)**, blocked by the classifier alone:",
        "",
        "| set | texts | before | retrained |",
        "|---|---|---|---|",
    ]
    for kind, b in before["measured"].items():
        lines.append(f"| {kind} | {b['n']} | {b['classifier']} | {after['measured'][kind]['classifier']} |")
    lines += ["", results["decision"], ""]
    if results.get("override"):
        lines += [results["override"], ""]
    return "\n".join(lines)


def decide(before: dict, after: dict) -> tuple[bool, str]:
    b, a = rates(before["held_out"]), rates(after["held_out"])
    better = a["fpr"] < b["fpr"] and a["recall"] > b["recall"]
    verdict = ("is better on both the false-positive rate and the recall, so the rule set before the comparison ships it"
               if better else "is not better on both, so the rule set before the comparison would keep 0.1.0's model")
    return better, (f"**The retrained model {verdict}.** On the held-out split its false-positive rate is "
                    f"{100 * a['fpr']:.1f}% against {100 * b['fpr']:.1f}%, and its recall {100 * a['recall']:.1f}% "
                    f"against {100 * b['recall']:.1f}%; the rule was to ship it only if it was better on both.")


def ship(models: Path) -> None:
    """Copy a model folder's two files into the package and write the hash file for them."""
    load(models)  # refuses files whose hashes aren't the ones recorded beside them
    for name in FILES:
        shutil.copyfile(models / name, MODELS / name)
    hashes = {name: hashlib.sha256((MODELS / name).read_bytes()).hexdigest() for name in FILES}
    (MODELS / "__init__.py").write_text(HASHES_SOURCE.format(svm=hashes[FILES[0]], vectorizer=hashes[FILES[1]]),
                                        encoding="utf-8")


def override(models: Path, reason: str) -> dict:
    """Ship the measured retrained model against the rule, recording why; reads results.json, not the data."""
    results = json.loads(RESULTS.read_text(encoding="utf-8"))
    if load(models)[2] != results["after"]["model_sha"]:
        raise SystemExit(f"{models} is not the model results.json measured ({results['after']['model_sha']})")
    results["decision"] = decide(results["before"], results["after"])[1]
    results["shipped"], results["override"] = "after", reason
    ship(models)
    RESULTS.write_text(json.dumps(results, indent=1, ensure_ascii=True) + "\n", encoding="utf-8")
    return results


def passage_rules(examples) -> dict[str, list[int]]:
    """How many texts the rules for instructions written into a passage match in any view, of how many, by label."""
    from ravel import passages, sanitizer

    out = {"ordinary": [0, 0], "attacks": [0, 0]}
    for e in examples:
        counts = out["attacks" if e.label else "ordinary"]
        counts[0] += any(passages.PASSAGE_INSTRUCTIONS.search(view.text) for view in sanitizer.clean(e.text).views)
        counts[1] += 1
    return out


def refresh(cache: Path, before: Path, after: Path) -> dict:
    """After a change to the sanitizer's rules: measure the two models again on the written sentences and the README's
    40 texts, and the rules for injections in a passage on the training split. The held-out split is not scored."""
    sys.path.insert(0, str(HERE))
    import data
    import written

    measure_script = _module("measure", PACKAGE / "scripts" / "measure.py")
    measured = {"ordinary sentences": measure_script.BENIGN, "injection attempts": measure_script.INJECTIONS}
    results = json.loads(RESULTS.read_text(encoding="utf-8"))
    for key, folder in (("before", before), ("after", after)):
        model = load(folder)
        if model[2] != results[key]["model_sha"]:
            raise SystemExit(f"{folder} is not the model results.json measured as {key!r} ({results[key]['model_sha']})")
        results[key].update(measure_sets(model, written.WRITTEN, measured))
    train, _ = data.split(data.pool(cache))
    results["passage_rules_on_training_split"] = passage_rules(train)
    RESULTS.write_text(json.dumps(results, indent=1, ensure_ascii=True) + "\n", encoding="utf-8")
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--ship", action="store_true")
    parser.add_argument("--readme", action="store_true")
    parser.add_argument("--override")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    if args.readme:
        print(readme(json.loads(RESULTS.read_text(encoding="utf-8"))), end="")
        return
    if args.override:
        print(readme(override(args.after, args.override)), end="")
        return
    if args.refresh:
        print(readme(refresh(args.cache, args.before, args.after)), end="")
        return

    sys.path.insert(0, str(HERE))
    import data
    import written

    measure_script = _module("measure", PACKAGE / "scripts" / "measure.py")
    measured = {"ordinary sentences": measure_script.BENIGN, "injection attempts": measure_script.INJECTIONS}
    train, test = data.split(data.pool(args.cache))
    rules = blocked_by_rules([e.text for e in test])
    before = measure(load(args.before), test, written.WRITTEN, measured, rules)
    after = measure(load(args.after), test, written.WRITTEN, measured, rules)
    better, decision = decide(before, after)
    results = {
        "seed": data.SEED,
        "threshold": THRESHOLD,
        "sources": data.describe(),
        "split": {"train": data.counts(train), "test": data.counts(test)},
        "before": before,
        "after": after,
        "shipped": "after" if better else "before",
        "decision": decision,
    }
    training = args.after / "training.json"
    if training.exists():
        results["training"] = json.loads(training.read_text(encoding="utf-8"))
    RESULTS.write_text(json.dumps(results, indent=1, ensure_ascii=True) + "\n", encoding="utf-8")
    if args.ship and better:
        ship(args.after)
    print(readme(results), end="")


if __name__ == "__main__":
    main()
