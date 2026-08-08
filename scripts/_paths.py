import os

CACHE = os.environ.get("BSLKB_BUILD_HOME",
                       os.path.join(os.path.expanduser("~"), ".cache", "1c-bsl-knowledge"))
DATA_DIR = os.path.join(CACHE, "data")
KNOWLEDGE_DB = os.path.join(DATA_DIR, "knowledge.db")


def ensure_dirs():
    os.makedirs(os.path.join(DATA_DIR, "code"), exist_ok=True)
    os.makedirs(os.path.join(DATA_DIR, "sources"), exist_ok=True)
