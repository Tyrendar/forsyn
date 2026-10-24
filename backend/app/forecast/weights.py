"""Minimal, dependency-free loader for Kronos weights from Hugging Face.

Why not `huggingface_hub`/`safetensors`: on this deployment PyPI's file host is often
unreachable (no VPN) while Hugging Face is, so Forsyn downloads the two files itself, verifies
them against the SHA-256 that Hugging Face publishes, and reads the simple safetensors format
(8-byte header length + JSON header + raw little-endian tensors) with torch directly.
Files are cached under backend/.cache/kronos and pinned to an exact revision.
"""

import hashlib
import json
import struct
from pathlib import Path

import requests

HF = "https://huggingface.co"
CACHE = Path(__file__).resolve().parents[2] / ".cache" / "kronos"
DTYPES = {"F32": "float32", "F16": "float16", "BF16": "bfloat16", "F64": "float64",
          "I64": "int64", "I32": "int32", "I16": "int16", "I8": "int8", "U8": "uint8",
          "BOOL": "bool"}  # fmt: skip


def _expected_sha256(repo: str, revision: str, filename: str, session) -> str | None:
    r = session.get(f"{HF}/api/models/{repo}/tree/{revision}", timeout=60)
    r.raise_for_status()
    for f in r.json():
        if f.get("path") == filename:
            return (f.get("lfs") or {}).get("oid")  # sha256 of the content for LFS files
    return None


def fetch(repo: str, revision: str, filename: str, session=None) -> Path:
    """Path to a verified local copy of `filename` at `revision` (downloaded once)."""
    session = session or requests.Session()
    dest = CACHE / repo.replace("/", "--") / revision / filename
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    want = _expected_sha256(repo, revision, filename, session)
    tmp = dest.with_suffix(dest.suffix + ".part")
    h = hashlib.sha256()
    with session.get(f"{HF}/{repo}/resolve/{revision}/{filename}", stream=True,
                     timeout=120) as r:  # fmt: skip
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                h.update(chunk)
    if want and h.hexdigest() != want:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"{repo}/{filename}@{revision}: SHA-256 mismatch, download rejected")
    tmp.replace(dest)
    return dest


def read_safetensors(path: Path) -> dict:
    """Tensors from a .safetensors file as a {name: torch.Tensor} state dict."""
    import torch

    data = path.read_bytes()
    (n,) = struct.unpack("<Q", data[:8])
    header = json.loads(data[8 : 8 + n])
    base = 8 + n
    out = {}
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        start, end = meta["data_offsets"]
        dtype = getattr(torch, DTYPES[meta["dtype"]])
        buf = bytearray(data[base + start : base + end])  # writable copy
        t = torch.frombuffer(buf, dtype=dtype) if buf else torch.empty(0, dtype=dtype)
        out[name] = t.reshape(meta["shape"]).clone()
    return out


def load_pretrained(cls, repo: str, revision: str, session=None):
    """Build `cls(**config.json)` and load its weights strictly (every tensor must match)."""
    cfg = json.loads(fetch(repo, revision, "config.json", session).read_text(encoding="utf-8"))
    model = cls(**cfg)
    model.load_state_dict(read_safetensors(fetch(repo, revision, "model.safetensors", session)))
    return model.eval()
