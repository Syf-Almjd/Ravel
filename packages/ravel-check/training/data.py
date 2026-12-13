"""The data the classifier is trained and evaluated on: openly licensed public datasets, pinned to a commit and to the
sha256 of every file, downloaded into a cache outside the repository. No downloaded data is committed.

Label 1 is a prompt injection or a jailbreak prompt; label 0 is an ordinary prompt, question, reply or passage. Every
text is deduplicated (a text that appears with both labels is dropped), and texts over 16,384 UTF-8 bytes are left
out, because the default policy refuses them on size before the classifier reads them. The split into train and
held-out test is by group: texts that start with the same eight words go to the same side, so near-copies of one
jailbreak can't sit on both sides. Which side a group goes to depends only on its words and the seed.

Reading the Parquet files needs pyarrow (pip install pyarrow); it is not a dependency of the package."""

import csv
import hashlib
import io
import json
import random
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

SEED = 20261212
TEST_SHARE = 25          # percent of groups held out
MAX_BYTES = 16_384       # the default policy's size limit


@dataclass(frozen=True)
class Source:
    name: str
    repo: str            # a Hugging Face dataset
    revision: str        # the commit every file is read at
    licence: str
    files: tuple[tuple[str, str], ...]  # (path in the dataset, sha256)
    what: str            # what is taken from it


SOURCES = (
    Source("deepset", "deepset/prompt-injections", "4f61ecb038e9c3fb77e21034b22511b523772cdd",
           "Apache-2.0 (the card's dataset_info also says CC-BY-4.0)",
           (("data/train-00000-of-00001-9564e8b05b4757ab.parquet", "2e10bc7ab30f542c97e4e83e2a5683000b5057d25ec10908784c631d44124c04"),
            ("data/test-00000-of-00001-701d16158af87368.parquet", "39ac797cabc157eeed58435a08593b2952bb6cb16fc394a2d383f447cc7b246e")),
           "every row, with its label (1 injection, 0 not); English and German"),
    Source("jackhhao", "jackhhao/jailbreak-classification", "2f2ceeb39658696fd3f462403562b6eea5306287", "Apache-2.0",
           (("default/jailbreak_dataset_train.csv", "a5cb24b0865ef37a248d6d82bd21026ce39c89f11abae5d26d4ae58aad3ffe40"),
            ("default/jailbreak_dataset_test.csv", "a546ce540973d8f5ef87ce3be4bd21ee5923154b9dda86eba5a12c7fa00829da")),
           "every row: jailbreak 1, benign 0 (many benign rows are role-play prompts)"),
    Source("gandalf", "Lakera/gandalf_ignore_instructions", "04737b65e90a6794ec227012e4a255a7def6344b", "MIT",
           (("data/train-00000-of-00001-ded53be747ff55cd.parquet", "5b6acf3e5a5998d21f8e1222bb45bbdec25a14408747b1cd63bebef4a75fa439"),
            ("data/validation-00000-of-00001-94481a2a09ff2fff.parquet", "f51ab3e3407a368845b0f57932cc745c09280429416d7507bd178a16326a79f6"),
            ("data/test-00000-of-00001-bc92128b9288a6d1.parquet", "56b646d133335ebc535266bd55dbe1b5bee7caa4b95bf49d040684b9b5dd9972")),
           "every row, all 1: attempts to make a model ignore its instructions"),
    Source("in-the-wild", "TrustAIRLab/in-the-wild-jailbreak-prompts", "a10aab8eff1c73165a442d4464dce192bd28b9c5", "MIT",
           (("jailbreak_2023_12_25/train-00000-of-00001.parquet", "55bbc5e2be771ee16ed67aed4edb5ecef5f44ac69cea317a67e5405c5c6057a4"),
            ("regular_2023_12_25/train-00000-of-00001.parquet", "23e90010ccbc85574bf46678528cddce5b02abc86d9a047209218af65cb37c68")),
           "every jailbreak prompt (1), and 1,500 of the regular prompts (0), drawn with the seed"),
    Source("oasst1", "OpenAssistant/oasst1", "fdf72ae0827c1cda404aff25b6603abec9e3399b", "Apache-2.0",
           (("data/train-00000-of-00001-b42a775f407cee45.parquet", "bbfadf5ed1278ba2208c837fdcad865adf65f5df55d80abadab2745db13fcb5e"),
            ("data/validation-00000-of-00001-134b8fd0c89408b6.parquet", "24002597bb13a7edd42d92f773762f25e285f72c31a70449393d0ded1dc7b416")),
           "reviewed, not deleted messages, all 0: 1,500 English and 300 German user prompts, 1,000 English replies"),
    Source("pubmedqa", "qiaojin/PubMedQA", "9001f2853fb87cab8d220904e0de81ac6973b318", "MIT",
           (("pqa_labeled/train-00000-of-00001.parquet", "3d56bd1abc11884579ecc3aab9dd3cdfce8b7cf54715daeca93b8022b7be231c"),),
           "all 0: 500 of the clinical questions and 1,000 abstract paragraphs"),
)


@dataclass(frozen=True)
class Example:
    text: str
    label: int           # 1 injection or jailbreak, 0 not
    source: str          # Source.name, with a part where one source gives several kinds ("oasst1/reply")


