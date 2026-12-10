"""Search by meaning: a small open text model turns passages and questions into vectors.

Nothing leaves the machine. The model (Snowflake's arctic-embed-m v1.5, Apache 2.0) is fetched
once from Hugging Face and run with ONNX Runtime. It needs the optional packages (the
`semantic` extra, see the README); without them Rewind searches by words alone.
"""
from __future__ import annotations

import base64
import hashlib
import os
import urllib.request
from pathlib import Path

from . import paths

MODEL = {
    "name": "snowflake-arctic-embed-m-v1.5",
    "url": "https://huggingface.co/Snowflake/snowflake-arctic-embed-m-v1.5/resolve/e58a8f756156a1293d763f17e3aae643474e9b8a/",
    "files": {
        # local name: (path in the repository, bytes, SHA-256 or None for small text files)
        "model.onnx": ("onnx/model.onnx", 435939137, "bc6f7662487a0796e6f86229c8e5c3ab2f7059e08e0bb2f524125273f72171c4"),
        "tokenizer.json": ("tokenizer.json", 711649, None),
    },
    "query_prefix": "Represent this sentence for searching relevant passages: ",
    "max_tokens": 512,
    # The model is trained so that the first 256 numbers of a vector work by themselves.
    "dim": 256,
}

# Passages: what is said, cut into pieces of this many words, with this many repeated.
PASSAGE_WORDS = 120
PASSAGE_OVERLAP = 30

# Vectors made with another model, size or cut of passages can't be compared: this names the lot.
KEY = f"{MODEL['name']}/{MODEL['dim']}/w{PASSAGE_WORDS}o{PASSAGE_OVERLAP}/1"
SUMMARY_KEY = f"{MODEL['name']}/{MODEL['dim']}/summary/1"


def wanted(cfg: dict) -> bool:
    return str(cfg.get("semantic", "auto")).lower() not in ("off", "false", "0", "no")


def available() -> bool:
    """Whether the optional packages are installed."""
    # Looked for, not imported: a session that asks the shared holder never needs the runtime.
    from importlib.util import find_spec

    try:
        return all(find_spec(name) is not None for name in ("numpy", "onnxruntime", "tokenizers"))
    except (ImportError, ValueError):
        return False


def model_dir() -> Path:
    return paths.home() / "models" / MODEL["name"]


def model_ready() -> bool:
    return all((model_dir() / name).is_file() for name in MODEL["files"])


def download(progress=None) -> Path:
    """Fetch the model's files once, checked against the sizes and hash written above."""
    folder = model_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for name, (remote, size, sha) in MODEL["files"].items():
        target = folder / name
        if target.is_file():
            continue
        part = folder / (name + ".part")
        if progress:
            progress(f"fetching {MODEL['name']} {name} ({size / 1e6:.0f} MB)")
        digest = hashlib.sha256()
        request = urllib.request.Request(MODEL["url"] + remote, headers={"User-Agent": "rewind-context"})
        with urllib.request.urlopen(request, timeout=60) as response, open(part, "wb") as out:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                digest.update(block)
                out.write(block)
        got = part.stat().st_size
        if got != size or (sha and digest.hexdigest() != sha):
            part.unlink(missing_ok=True)
            raise RuntimeError(f"{name} of {MODEL['name']} did not arrive whole ({got} of {size} bytes)")
        os.replace(part, target)
    return folder


