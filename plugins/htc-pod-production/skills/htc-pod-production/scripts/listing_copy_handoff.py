"""Validate and exchange finalized listing copy within one HTC product batch."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

COPY_NAME = re.compile(r"listing-copy-v([1-9][0-9]*)\.json")
MARKER = "{关键词}"


def required_text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing text: {key}")
    return value


def validate(data, batch_id):
    if not isinstance(data, dict) or data.get("schema") != "htc-listing-copy/1":
        raise ValueError("Invalid listing-copy schema")
    if data.get("batch_id") != batch_id or not batch_id.strip():
        raise ValueError("Batch ID mismatch")
    version = data.get("version")
    if type(version) is not int or version < 1:
        raise ValueError("Version must be a positive integer")
    source_key = "copy_reference" if "copy_reference" in data else "approval_reference"
    required_text(data, source_key)
    groups = data.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError("Supply at least one finalized copy group")
    ids = set()
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("Invalid copy group")
        key = required_text(group, "group_id")
        if key in ids:
            raise ValueError(f"Duplicate copy group: {key}")
        ids.add(key)
        for field in ("product_name", "applies_to", "language", "description"):
            required_text(group, field)
        title = required_text(group, "title_template")
        if title.count(MARKER) != 1:
            raise ValueError(f"{key}: title template must contain exactly one {MARKER}")
        bullets = group.get("bullets")
        if not isinstance(bullets, list) or len(bullets) != 5 or any(
            not isinstance(bullet, str) or not bullet.strip() for bullet in bullets
        ):
            raise ValueError(f"{key}: exactly five non-empty bullets are required")
    return version


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write_once(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp_path = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp_path.unlink(missing_ok=True)
            raise
    try:
        if os.name == "nt":
            temp_path.rename(path)
        else:
            os.link(temp_path, path)
    except FileExistsError:
        if path.read_bytes() != content:
            raise ValueError(f"Existing handoff differs: {path.name}") from None
    finally:
        temp_path.unlink(missing_ok=True)


def record_application(receipts, info, workbook):
    digest = hashlib.sha256()
    with workbook.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    workbook_hash = digest.hexdigest()
    entry = dict(info, status="applied", workbook=str(workbook), workbook_sha256=workbook_hash)
    content = encode(entry)
    stem = f"listing-copy-v{info['version']}"
    # Keep the first receipt readable by existing batch records.
    receipt = receipts / f"{stem}.applied.json"
    try:
        write_once(receipt, content)
    except ValueError:
        workbook_key = hashlib.sha256(
            encode([os.path.normcase(str(workbook)), workbook_hash])
        ).hexdigest()
        receipt = receipts / f"{stem}.{workbook_key}.applied.json"
        write_once(receipt, content)
    return receipt, workbook_hash


def latest_version(outbox):
    return max(
        (int(match[1]) for p in outbox.glob("listing-copy-v*.json")
         if (match := COPY_NAME.fullmatch(p.name))),
        default=0,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("publish", "receive", "apply"))
    cli.add_argument("batch_dir", type=Path)
    cli.add_argument("--batch-id", required=True)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--version", type=int)
    cli.add_argument("--sha256")
    cli.add_argument("--workbook", type=Path)
    args = cli.parse_args()
    try:
        batch = args.batch_dir.resolve(strict=True)
        if not batch.is_dir():
            raise ValueError("Batch root must be a directory")
        outbox = batch / "轮播图与PSD" / "交接"
        receipts = batch / "上架交付" / "交接"
        latest = latest_version(outbox)
        if args.action == "publish":
            if args.input is None:
                raise ValueError("publish requires --input")
            data = json.loads(args.input.read_text(encoding="utf-8-sig"))
            version = validate(data, args.batch_id)
            if version < latest:
                raise ValueError(f"A newer copy version already exists: v{latest}")
            payload = outbox / f"listing-copy-v{version}.json"
            write_once(payload, encode(data))
        else:
            version = latest if args.version is None else args.version
            if version <= 0 or version != latest:
                raise ValueError(f"Expected the latest finalized copy version: v{latest}")
            payload = outbox / f"listing-copy-v{version}.json"

        content = payload.read_bytes()
        if validate(json.loads(content), args.batch_id) != version:
            raise ValueError("Copy filename and version do not match")
        digest = hashlib.sha256(content).hexdigest()
        if args.sha256 and digest != args.sha256.lower():
            raise ValueError("Copy checksum mismatch")
        info = {"batch_id": args.batch_id, "version": version, "sha256": digest,
                "path": str(payload)}
        receipt = receipts / f"listing-copy-v{version}.received.json"
        if args.action == "receive":
            write_once(receipt, encode(dict(info, status="received")))
        elif args.action == "apply":
            if receipt.read_bytes() != encode(dict(info, status="received")):
                raise ValueError("Read and acknowledge the exact copy version first")
            if args.workbook is None:
                raise ValueError("apply requires --workbook")
            workbook = args.workbook.resolve(strict=True)
            current = batch / "插件批次状态.json"
            state = json.loads(current.read_text(encoding="utf-8-sig")) if current.is_file() else {}
            final = state.get("listing_final", {})
            published = state.get("batch_id") == args.batch_id and (
                final.get("path") and Path(final["path"]).resolve() == workbook
                and workbook.parent == batch.parent.parent / "01_上架表"
                and state.get("copy", {}).get("sha256") == digest)
            if published:
                with workbook.open("rb") as stream:
                    published = hashlib.file_digest(stream, "sha256").hexdigest() == final.get("sha256")
            if (not workbook.is_file() or workbook.suffix.lower() not in (".xlsx", ".xlsm")
                    or not (published or workbook.is_relative_to((batch / "上架交付").resolve()))):
                raise ValueError("请选择本批上架草稿或已登记的正式表")
            receipt, workbook_hash = record_application(receipts, info, workbook)
            info["workbook_sha256"] = workbook_hash
        if args.action != "publish":
            info["receipt"] = str(receipt)
        print(json.dumps(info, ensure_ascii=True))
    except (OSError, ValueError) as exc:
        cli.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
