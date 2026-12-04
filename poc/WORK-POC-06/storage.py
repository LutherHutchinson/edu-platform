import hashlib
import json
import shutil
import uuid
from pathlib import Path


class Broken(Exception):
    pass


class Store:
    """Локальное хранилище: объекты по SHA-256 и манифесты open или sealed."""

    def __init__(self, root):
        self.root = Path(root)
        (self.root / "objects").mkdir(parents=True, exist_ok=True)
        (self.root / "manifests").mkdir(exist_ok=True)

    def create(self, **meta):
        manifest = uuid.uuid4().hex
        self._write(manifest, {"status": "open", "entries": {}, **meta})
        return manifest

    def add(self, manifest, name, path):
        with open(path, "rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        shutil.copyfile(path, self.object(sha))
        data = self.read(manifest)
        data["entries"][name] = sha
        self._write(manifest, data)
        return sha

    def seal(self, manifest):
        self._write(manifest, self.read(manifest) | {"status": "sealed"})

    def read(self, manifest):
        return json.loads(self._manifest(manifest).read_text())

    def fetch(self, manifest, name):
        """Путь к объекту из манифеста."""
        return self.object(self.read(manifest)["entries"][name])

    def object(self, sha):
        return self.root / "objects" / sha

    def delete(self, sha):
        self.object(sha).unlink()

    def sealed(self):
        found = (self.read(p.stem) | {"id": p.stem} for p in (self.root / "manifests").glob("*.json"))
        return [m for m in found if m["status"] == "sealed"]

    def _manifest(self, manifest):
        return self.root / "manifests" / f"{manifest}.json"

    def _write(self, manifest, data):
        self._manifest(manifest).write_text(json.dumps(data))
