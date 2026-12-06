"""Line-based handoff files. Lines end only at a real "\\n" (never \\r, \\u2028 ...)."""
import json
import os
import time


def append_jsonl(path, obj):
    line = json.dumps(obj, ensure_ascii=True, sort_keys=True) + "\n"
    with open(path, "ab") as f:
        f.write(line.encode("ascii"))
        f.flush()
        os.fsync(f.fileno())


def read_lines(path):
    """Split on b"\\n" only. A trailing partial line is not returned."""
    if not os.path.exists(path):
        return []
    with open(path, "rb") as f:
        data = f.read()
    parts = data.split(b"\n")
    return [p.decode("utf-8") for p in parts[:-1]]


def read_jsonl(path):
    return [json.loads(l) for l in read_lines(path) if l]


class Tail:
    """Yields each complete line the moment it is written. No batching."""

    def __init__(self, path):
        self.path = path
        self.pos = 0
        self.buf = b""

    def poll(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            chunk = f.read()
            self.pos = f.tell()
        self.buf += chunk
        *done, self.buf = self.buf.split(b"\n")
        return [json.loads(d.decode("utf-8")) for d in done if d]


def tail_forever(path, stop, interval=0.01):
    t = Tail(path)
    while True:
        items = t.poll()
        for it in items:
            yield it
        if not items:
            if stop():
                for it in t.poll():
                    yield it
                return
            time.sleep(interval)
