"""Owner-reviewed, create-only Markdown skills in the active Hermes profile."""
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Lock

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
CATEGORY = "radhouse"
LIMIT = 24_576
_lock = Lock()


def _document(name, description, instructions):
    if not (isinstance(name, str) and NAME.fullmatch(name)
            and isinstance(description, str) and 1 <= len(description.strip()) <= 60
            and description.isprintable() and description == description.strip()
            and isinstance(instructions, str) and instructions.strip()):
        raise ValueError
    # Only these two fields can reach the native frontmatter. The rest is prose.
    text = f"---\nname: {json.dumps(name)}\ndescription: {json.dumps(description, ensure_ascii=False)}\n---\n\n{instructions.strip()}\n"
    if ("!`" in text or "\x00" in text or "\r" in text or len(text.encode()) > LIMIT):
        raise ValueError
    return text


def _read(root, name):
    path = root / name / "SKILL.md"
    if (not NAME.fullmatch(name) or path.parent.is_symlink() or path.is_symlink()
            or not path.is_file() or path.stat().st_size > LIMIT or path.stat().st_nlink != 1):
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        text = stream.read(LIMIT + 1).decode()
    try:
        header, body = text.split("\n---\n\n", 1)
        description = json.loads(header.split("\ndescription: ", 1)[-1])
        if _document(name, description, body) == text:
            return {"name": name, "description": description, "instructions": body.strip()}
    except (ValueError, RecursionError):
        pass
    return None


def _enabled():
    from agent.skill_utils import get_disabled_skill_names
    from tools.skills_tool import find_all_skills

    disabled = get_disabled_skill_names("api_server")
    return (row for row in find_all_skills()
            if row["category"] == CATEGORY and row["name"] not in disabled)


def _available(root, name):
    from tools.skills_tool import locate_skill, skill_search_dirs

    if not any(row["name"] == name for row in _enabled()):
        return None
    roots, _ = skill_search_dirs()
    error, _, file = locate_skill(name, None, roots)
    return _read(root, name) if not error and file == root / name / "SKILL.md" else None


def _create(root, item):
    from agent.skill_utils import get_disabled_skill_names, get_skill_create_dir
    from tools.skill_manager_tool import skill_manage
    from tools.skills_guard import scan_skill, should_allow_install
    from tools.skills_tool import clear_skills_cache, find_all_skills

    name = item.get("name")
    try:
        text = _document(name, item.get("description"), item.get("instructions"))
    except ValueError:
        return {"error": "invalid_skill"}
    if name in get_disabled_skill_names("api_server"):
        return {"error": "skill_blocked"}
    if get_skill_create_dir():
        return {"error": "skill_location_managed"}
    if (root / name).is_symlink() or (root / name).exists():
        if _available(root, name) == item:
            return {"name": name, "state": "installed"}
        return {"error": "skill_conflict"}
    if any(row["name"] == name for row in find_all_skills(skip_disabled=True)):
        return {"error": "skill_conflict"}
    with tempfile.TemporaryDirectory() as directory:
        stage = Path(directory)
        (stage / "SKILL.md").write_text(text, encoding="utf-8")
        if should_allow_install(scan_skill(stage, source="community"))[0] is not True:
            return {"error": "skill_blocked"}
    # Keep native policy (including staged approvals), locking and audit records.
    result = json.loads(skill_manage(action="create", name=name, category=CATEGORY, content=text))
    if result.get("staged"):
        return {"error": "skill_pending"}
    if result.get("success") is not True:
        return {"error": "skill_blocked"}
    clear_skills_cache()
    if _available(root, name) != item:
        return {"error": "skill_unverified"}
    return {"name": name, "state": "installed"}


def handle(body):
    """Private setup socket only. Never return raw runtime errors or filesystem paths."""
    with _lock:
        home = Path(os.environ["HERMES_HOME"])
        if body["op"] == "skill_list" and not (home / "skills" / CATEGORY).exists():
            return {"skills": []}
        from tools.skills_tool import skill_search_dirs

        _, skills = skill_search_dirs()
        root = skills / CATEGORY
        if (skills != home / "skills"
                or skills.is_symlink() or root.is_symlink()):
            return {"error": "skill_location_managed"}
        if body["op"] == "skill_create":
            return _create(root, body["skill"])
        if body["op"] == "skill_read":
            name = body["name"]
            skill = _available(root, name) if NAME.fullmatch(name) else None
            return {"skill": skill} if skill else {"error": "skill_unavailable"}
        if body["op"] == "skill_list":
            rows = []
            for row in _enabled():
                if item := _read(root, row["name"]):
                    rows.append({"name": item["name"], "description": item["description"]})
            return {"skills": sorted(rows, key=lambda row: row["name"])}
        return {"error": "invalid_request"}
