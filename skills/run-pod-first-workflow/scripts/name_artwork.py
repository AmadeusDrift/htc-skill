"""Screen candidate artwork names before creating keyword-named copies."""
import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from scan_text import Scanner, norm, tokens


class FilenameRules:
    def __init__(self):
        self.scanner = Scanner()
        source = self.scanner.assets / "filename_terms.json"
        raw = source.read_bytes()
        rules = json.loads(raw)
        self.visual_notes = rules["visual_notes"]
        self.terms = {tuple(m.group() for m in tokens(norm(t))): t for t in rules["terms"]}
        self.longest = max(map(len, self.terms))
        self.version = hashlib.sha256(self.scanner.ruleset_sha256.encode() + raw + Path(__file__).read_bytes()).hexdigest()

    def inspect(self, keyword):
        text = norm(keyword)
        words = [m.group() for m in tokens(text)]
        blocked = set()
        if "jeep" in "".join(c for c in text if c.isalnum()) or "吉普" in text:
            blocked.add("Jeep")
        for i in range(len(words)):
            for length in range(1, min(self.longest, len(words)-i)+1):
                term = self.terms.get(tuple(words[i:i+length]))
                if term:
                    blocked.add(term)
        scan = self.scanner.scan(keyword)
        for hit in scan["hits"]:
            if hit["action"] != "allow_context" and (hit["severity"] == "high" or hit["action"] in ("rewrite", "rewrite_suggested")):
                blocked.add(hit["source_term"])
        return {"keyword": keyword, "blocked": sorted(blocked), "scan_status": scan["status"], "hits": scan["hits"]}


def save_names(rows, output, report):
    rules = FilenameRules()
    records = []
    used = set()
    copies = []
    for row in rows:
        source = Path(row["source"]).resolve(strict=True)
        name = row["keyword"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*", name) or len(name) > 15:
            raise ValueError(f"请重新生成 15 字符内的英文关键词：{name}")
        target = output / (name + source.suffix)
        if name.casefold() in used or target.is_reserved():
            raise ValueError(f"请重新生成唯一的可用文件名：{name}")
        used.add(name.casefold())
        records.append(dict(rules.inspect(name), source=str(source), filename=target.name))
        copies.append((source, target))
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(dict(ruleset_sha256=rules.version, records=records), ensure_ascii=False, indent=2), encoding="utf8")
    if any(record["blocked"] for record in records):
        raise ValueError("命名命中避用词，请根据报告逐图改写并复扫：" + str(report))
    output.mkdir(parents=True, exist_ok=True)
    for source, target in copies:
        with tempfile.NamedTemporaryFile(dir=output, delete=False) as tmp:
            temporary = Path(tmp.name)
        try:
            shutil.copyfile(source, temporary)
            try:
                # Exclusive publication; rename on Windows also supports SMB volumes without hard links.
                if os.name == "nt":
                    os.rename(temporary, target)
                else:
                    os.link(temporary, target)
            except FileExistsError:
                import filecmp
                if not filecmp.cmp(temporary, target, shallow=False):
                    raise ValueError(f"同名文件内容不同：{target}")
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for option in ("input", "output", "report"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    save_names(json.loads(args.input.read_text(encoding="utf-8-sig")), args.output, args.report)