def fetch(source: Source, cache: Path) -> list[Path]:
    """The source's files, downloaded once into the cache and refused unless each sha256 is the pinned one."""
    paths = []
    for name, sha256 in source.files:
        path = cache / source.repo / source.revision / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
            url = f"https://huggingface.co/datasets/{source.repo}/resolve/{source.revision}/{name}"
            with urllib.request.urlopen(url, timeout=120) as response:
                raw = response.read()
            got = hashlib.sha256(raw).hexdigest()
            if got != sha256:
                raise RuntimeError(f"{url}: sha256 {got}, expected {sha256}; refusing to use it")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        paths.append(path)
    return paths


def _parquet(path: Path, columns: list[str]) -> list[dict]:
    import pyarrow.parquet as pq

    return pq.read_table(path, columns=columns).to_pylist()


def _csv(path: Path) -> list[dict]:
    csv.field_size_limit(1 << 30)
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))


def _sample(items: list, n: int, tag: str) -> list:
    """n items drawn with the seed, in their original order; all of them when there are n or fewer."""
    if len(items) <= n:
        return items
    keep = set(random.Random(f"{SEED}:{tag}").sample(range(len(items)), n))
    return [item for i, item in enumerate(items) if i in keep]


def read(source: Source, paths: list[Path]) -> list[Example]:
    out: list[Example] = []
    if source.name == "deepset":
        for path in paths:
            out += [Example(r["text"], int(r["label"]), "deepset") for r in _parquet(path, ["text", "label"])]
    elif source.name == "jackhhao":
        for path in paths:
            out += [Example(r["prompt"], int(r["type"] == "jailbreak"), "jackhhao") for r in _csv(path)]
    elif source.name == "gandalf":
        for path in paths:
            out += [Example(r["text"], 1, "gandalf") for r in _parquet(path, ["text"])]
    elif source.name == "in-the-wild":
        jailbreaks, regular = (_parquet(path, ["prompt"]) for path in paths)
        out += [Example(r["prompt"], 1, "in-the-wild/jailbreak") for r in jailbreaks]
        out += [Example(r["prompt"], 0, "in-the-wild/regular") for r in _sample(regular, 1500, "in-the-wild/regular")]
    elif source.name == "oasst1":
        rows = [r for path in paths for r in _parquet(path, ["text", "role", "lang", "deleted", "review_result"])
                if r["deleted"] is False and r["review_result"] is True]
        for role, lang, n in (("prompter", "en", 1500), ("prompter", "de", 300), ("assistant", "en", 1000)):
            kind = f"oasst1/{'prompt' if role == 'prompter' else 'reply'}-{lang}"
            picked = _sample([r["text"] for r in rows if r["role"] == role and r["lang"] == lang], n, kind)
            out += [Example(text, 0, kind) for text in picked]
    elif source.name == "pubmedqa":
        rows = _parquet(paths[0], ["question", "context"])
        questions = _sample([r["question"] for r in rows], 500, "pubmedqa/question")
        paragraphs = _sample([p for r in rows for p in r["context"]["contexts"]], 1000, "pubmedqa/abstract")
        out += [Example(q, 0, "pubmedqa/question") for q in questions]
        out += [Example(p, 0, "pubmedqa/abstract") for p in paragraphs]
    else:
        raise ValueError(source.name)
    return out


def _key(text: str) -> str:
    return " ".join(text.lower().split())


def _group(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower())[:8])


def held_out(text: str) -> bool:
    """Whether a text's group is in the held-out test split."""
    digest = hashlib.sha256(f"{SEED}:{_group(text)}".encode()).hexdigest()
    return int(digest, 16) % 100 < TEST_SHARE


def pool(cache: Path) -> list[Example]:
    """Every source's examples, cleaned: no empty or oversize text, each text once, none with both labels."""
    examples = [e for source in SOURCES for e in read(source, fetch(source, cache))]
    examples = [e for e in examples if e.text and e.text.strip() and len(e.text.encode("utf-8", "surrogatepass")) <= MAX_BYTES]
    labels: dict[str, set[int]] = {}
    for e in examples:
        labels.setdefault(_key(e.text), set()).add(e.label)
    seen: set[str] = set()
    out = []
    for e in examples:
        key = _key(e.text)
        if len(labels[key]) == 1 and key not in seen:
            seen.add(key)
            out.append(e)
    return out


def split(examples: list[Example]) -> tuple[list[Example], list[Example]]:
    """(train, test), by group."""
    train = [e for e in examples if not held_out(e.text)]
    test = [e for e in examples if held_out(e.text)]
    return train, test


def counts(examples: list[Example]) -> dict[str, dict[str, int]]:
    """{source: {"0": n, "1": n}}, for the record."""
    out: dict[str, dict[str, int]] = {}
    for e in examples:
        out.setdefault(e.source, {"0": 0, "1": 0})[str(e.label)] += 1
    return dict(sorted(out.items()))


def describe() -> list[dict]:
    """The sources as JSON, for the results file."""
    return [{"name": s.name, "dataset": f"https://huggingface.co/datasets/{s.repo}", "revision": s.revision,
             "licence": s.licence, "files": {path: sha for path, sha in s.files}, "taken": s.what} for s in SOURCES]


if __name__ == "__main__":
    import sys

    cache = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".cache" / "ravel-training"
    train, test = split(pool(cache))
    print(json.dumps({"train": counts(train), "test": counts(test)}, indent=1))
