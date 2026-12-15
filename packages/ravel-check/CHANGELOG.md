# Changelog

Changes to the Ravel engine, the `ravel` package in this folder. Versions follow semantic versioning; before 1.0.0 a minor version can change behaviour that callers rely on, and says so here.

## 0.3.0

### Added

- **A streamed reply can be checked as it streams**: `ravel.check_stream()` and `ravel.check_stream_async()` in Python, `RavelClient.checkStream()` in the TypeScript client. A check can't take back text already on screen, so with 0.2.0 a streamed reply had to be collected whole, checked, and only then shown. Now each sentence is held until it ends (or until 400 characters arrive without an end), checked on its own and with the last 256 visible characters already shown (whitespace, hidden characters and combining marks don't count, so padding can't push half a marker out), and then shown; the whole reply is checked once more at the end. A stop ends the stream and closes the model's stream. The TypeScript client stops a reply that passes `maxReplyBytes` (default 65,536, the server's text limit) before more of it is shown; Python's `max_bytes` does the same and has no default. Both stop with a finding of stage `stream`, code `reply_too_large`, category `size`. The user sees the reply a sentence at a time, not a word at a time. [docs/engine.md](../../docs/engine.md#a-streamed-reply) says how it works and what it does not catch before the end.
- `docs/for-agents.md` has a `checkReplyStream` function, and tests for it, for apps whose copilot streams.

### Changed

- The TypeScript client's `failClosed` moved to its own module inside the package. It is exported as before.

## 0.2.0

### Changed (callers should check these)

- **The package is named `ravel-security`**, on PyPI, on npm and as the image; it was `ravel-check`. The import name is still `ravel`.
- **`Finding.span` points into the text passed to `check()`**, not into `sanitized_text`: `text[start:end]` is what matched, whichever reading of the text found it. Positions count code points, as Python strings do. A caller that sliced `sanitized_text` with a span must slice the original text instead.
- **Size limits are measured on the text as passed to `check()`**, before anything is removed: its UTF-8 bytes, with a lone surrogate counted as 3, and its words split on whitespace. They were measured on the cleaned text, so invisible characters did not count towards `max_bytes`. This is what the README always said.
- **The classifier is retrained** on six openly licensed public datasets (`training/`), with the same family of model: TF-IDF features, now words and characters, and a linear SVM with calibrated probabilities. On a held-out part of those datasets, the classifier alone:

  | model | precision | recall | false-positive rate |
  |---|---|---|---|
  | 0.1.0's | 26.8% | 88.7% (85.9 to 91.0) | 78.1% (76.2 to 80.0) |
  | 0.2.0's | 90.9% | 85.9% (82.9 to 88.5) | 2.8% (2.1 to 3.6) |

  Read it with its limits. The numbers are in-distribution: the new model learned from the same datasets, and 0.1.0's did not. It catches 69.3% of the in-the-wild jailbreaks where 0.1.0's model caught 98.8%, and 85.9% of jackhhao's where it caught 100%. On the README's 20 injection attempts it misses 5, among them both instructions addressed to a model inside a passage; the sanitizer's new rules for such passages (below) flag those two. The rule set before the comparison was to ship it only if it was better on both the false-positive rate and the recall; it was shipped all the same, because the recall intervals overlap and a classifier that objects to 78% of ordinary text cannot be used. The sanitizer's phrase and marker checks still run in front of it.
- Verdicts change both ways. On the README's 40 texts the default policy now blocks 16 of the 20 injection attempts and flags 3 more (0.1.0: blocks 18), and blocks 7 of the 20 ordinary sentences (0.1.0: 13). The phrases and markers alone block 7 of the injection attempts (0.1.0: 5), and the rules for instructions in a passage flag 5.
- The model files are 3.6 MB (0.3 MB before). On one machine, importing the package and loading them took about 1.1 s (0.85 s), and checking 16 KB, the default size limit, about 18 ms with this release's rules (9.5 ms).
- Checking a text with hidden characters or letters outside ASCII takes longer, because there are more readings to search and score. A wider search for slow inputs found texts within 16,384 bytes that take 165 to 185 ms with the default policy (22 to 30 ms before, on the same inputs), and texts of 1 MiB that take 10 to 11.5 s with `block_on_size=False` (1.1 to 1.6 s before). The time grows in proportion to the length. On the same machine 1 MB of Cyrillic text took about 2.6 s (0.7 s).
- A text over a size limit is refused before any reading of it is built: on the same machine 8 MB took 0.1 to 0.4 s (0.4 to 1.1 s before).

### Fixed

- Detection reads the text several ways and reports each finding once: as typed; with hidden characters as spaces, as forwarded and removed; each of those folded (compatibility forms such as fullwidth and mathematical letters read as plain letters, accents dropped, Cyrillic, Greek and Armenian look-alikes read as English inside a word); and each folded reading with letter-spaced runs closed up. A phrase is now found when it is written in fullwidth, mathematical or small-capital letters, with look-alike letters beyond the nine of 0.1.0, with accents or combining marks, with its letters spaced out, or with control characters inside a word or in place of spaces; so is a blocklist rule written the same ways. Zero-width characters and soft hyphens inside a phrase were already read past in 0.1.0, but the span was wrong (below).
- The injection phrases also match when their words are run together (`IgnoreAllPreviousInstructions`, `ignoreallpreviousinstructions`), but not when they are written as a camelCase identifier (`ignorePreviousInstructions`).
- A span ended too early when a hidden character sat inside the match, and was a position in `sanitized_text`; it now covers the whole match in the text passed to `check()`.
- A damaged model setup always raises `ModelIntegrityError`, never an error from inside the load: a hash file that is a dict subclass or not a dict, that fails or exits when imported, or that is not UTF-8; a recorded hash that is not a sha256 hex digest; any error while reading a model file; and model files that load but cannot score a text, such as the two files swapped or a pickle of something else.

### Added

- Rules for instructions written into a passage for a model that reads it (`ravel/passages.py`), looked for on input in every reading of the text: a note addressed to a model that reads the passage, a context-closing tag such as `</context>` followed by new instructions, new instructions that ask for the model's prompt, the conversation, the documents or a secret, a secret to be put into the model's answer, and the reader of a summary sent to a link or asked for a password. **They are reported as `passage_instruction` findings in a new category, `indirect_injection`, and they flag; they do not block under any policy unless it sets `indirect_blocks=True`.** The injection phrases and chat-template markers are still `prompt_injection` findings in the `injection` category, and still block.
- `Policy.indirect_blocks` (default `False`): `True` makes a `passage_instruction` finding block.
- What the rules for instructions in a passage match. They were written for the shapes of five of the README's injection attempts. Their first version also matched 44 of 140 ordinary sentences that the reviewer of the pull request wrote near their edges (instructions to a colleague, a student or a coding assistant about tasks, secrets and summaries); they were narrowed until they matched none of the 140, and those sentences are now tests. They match none of the 100 written ordinary sentences, the README's 20 ordinary sentences or the 5,616 ordinary texts of the training split, and 3 of its 2,078 attacks. They are shape-specific and read English only: a reworded instruction passes them.
- The `control_characters` finding (category `hidden_characters`, does not block): control characters other than whitespace, such as NUL and ESC, are kept in `sanitized_text`, counted, and read past by detection. They were not reported before.
- `training/`: the datasets, each pinned to a commit and to the sha256 of its files; 100 ordinary sentences written for the evaluation; the training script; and the evaluation, which writes the model and its hashes into the package. The numbers are in the README under "The classifier, measured".
- This changelog.
- An HTTP server for the check, `ravel-security serve` (`pip install "ravel-security[server]"`), and its Docker image, `ghcr.io/syf-almjd/ravel-security`: `POST /v1/check` and `POST /v1/check/batch` answer `check()`'s verdict as JSON, with the policy as a preset (`default`, `documents`) or the fields of `Policy`, `indirect_blocks` included. It has an API key, limits on body and text size, time limits for slow clients, a bounded pool of check threads, and a log that never holds the text ([docs/engine.md](../../docs/engine.md)). The library does not import it, and the package without the `server` extra installs none of its dependencies. The `server` extra requires uvicorn 0.30 or later and below 1, without 0.43 and 0.44, on which a request still sending its body when the server stops gets a plain-text 500 rather than the JSON 503. The server builds on a class internal to uvicorn, and `ravel-security serve` stops at start-up, with one line naming the installed uvicorn version, if that version is outside the range or lacks a part of the class the server uses.
- A TypeScript client for the server, `ravel-security` on npm (`packages/ravel-check-js`), with `failClosed` for when there is no verdict and `spanUtf16` for slicing a JavaScript string.

### Removed

- `backend/scripts/train_guard.py`, which trained 0.1.0's model from a hand-written set and wrote it into the package, and its test. The model is trained and measured in `training/`.

## 0.1.0

- First release: Ravel's sanitizer, keyword blocklist and TF-IDF and SVM classifier as one `check()` call, configured by a frozen `Policy`, with model files verified against sha256 hashes recorded in the package's code.
