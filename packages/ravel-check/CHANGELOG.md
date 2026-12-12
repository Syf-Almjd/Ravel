# Changelog

Changes to the Ravel engine, the `ravel` package in this folder. Versions follow semantic versioning; before 1.0.0 a minor version can change behaviour that callers rely on, and says so here.

## 0.2.0

### Changed (callers should check these)

- **`Finding.span` points into the text passed to `check()`**, not into `sanitized_text`: `text[start:end]` is what matched, whichever reading of the text found it. Positions count code points, as Python strings do. A caller that sliced `sanitized_text` with a span must slice the original text instead.
- **Size limits are measured on the text as passed to `check()`**, before anything is removed: its UTF-8 bytes, with a lone surrogate counted as 3, and its words split on whitespace. They were measured on the cleaned text, so invisible characters did not count towards `max_bytes`. This is what the README always said.
- Detection now finds more, so a text that passed before can be blocked: on the README's 20 injection attempts the default policy blocks 20 (was 18) and the patterns alone block 7 (was 5). The README's 20 ordinary sentences get the same verdicts as before.
- Checking a long text with hidden characters or letters outside ASCII takes longer, because there are more readings to search. On one machine, 1 MB of Cyrillic text took about 1 s (about 0.5 s before), and 16 KB, the default size limit, about 10 ms, as before.

### Fixed

- Detection reads the text several ways and reports each finding once: as typed; with hidden characters as spaces, as forwarded and removed; each of those folded (compatibility forms such as fullwidth and mathematical letters read as plain letters, accents dropped, Cyrillic, Greek and Armenian look-alikes read as English inside a word); and each folded reading with letter-spaced runs closed up. A phrase is now found when it is written in fullwidth, mathematical or small-capital letters, with look-alike letters beyond the nine of 0.1.0, with accents or combining marks, with its letters spaced out, or with control characters inside a word or in place of spaces; so is a blocklist rule written the same ways. Zero-width characters and soft hyphens inside a phrase were already read past in 0.1.0, but the span was wrong (below).
- The injection phrases also match when their words are run together.
- A span ended too early when a hidden character sat inside the match, and was a position in `sanitized_text`; it now covers the whole match in the text passed to `check()`.
- A damaged model setup always raises `ModelIntegrityError`, never an error from inside the load: a hash file that is a dict subclass or not a dict, that fails or exits when imported, or that is not UTF-8; a recorded hash that is not a sha256 hex digest; any error while reading a model file; and model files that load but cannot score a text, such as the two files swapped or a pickle of something else.

### Added

- The `control_characters` finding (category `hidden_characters`, does not block): control characters other than whitespace, such as NUL and ESC, are kept in `sanitized_text`, counted, and read past by detection. They were not reported before.
- `training/`: an evaluation of the classifier on six openly licensed public datasets, each pinned to a commit and to the sha256 of its files, and on 100 ordinary sentences written for it; and a script that retrains the same family of model. The numbers are in the README under "The classifier, measured". The retrained model was not shipped: on the held-out split its false-positive rate was 2.8% against 78.1%, but its recall was 85.9% against 88.7%, and the rule was to ship only a model better on both. The package keeps 0.1.0's model.
- This changelog.

## 0.1.0

- First release: Ravel's sanitizer, keyword blocklist and TF-IDF and SVM classifier as one `check()` call, configured by a frozen `Policy`, with model files verified against sha256 hashes recorded in the package's code.
