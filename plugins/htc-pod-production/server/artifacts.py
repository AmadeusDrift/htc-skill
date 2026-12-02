import hashlib
import json


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def artifact(directory, name, suffix=None):
    path = (directory / name).resolve()
    require(path.is_relative_to(directory) and path.is_file() and path.stat().st_size > 0
            and (suffix is None or path.suffix.lower() in suffix), "证据文件须存在于当前批次且格式有效")
    return path


def reference(path):
    return {"path": str(path), "sha256": digest(path)}
