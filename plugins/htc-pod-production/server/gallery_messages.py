"""Verify the review images and subsequent user reply in the bound local Codex rollout."""
import json
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from artifacts import require


def messages(state):
    thread = state["image_thread"]
    require(re.fullmatch(r"[\w-]+", thread), "图像对话 ID 无效")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    for folder in ("sessions", "archived_sessions"):
        for path in (home / folder).glob(f"**/*-{thread}.jsonl"):
            rows = []
            matched = False
            with path.open(encoding="utf-8-sig") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue  # The host can be appending the last line.
                    payload = event.get("payload") or {}
                    if event.get("type") == "session_meta":
                        matched = payload.get("id") == thread
                    if event.get("type") != "response_item" or payload.get("type") != "message":
                        continue
                    role = payload.get("role")
                    if role not in {"assistant", "user"}:
                        continue
                    body = "\n".join(p.get("text", "") for p in payload.get("content", []) if isinstance(p, dict))
                    if not body.strip() or (role == "user" and body.lstrip().startswith(("<environment_context>", "<permissions instructions>", "# AGENTS.md instructions"))):
                        continue
                    try:
                        stamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
                    except (KeyError, ValueError):
                        continue
                    rows.append((role, stamp, body))
            if matched:
                return rows
    raise ValueError("尚未读到本机图像对话的会话记录。核对原宿主和真实对话 ID，稍后重读本轮消息")


def normal_path(value):
    value = unquote(value).strip("<>").replace("\\", "/")
    if re.match(r"^/[a-zA-Z]:/", value):
        value = value[1:]
    return os.path.normcase(value)


def sent_receipt(state):
    gallery = state["gallery"]
    expected = {normal_path(p) for p in gallery["review"]["display_paths"]}
    require(bool(expected), "没有可发审的本版完整图组")
    seen = set()
    for index, (role, stamp, body) in enumerate(messages(state)):
        if index < gallery.get("message_cursor", 0) or role != "assistant" or stamp < int(gallery["registered_at"] * 1000) / 1000:
            continue
        for line in body.splitlines():
            # One inline image per line also supports spaces and parentheses in local paths.
            for target in re.findall(r"!\[[^\]]*\]\((<[^>]+>|.+?)\)(?=\s*(?:$|!\[))", line):
                seen.add(normal_path(target.strip()))
        if expected <= seen:
            return {"version": gallery["version"], "time": stamp, "sha256": gallery["sha256"],
                    "review_sha256": gallery["review"]["sha256"], "message_index": index, "image_thread": state["image_thread"]}
    raise ValueError("尚未在图像对话找到完整的本版发审图。请逐行嵌入 display_paths 的每张图片，发出后重试登记")


def approved_reply(state, reply):
    sent = state.get("review_receipt", {})
    require(sent.get("version") == state["gallery"]["version"] and sent.get("sha256") == state["gallery"]["sha256"],
            "须先实际发出当前轮播审核版本")
    replies = [(t, b.strip()) for i, (role, t, b) in enumerate(messages(state))
               if i > sent["message_index"] and role == "user" and t >= sent["time"]]
    require(replies and isinstance(reply, str) and replies[-1][1] == reply.strip(),
            "请读取当前轮播发出后图像对话里最新的用户原话")
    normalized = re.sub(r"[\s。！!，,、.]+", "", unicodedata.normalize("NFKC", reply).lower())
    affirmative = re.fullmatch(r"(?:这[一]?[套版组]|本[次版]|[首整]套|轮播图?|审核|图片|看过了|我觉得|我看|效果|嗯|好的?)*"
        r"(?:通过[了]?|可以[了]?|同意|批准|确认通过|确认|没(?:有|啥|什么)?问题|满意|ok|okay|approved|yes|好[的了]?)"
        r"(?:[了哈啊啦]|(?:可以)?继续(?:做|生产|后续流程|下一步|套图)?|直接(?:继续|开始|生产)|往下(?:做|走)|开工|就按这[个套版])*(?:吧)?", normalized)
    require(affirmative, "这条回复未明确通过当前版。有修改要求时请改版重做并发审")
    return {"version": sent["version"], "reply": reply.strip(), "time": replies[-1][0],
            "review_sha256": sent["review_sha256"]}
