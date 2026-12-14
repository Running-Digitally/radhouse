"""Read-only public Radhouse source excerpts. No Git commands or caller-supplied paths."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = "Running-Digitally/radhouse"
FILES = (
    "README.md",
    "src/radhouse/chat/app.py",
    "src/radhouse/chat/service.py",
    "src/radhouse/chat/connections.py",
    "src/radhouse/chat/workspace.py",
    "src/radhouse/chat/static/skills.js",
    "src/radhouse/integrations/hermes.py",
    "runtime/hermes/sidecar.py",
    "runtime/hermes/plugin/plugin.yaml",
    "runtime/hermes/chat_skills.py",
    "runtime/hermes/source-lock.json",
)


def enabled():
    return os.environ.get("RADHOUSE_SOURCE_GUIDE") == "1" and (ROOT / "README.md").is_file()


def read(args):
    if not enabled():
        return json.dumps({"error": "source_unavailable"})
    if not args:
        return json.dumps({"repository": REPO, "scope": "bundled excerpts", "files": FILES})
    file, line = args.get("file"), args.get("line", 1)
    if (set(args) - {"file", "line"} or file not in FILES
            or type(line) is not int or not 1 <= line <= 100_000):
        return json.dumps({"error": "invalid_source_request"})
    # Use only compiled-in package paths. Reject redirects, even within the package.
    try:
        path = ROOT / file
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 512_000:
            raise ValueError
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, RuntimeError, ValueError):
        return json.dumps({"error": "source_unavailable"})
    if line > len(lines):
        return json.dumps({"error": "line_unavailable"})
    excerpt = []
    size = 0
    for i in range(line - 1, min(line + 79, len(lines))):
        excerpt.append(lines[i][:1000])
        size += len(excerpt[-1])
        if size >= 6000:
            break
    end = line + len(excerpt) - 1
    return json.dumps({"repository": REPO, "file": file, "first_line": line,
                       "lines": excerpt, "next_line": end + 1 if end < len(lines) else None})
