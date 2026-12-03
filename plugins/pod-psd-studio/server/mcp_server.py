"""Local stdio MCP adapter for the bundled PSD authoring commands."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/pod-psd-studio/scripts"
VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def capabilities():
    photoshop = False
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Photoshop.Application\CLSID"):
                photoshop = True
        except OSError:
            pass
    dependencies = {name: importlib.util.find_spec(name) is not None for name in ("PIL", "numpy")}
    shell = shutil.which("pwsh")
    return {"version": "0.1.3", "python": sys.executable, "dependencies": dependencies,
            "powershell": shell, "photoshop_registered": photoshop,
            "ready": all(dependencies.values()) and bool(shell and photoshop),
            "skill": str(SCRIPTS.parent / "SKILL.md")}


def path(value):
    location = Path(value)
    if not location.is_absolute():
        raise ValueError("Use an absolute local path")
    return location.resolve()


def invoke(argv):
    result = subprocess.run(argv, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=540, check=False)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip()[-8000:] or "Local command failed")
    return result.stdout.strip()


def author(command, output, source=None):
    argv = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "pod_author.py"), command, str(output)]
    if source is not None:
        argv.append(str(source))
    return invoke(argv)


def photoshop(mode, output, config):
    shell = shutil.which("pwsh")
    if not shell:
        raise ValueError("PowerShell 7 (pwsh) is required")
    invoke([shell, "-NoLogo", "-NoProfile", "-File", str(SCRIPTS / "run-mockup.ps1"),
            "-Mode", mode, "-ConfigPath", str(output / config), "-LockTimeoutSeconds", "20"])


def status(output):
    artifacts = {"plan": "review-plan.json", "prebuild_review": "prebuild-review.json",
                 "psd": "candidate.psd", "export_report": "exports/export-report.json",
                 "evidence_index": "evidence-index.json", "visual_review": "visual-review.json"}
    visible = {key: str(output / file) for key, file in artifacts.items() if (output / file).is_file()}
    return {"output": str(output), "files": visible,
            "originals": sorted(str(path) for path in (output / "evidence").glob("*-original.png")),
            "overlays": sorted(str(path) for path in (output / "evidence").glob("*-overlay.png")),
            "bases": sorted(str(path) for path in (output / "evidence").glob("*-base.png")),
            "review_images": sorted(str(path) for path in (output / "evidence").glob("review-*.jpg")),
            "details": sorted(str(path) for path in (output / "evidence").glob("detail-*.jpg"))}


def run_stage(name, args):
    if name == "get_capabilities":
        return capabilities()
    output = path(args["output_dir"])
    if name == "prepare_project":
        author("prepare", output, path(args["project_file"]))
    elif name == "record_prebuild":
        author("pre-review", output, path(args["findings_file"]))
    elif name == "build_psd":
        if not (output / "candidate.psd").is_file():
            photoshop("Build", output, "build.json")
    elif name == "export_tests":
        if not (output / "isolated/candidate.psd").is_file():
            author("isolate", output)
        export_report = output / "exports/export-report.json"
        if not (output / "exports").exists():
            photoshop("Export", output, "export.json")
        if not export_report.is_file():
            raise ValueError("Incomplete Photoshop export. Inspect the run and prepare a new revision.")
        if not (output / "evidence-index.json").is_file():
            author("evidence", output)
    elif name == "record_visual_review":
        author("record", output, path(args["findings_file"]))
    return status(output)


DEFINITIONS = {
    "get_capabilities": ("检查本机 PSD 工具依赖。", ()),
    "prepare_project": ("创建 PSD 工程，生成原图、底图和蒙版叠图。", ("output_dir", "project_file")),
    "record_prebuild": ("登记 Codex 对原图和叠图的制作前视觉复核。", ("output_dir", "findings_file")),
    "build_psd": ("使用 Photoshop 创建联动候选 PSD。需要已有制作前复核。", ("output_dir",)),
    "export_tests": ("隔离重开 PSD，实际替换三张测试印花，生成局部视觉证据。", ("output_dir",)),
    "get_project_status": ("读取工程状态和证据文件路径。", ("output_dir",)),
    "record_visual_review": ("登记实际出图后的 Codex 视觉复核结论。", ("output_dir", "findings_file")),
}


def handle(method, params):
    if method == "initialize":
        requested = params.get("protocolVersion")
        return {"protocolVersion": requested if requested in VERSIONS else "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "pod-psd-studio", "version": "0.1.3"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": name, "description": description,
                           "inputSchema": {"type": "object", "additionalProperties": False,
                                           "properties": {key: {"type": "string"} for key in fields},
                                           "required": list(fields)},
                           "annotations": {"readOnlyHint": name in {"get_capabilities", "get_project_status"},
                                           "destructiveHint": False, "openWorldHint": False}}
                          for name, (description, fields) in DEFINITIONS.items()]}
    if method == "tools/call":
        try:
            name, args = params["name"], params.get("arguments", {})
            _, fields = DEFINITIONS[name]
            if not isinstance(args, dict) or set(args) != set(fields) or any(
                    not isinstance(value, str) for value in args.values()):
                raise ValueError("Tool arguments do not match the declared fields")
            result = run_stage(name, args)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
            return {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        return {"structuredContent": result, "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
    raise LookupError(method)


def main():
    for line in sys.stdin.buffer:
        ident = None
        try:
            message = json.loads(line)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                error = (-32600, "Invalid request")
            elif "id" not in message:
                continue
            else:
                ident = message["id"]
                params = message.get("params", {})
                if not isinstance(params, dict):
                    raise ValueError("Params must be an object")
                result = handle(message.get("method"), params)
                print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)
                continue
        except json.JSONDecodeError:
            error = (-32700, "Parse error")
        except (ValueError, TypeError):
            error = (-32602, "Invalid params")
        except LookupError:
            error = (-32601, "Method not found")
        print(json.dumps({"jsonrpc": "2.0", "id": ident,
                          "error": {"code": error[0], "message": error[1]}}), flush=True)


if __name__ == "__main__":
    main()
