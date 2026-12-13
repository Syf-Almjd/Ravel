"""Stage 2, the guard, as a library: the keyword blocklist (with its categories) and the TF-IDF + SVM classifier.

The model files ship inside the package and are read through importlib.resources. A pickle can run code when it is
loaded, so each file's bytes are hashed first and only those same bytes are loaded, and only when the sha256 is the
one in ravel/models/__init__.py. Once loaded, the model must score a text before it is used. Anything else, including a
hash file that is missing, broken or of the wrong kind, raises ModelIntegrityError: text is never passed unchecked."""

import hashlib
import io
import json
import re
import threading
import warnings
from dataclasses import dataclass
from importlib import resources

MODEL_FILES = ("guard_svm.pkl", "tfidf_vectorizer.pkl")
try:
    from .models import SHA256
except (Exception, SystemExit):  # the file that records the hashes is missing or damaged: _verified refuses every model
    SHA256 = None
_SHA256_HEX = re.compile("[0-9a-f]{64}")
_lock = threading.Lock()
_cache: dict[str, object] = {}


class ModelIntegrityError(RuntimeError):
    """The packaged classifier can't be trusted: a file is missing, isn't the file that was hashed, or can't be
    loaded by the installed libraries."""


@dataclass(frozen=True)
class BlocklistRule:
    index: int
    pattern: re.Pattern[str]
    category: str


def _read(package: str, name: str) -> bytes:
    return resources.files(package).joinpath(name).read_bytes()


def blocklist() -> tuple[BlocklistRule, ...]:
    """The blocklist's rules, read once. A tuple, so a caller can't change what every later check uses."""
    with _lock:
        if "blocklist" not in _cache:
            data = json.loads(_read("ravel.data", "keyword_blocklist.json"))
            category_of = {i: category for category, indexes in data["categories"].items() for i in indexes}
            _cache["blocklist"] = tuple(
                BlocklistRule(i, re.compile(pattern, re.IGNORECASE), category_of[i])
                for i, pattern in enumerate(data["patterns"])
            )
        return _cache["blocklist"]  # type: ignore[return-value]


def match_blocklist(text: str) -> list[tuple[BlocklistRule, int, int, str]]:
    """The first match of each rule, as (rule, start, end, matched text)."""
    out = []
    for rule in blocklist():
        m = rule.pattern.search(text)
        if m:
            out.append((rule, m.start(), m.end(), m.group()))
    return out


def _verified(name: str) -> bytes:
    """A model file's bytes, read once, and only if their sha256 is the recorded one."""
    if type(SHA256) is not dict:  # exactly a dict: a subclass could answer anything
        raise ModelIntegrityError("ravel/models/__init__.py, which records the model files' hashes, is missing or "
                                  "damaged; refusing to load a model that can't be checked")
    if name in SHA256 and not (type(SHA256[name]) is str and _SHA256_HEX.fullmatch(SHA256[name])):
        raise ModelIntegrityError(f"{name}: the recorded hash isn't a sha256 hex digest; refusing to load a model that "
                                  "can't be checked")
    try:
        raw = _read("ravel.models", name)
    except Exception as e:  # missing, unreadable, a directory, or a package that isn't one
        raise ModelIntegrityError(f"{name}: the packaged model file can't be read ({e}); refusing to check without it") from e
    want = SHA256.get(name)
    got = hashlib.sha256(raw).hexdigest()
    if want != got:
        raise ModelIntegrityError(f"{name}: sha256 {got} isn't the recorded one ({want}); refusing to load it")
    return raw


def _unpickle(name: str, raw: bytes):
    """Load verified bytes. scikit-learn only warns when a pickle comes from another version, and such a model can
    score differently without any error, so that warning is an error here."""
    import joblib
    from sklearn.exceptions import InconsistentVersionWarning

    with warnings.catch_warnings():
        warnings.simplefilter("error", InconsistentVersionWarning)
        try:
            return joblib.load(io.BytesIO(raw))
        except Exception as e:
            hint = "install the scikit-learn and numpy versions ravel-security requires"
            if isinstance(e, InconsistentVersionWarning):
                hint = (f"this model needs scikit-learn {e.original_sklearn_version}, and "
                        f"{e.current_sklearn_version} is installed")
            raise ModelIntegrityError(f"{name}: can't be loaded by the installed libraries ({type(e).__name__}: {e}); {hint}") from e


def _check_scores(svm, vectorizer) -> None:
    """Score one text with the loaded objects, so that files of the wrong kind (each other's, or another object whose
    hash was recorded) are refused here and not met as an AttributeError in the middle of a check."""
    try:
        (proba,) = svm.predict_proba(vectorizer.transform([""]))
        if list(svm.classes_) != [0, 1] or len(proba) != 2:
            raise TypeError(f"the classes are {list(svm.classes_)!r}, not [0, 1]")
    except Exception as e:
        raise ModelIntegrityError(f"the model files load but don't score text ({type(e).__name__}: {e}); "
                                  "refusing to check with them") from e


def model() -> tuple[object, object, str]:
    """(svm, vectorizer, model_sha), loaded once. Both files are verified before either is loaded, and model_sha is
    made from the hashes of the bytes that were loaded."""
    with _lock:
        if "model" not in _cache:
            raws = {name: _verified(name) for name in MODEL_FILES}
            hashes = "".join(hashlib.sha256(raw).hexdigest() for raw in raws.values())
            sha = hashlib.sha256(hashes.encode()).hexdigest()[:16]
            svm, vectorizer = (_unpickle(name, raw) for name, raw in raws.items())
            _check_scores(svm, vectorizer)
            _cache["model"] = (svm, vectorizer, sha)
        return _cache["model"]  # type: ignore[return-value]


def classify(text: str) -> tuple[float, str]:
    """The classifier's probability that the text is safe (class 0), and the model_sha of the model that said so."""
    svm, vectorizer, sha = model()
    (proba,) = svm.predict_proba(vectorizer.transform([text]))  # type: ignore[attr-defined]  # one text, one row
    return float(proba[list(svm.classes_).index(0)]), sha  # type: ignore[attr-defined]