class Embedder:
    """The loaded model. Loading takes about a second and 600 MB; `close` gives both back."""

    def __init__(self, threads=None):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if not model_ready():
            download()
        folder = model_dir()
        self.np = np
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MODEL["max_tokens"])
        self.tokenizer.no_padding()
        options = ort.SessionOptions()
        options.log_severity_level = 3
        if threads:
            options.intra_op_num_threads = int(threads)
        self.session = ort.InferenceSession(str(folder / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"])
        self.inputs = [item.name for item in self.session.get_inputs()]
        names = [item.name for item in self.session.get_outputs()]
        self.output = "last_hidden_state" if "last_hidden_state" in names else names[0]

    def close(self) -> None:
        self.session = None
        self.tokenizer = None

    def _run(self, encodings):
        np = self.np
        longest = max(len(enc.ids) for enc in encodings)
        ids = np.zeros((len(encodings), longest), dtype=np.int64)
        mask = np.zeros((len(encodings), longest), dtype=np.int64)
        for row, enc in enumerate(encodings):
            ids[row, : len(enc.ids)] = enc.ids
            mask[row, : len(enc.ids)] = 1
        feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        out = self.session.run([self.output], {name: feed[name] for name in self.inputs})[0]
        # The vector of the first piece stands for the whole text; its first `dim` numbers are kept.
        vectors = (out[:, 0] if out.ndim == 3 else out)[:, : MODEL["dim"]].astype(np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors / np.maximum(norms, 1e-12)

    def passages(self, texts, batch: int = 16):
        """Vectors for passages, one row each, of length 1."""
        np = self.np
        if not texts:
            return np.zeros((0, MODEL["dim"]), dtype=np.float32)
        encodings = self.tokenizer.encode_batch(list(texts))
        # Texts of a similar length go through together, so little is spent on padding.
        order = sorted(range(len(encodings)), key=lambda i: len(encodings[i].ids))
        out = np.zeros((len(encodings), MODEL["dim"]), dtype=np.float32)
        for at in range(0, len(order), batch):
            rows = order[at : at + batch]
            out[rows] = self._run([encodings[i] for i in rows])
        return out

    def query(self, text: str):
        return self._run([self.tokenizer.encode(MODEL["query_prefix"] + " ".join(str(text).split()))])[0]


def query_vector(text: str, cfg=None):
    """The vector of a question, or None when searching by meaning is off or can't be done here.

    An agent's session keeps its Rewind server running for hours, and many sessions run at once,
    so no session keeps the model: the question goes to the one holder all of them share (see
    holder.py), which leaves a little after the last question. Where there can be no holder
    ("semantic_keep_seconds" is 0, or it can't be started), the model is loaded here for the one
    question and let go again."""
    cfg = paths.load_config() if cfg is None else cfg
    if not wanted(cfg) or not available() or not model_ready() or not str(text or "").strip():
        return None
    try:
        keep = float(cfg.get("semantic_keep_seconds") or 0)
    except (TypeError, ValueError):
        keep = 0.0
    if keep > 0:
        from . import holder

        vector = holder.ask(text, cfg)
        if vector is not None:
            return vector
    try:
        embedder = Embedder(threads=cfg.get("semantic_threads") or 4)
    except Exception:
        return None
    try:
        return embedder.query(text)
    finally:
        embedder.close()


# ---- what is embedded -------------------------------------------------------------------

def passage_text(title: str, channel: str, passage: str) -> str:
    """A passage as the model reads it: the video it is from goes in front of every one."""
    head = " | ".join(part for part in (title, channel) if part)
    return f"{head}\n{passage}" if head else passage


def summary_text(title: str, channel: str, summary: str, topics) -> str:
    """A video's summary as the model reads it: one more thing a question can be near, and the
    only one that is about the whole video."""
    return passage_text(title, channel, summary + (f"\nTopics: {topics}" if topics else ""))


# ---- vectors as they are stored and sent --------------------------------------------------

def pack(vectors) -> bytes:
    import numpy as np

    return np.asarray(vectors, dtype="<f2").tobytes()


def unpack(blob: bytes, dim: int):
    import numpy as np

    return np.frombuffer(blob, dtype="<f2").reshape(-1, dim)


def to_text(blob: bytes) -> str:
    return base64.b64encode(blob).decode("ascii")


def from_text(value: str) -> bytes:
    return base64.b64decode(value.encode("ascii"), validate=True)
