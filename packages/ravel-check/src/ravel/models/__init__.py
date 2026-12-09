"""The packaged classifier. backend/scripts/train_guard.py writes the two model files and this file; don't edit it.

A pickle can run code when it is loaded, so guard.py loads a model file only when its sha256 is the one written here.
The hashes are in code, not in a data file beside the models, so swapping a model means changing the package's code."""

SHA256 = {
    "guard_svm.pkl": "7297879a05b8dff08ce303e65dbd7e906aa23c3c7413e99ce2e14825fbb68fe2",
    "tfidf_vectorizer.pkl": "102d83a0ac14636df01f1745572ac41af713c4346434f9f7d154b6891d06fb7d",
}
