import hashlib
import json
import os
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

    def create(self, manifest=None, **meta):
        manifest = manifest or uuid.uuid4().hex
        if self._manifest(manifest).exists():
            raise Broken("manifest already exists")
        self._write(manifest, {"status": "open", "entries": {}, **meta})
        return manifest

    def is_sealed(self, manifest):
        return self._manifest(manifest).exists() and self.read(manifest)["status"] == "sealed"

    def add(self, manifest, name, path):
        data = self.read(manifest)
        if data["status"] == "sealed":
            raise Broken("manifest is sealed")
        sha = _digest(path)
        if not self.object(sha).exists():
            tmp = self.root / "objects" / f".{uuid.uuid4().hex}"
            shutil.copyfile(path, tmp)
            tmp.chmod(0o444)
            os.replace(tmp, self.object(sha))
        data["entries"][name] = sha
        self._write(manifest, data)
        return sha

    def seal(self, manifest):
        data = self.read(manifest)
        for sha in data["entries"].values():
            self._check(sha)
        self._write(manifest, data | {"status": "sealed"})

    def read(self, manifest):
        return json.loads(self._manifest(manifest).read_text())

    def fetch(self, manifest, name):
        """Путь к объекту запечатанного манифеста, содержимое сверено с SHA-256."""
        data = self.read(manifest)
        if data["status"] != "sealed":
            raise Broken("manifest is not sealed")
        sha = data["entries"][name]
        self._check(sha)
        return self.object(sha)

    def object(self, sha):
        return self.root / "objects" / sha

    def delete(self, sha):
        if any(sha in m["entries"].values() for m in self.sealed()):
            raise Broken("object is in a sealed manifest")
        self.object(sha).unlink()

    def sealed(self):
        found = (self.read(p.stem) | {"id": p.stem} for p in (self.root / "manifests").glob("*.json"))
        return [m for m in found if m["status"] == "sealed"]

    def _check(self, sha):
        if not self.object(sha).exists() or _digest(self.object(sha)) != sha:
            raise Broken(f"object does not match checksum: {sha}")

    def _manifest(self, manifest):
        return self.root / "manifests" / f"{manifest}.json"

    def _write(self, manifest, data):
        tmp = self._manifest(manifest).with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self._manifest(manifest))


def _digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
