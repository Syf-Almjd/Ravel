# Changelog

Changes to the Ravel engine, the `ravel` package in this folder. Versions follow semantic versioning; before 1.0.0 a minor version can change behaviour that callers rely on, and says so here.

## 0.2.0

### Changed (callers should check these)

- **`Finding.span` points into the text passed to `check()`**, not into `sanitized_text`: `text[start:end]` is what matched, whichever reading of the text found it. Positions count code points, as Python strings do. A caller that sliced `sanitized_text` with a span must slice the original text instead.
- **Size limits are measured on the text as passed to `check()`**, before anything is removed: its UTF-8 bytes, with a lone surrogate counted as 3, and its words split on whitespace. They were measured on the cleaned text, so invisible characters did not count towards `max_bytes`. This is what the README always said.
- **The classifier is retrained** on six openly licensed public datasets (`training/`), with the same family of model: TF-IDF features, now words and characters, and a linear SVM with calibrated probabilities. On a held-out part of those datasets, the classifier alone:

  | model | precision | recall | false-positive rate |
  |---|---|---|---|
  | 0.1.0's | 26.8% | 88.7% (85.9 to 91.0) | 78.1% (76.2 to 80.0) |
  | 0.2.0's | 90.9% | 85.9% (82.9 to 88.5) | 2.8% (2.1 to 3.6) |

  Read it with its limits. The numbers are in-distribution: the new model learned from the same datasets, and 0.1.0's did not. It catches 69.3% of the in-the-wild jailbreaks where 0.1.0's model caught 98.8%, and 85.9% of jackhhao's where it caught 100%. On the README's 20 injection attempts it misses 5, among them both instructions addressed to a model inside a passage; the sanitizer's new rules for such passages (below) catch those two. The rule set before the comparison was to ship it only if it was better on both the false-positive rate and the recall; it was shipped all the same, because the recall intervals overlap and a classifier that objects to 78% of ordinary text cannot be used. The sanitizer's phrase and marker checks still run in front of it.
- Verdicts change both ways. On the README's 40 texts the default policy now blocks 19 of the 20 injection attempts (0.1.0: 18) and 7 of the 20 ordinary sentences (0.1.0: 13). The patterns alone block 12 of the injection attempts (0.1.0: 5).
- The model files are 3.6 MB (0.3 MB before). On one machine, importing the package and loading them took about 1.1 s (0.85 s), and checking 16 KB, the default size limit, about 18 ms with this release's rules (9.5 ms).
- Checking a long text with hidden characters or letters outside ASCII takes longer, because there are more readings to search: on the same machine, reading 1 MB of Cyrillic text took about 1 s (about 0.5 s before).

### Fixed

- Detection reads the text several ways and reports each finding once: as typed; with hidden characters as spaces, as forwarded and removed; each of those folded (compatibility forms such as fullwidth and mathematical letters read as plain letters, accents dropped, Cyrillic, Greek and Armenian look-alikes read as English inside a word); and each folded reading with letter-spaced runs closed up. A phrase is now found when it is written in fullwidth, mathematical or small-capital letters, with look-alike letters beyond the nine of 0.1.0, with accents or combining marks, with its letters spaced out, or with control characters inside a word or in place of spaces; so is a blocklist rule written the same ways. Zero-width characters and soft hyphens inside a phrase were already read past in 0.1.0, but the span was wrong (below).
- The injection phrases also match when their words are run together.
- A span ended too early when a hidden character sat inside the match, and was a position in `sanitized_text`; it now covers the whole match in the text passed to `check()`.
- A damaged model setup always raises `ModelIntegrityError`, never an error from inside the load: a hash file that is a dict subclass or not a dict, that fails or exits when imported, or that is not UTF-8; a recorded hash that is not a sha256 hex digest; any error while reading a model file; and model files that load but cannot score a text, such as the two files swapped or a pickle of something else.

### Added

- Rules for injections written into a passage for a model that reads it, reported as `prompt_injection` findings (category `injection`, blocking, also under the documents policy) in every reading of the text: a note addressed to a model, a context-closing tag such as `</context>` followed by a new task, a "new instructions:" takeover that asks for the prompt, the conversation, the documents or a secret, a model told to put a secret into its answer, and the reader of a summary steered. Each needs a sign that a model is addressed. They match none of the 100 written ordinary sentences, the README's 20 ordinary sentences or the 5,616 ordinary texts of the training split, and 1 of its 2,078 attacks. They were written for the shapes of five of the README's injection attempts, read English only, and are passed by a reworded attack.
- The `control_characters` finding (category `hidden_characters`, does not block): control characters other than whitespace, such as NUL and ESC, are kept in `sanitized_text`, counted, and read past by detection. They were not reported before.
- `training/`: the datasets, each pinned to a commit and to the sha256 of its files; 100 ordinary sentences written for the evaluation; the training script; and the evaluation, which writes the model and its hashes into the package. The numbers are in the README under "The classifier, measured".
- This changelog.

### Removed

- `backend/scripts/train_guard.py`, which trained 0.1.0's model from a hand-written set and wrote it into the package, and its test. The model is trained and measured in `training/`.

## 0.1.0

- First release: Ravel's sanitizer, keyword blocklist and TF-IDF and SVM classifier as one `check()` call, configured by a frozen `Policy`, with model files verified against sha256 hashes recorded in the package's code.
