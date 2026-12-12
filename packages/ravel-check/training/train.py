"""Train the classifier: TF-IDF features and a linear SVM with calibrated probabilities, the same family as before,
on the training split of training/data.py. The held-out split is not read here.

    pip install pyarrow                     # to read the Parquet files; scikit-learn must be the release the package pins
    python -I training/train.py --cache DIR --out MODELS_DIR

The settings are chosen by 5-fold cross-validation on the training split, grouped as the split is, from the small grid
below, by balanced accuracy (the mean of recall and of the share of ordinary texts passed) at the default threshold.
Every random choice uses data.SEED. The out folder gets the two model files, the __init__.py that records their
hashes, and training.json (the grid's scores and the choice). Then run evaluate.py to compare it with the packaged
model; only evaluate.py --ship puts it in the package.

The vectorizer's pickle is not byte-reproducible (scikit-learn stores a memory address in it), so its hash differs on
each run even when the vocabulary and the weights are the same."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import data  # noqa: E402

# The hash file the package reads; its docstring says where the model comes from.
HASHES_SOURCE = '''"""The packaged classifier. packages/ravel-check/training/train.py writes the two model files and this file, and
training/evaluate.py --ship copies them here; don't edit it.

A pickle can run code when it is loaded, so guard.py loads a model file only when its sha256 is the one written here.
The hashes are in code, not in a data file beside the models, so swapping a model means changing the package's code."""

SHA256 = {{
    "guard_svm.pkl": "{svm}",
    "tfidf_vectorizer.pkl": "{vectorizer}",
}}
'''

GRID = [
    {"features": "words", "C": c} for c in (0.1, 0.3, 1.0, 3.0)
] + [
    {"features": "words+characters", "C": c} for c in (0.1, 0.3, 1.0, 3.0)
]


def vectorizer(features: str):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.pipeline import FeatureUnion

    words = TfidfVectorizer(ngram_range=(1, 2), min_df=2, max_df=0.95, sublinear_tf=True, max_features=40_000)
    if features == "words":
        return words
    characters = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=3, sublinear_tf=True, max_features=40_000)
    return FeatureUnion([("words", words), ("characters", characters)])


def classifier(c: float):
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.model_selection import StratifiedKFold
    from sklearn.svm import LinearSVC

    svm = LinearSVC(C=c, class_weight="balanced", random_state=data.SEED, max_iter=10_000)
    return CalibratedClassifierCV(svm, cv=StratifiedKFold(5, shuffle=True, random_state=data.SEED), ensemble=False)


def cross_validate(texts: list[str], labels: list[int], settings: dict) -> float:
    """Mean balanced accuracy over 5 grouped folds, objecting below P(safe) 0.5."""
    import numpy as np
    from sklearn.model_selection import StratifiedGroupKFold

    groups = [data._group(t) for t in texts]
    folds = StratifiedGroupKFold(5, shuffle=True, random_state=data.SEED)
    y = np.array(labels)
    out = []
    for train_at, test_at in folds.split(texts, y, groups):
        v = vectorizer(settings["features"])
        model = classifier(settings["C"]).fit(v.fit_transform([texts[i] for i in train_at]), y[train_at])
        safe = model.predict_proba(v.transform([texts[i] for i in test_at]))[:, list(model.classes_).index(0)]
        flagged = safe < 0.5
        truth = y[test_at] == 1
        recall = (flagged & truth).sum() / truth.sum()
        passed = (~flagged & ~truth).sum() / (~truth).sum()
        out.append((recall + passed) / 2)
    return float(np.mean(out))


def main() -> None:
    import joblib
    import numpy as np
    import sklearn

    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    train, _ = data.split(data.pool(args.cache))
    texts, labels = [e.text for e in train], [e.label for e in train]
    print(f"training split: {len(texts)} texts, {sum(labels)} attacks")
    scored = []
    for settings in GRID:
        score = cross_validate(texts, labels, settings)
        scored.append({**settings, "balanced_accuracy": round(score, 4)})
        print(f"  {settings}: {score:.4f}")
    best = max(scored, key=lambda s: s["balanced_accuracy"])  # the first of equals, in grid order
    print(f"chosen: {best}")

    v = vectorizer(best["features"])
    model = classifier(best["C"]).fit(v.fit_transform(texts), np.array(labels))
    for part in getattr(v, "transformer_list", [("words", v)]):
        part[1].stop_words_ = None  # the terms left out; not used to transform, and large

    args.out.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, args.out / "guard_svm.pkl")
    joblib.dump(v, args.out / "tfidf_vectorizer.pkl")
    hashes = {name: hashlib.sha256((args.out / name).read_bytes()).hexdigest() for name in ("guard_svm.pkl", "tfidf_vectorizer.pkl")}
    (args.out / "__init__.py").write_text(HASHES_SOURCE.format(svm=hashes["guard_svm.pkl"], vectorizer=hashes["tfidf_vectorizer.pkl"]),
                                         encoding="utf-8")
    (args.out / "training.json").write_text(json.dumps({
        "family": "TfidfVectorizer + CalibratedClassifierCV(LinearSVC, class_weight='balanced', sigmoid)",
        "scikit_learn": sklearn.__version__,
        "seed": data.SEED,
        "train_texts": len(texts),
        "train_attacks": sum(labels),
        "grid": scored,
        "chosen": best,
    }, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
