import hashlib
import json
from pathlib import Path


def hashes(root):
    # PDF в sources/ лежат только локально и в Git не входят
    skip = {*(root / "sources").glob("*.pdf"), *(root / "sources").rglob(".DS_Store")}
    files = sorted(f for f in (root / "sources").rglob("*") if f.is_file() and f not in skip)
    return {f.relative_to(root).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}


def update(root):
    """Пересобирает manifest.json; запускать только при осознанном изменении sources/."""
    text = json.dumps(hashes(root), ensure_ascii=False, indent=2)
    (root / "manifest.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    update(Path(__file__).resolve().parents[1])
