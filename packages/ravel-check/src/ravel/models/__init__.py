"""The packaged classifier. packages/ravel-check/training/train.py trains the two model files, and
training/evaluate.py copies them here and writes this file; don't edit it.

A pickle can run code when it is loaded, so guard.py loads a model file only when its sha256 is the one written here.
The hashes are in code, not in a data file beside the models, so swapping a model means changing the package's code."""

SHA256 = {
    "guard_svm.pkl": "e5b360c43a56c1c60239d597a30b0febac5b65a6a4f89fb152906aec6210ca3c",
    "tfidf_vectorizer.pkl": "9ceddc2b939e1fe21a1f8850dc63ea24f91692184ef14311c949af617901dd49",
}
