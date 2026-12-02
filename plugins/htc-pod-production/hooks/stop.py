import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from continuation import stop_decision


if __name__ == "__main__":
    try:
        event = json.load(sys.stdin.buffer)
        result = stop_decision(event) if isinstance(event, dict) else {}
    except (OSError, ValueError) as error:
        result = {"systemMessage": f"HTC 生产接续状态暂时无法读取：{error}"}
    print(json.dumps(result))
