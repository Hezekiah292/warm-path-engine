"""Rule 16: raw replies saved verbatim, append-only, sealed (size + sha256).
Rule 5: the exact same call is answered from the saved reply, never charged twice."""
import hashlib
import json
import os
import threading

from .io import append_jsonl, read_jsonl


class SealError(Exception):
    pass


def call_key(tool, inp):
    blob = json.dumps({"tool": tool, "input": inp}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


class RawStore:
    def __init__(self, root):
        self.root = root
        self.dir = os.path.join(root, "raw")
        os.makedirs(self.dir, exist_ok=True)
        self.manifest = os.path.join(root, "raw_manifest.jsonl")
        self._lock = threading.Lock()

    def _path(self, key):
        return os.path.join(self.dir, key + ".json")

    def put(self, key, raw_bytes, meta=None):
        p = self._path(key)
        if os.path.exists(p):
            raise SealError(f"append-only: {key} already sealed")
        # written privately, sealed, and only then made visible under its name, so a
        # reader never sees a reply without its seal (parallel steps read while others write)
        tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            f.flush()
            os.fsync(f.fileno())
        with self._lock:
            if os.path.exists(p):
                os.remove(tmp)
                raise SealError(f"append-only: {key} already sealed")
            append_jsonl(self.manifest, {"key": key, "size": len(raw_bytes),
                                         "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                         "meta": meta or {}})
            os.link(tmp, p)  # fails if the name exists: never overwrites
            os.remove(tmp)

    def seal_of(self, key):
        for e in read_jsonl(self.manifest):
            if e["key"] == key:
                return e
        return None

    def get(self, key):
        p = self._path(key)
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            data = f.read()
        seal = self.seal_of(key)
        if seal is None or seal["size"] != len(data) or seal["sha256"] != hashlib.sha256(data).hexdigest():
            raise SealError(f"seal broken: {key}")
        return data

    def verify_all(self):
        bad = []
        for e in read_jsonl(self.manifest):
            try:
                self.get(e["key"])
            except SealError:
                bad.append(e["key"])
        return bad
