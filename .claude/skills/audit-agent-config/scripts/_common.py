"""Shared frontmatter parsing, skill origin, and audit history helpers for audit-agent-config."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

VENDORED_SKILLS: frozenset[str] = frozenset(
    {
        "agent-browser",
        "agent-desktop",
        "herdr",
        "playwright-cli",
        "obsidian-markdown",
        "obsidian-cli",
        "obsidian-bases",
    }
)

FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
YAML_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:(?:\s+(.*)|\s*)$")
UNQUOTED_COLON_RE = re.compile(r":(?:\s|$)")
INLINE_COMMENT_RE = re.compile(r"(?<=\s)#.*$")

HISTORY_NOTE = Path("001_note") / "audit-agent-config実行履歴.md"
HISTORY_DAY_RE = re.compile(r"^- \[\[(\d{4}-\d{2}-\d{2})\]\]")
HISTORY_ENTRY_RE = re.compile(r"^  - (単発|定期|全件)[^:：]*[:：](.*)$")
HISTORY_FILE_AUDIT_RE = re.compile(
    r"`([^`/]+)`[ \t]+(`[^`]*[/.][^`]*`(?:(?:\s*[・,、]\s*|[ \t]+)`[^`]*[/.][^`]*`)*)"
)


@dataclass
class ParsedFrontmatter:
    fields: dict[str, str] = field(default_factory=dict)
    body: str = ""
    has_frontmatter: bool = False
    multiline_keys: set[str] = field(default_factory=set)
    syntax_errors: list[str] = field(default_factory=list)


def strip_fences(body: str) -> str:
    """Return markdown body with fenced code blocks removed."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in body.splitlines():
        if fence_char is not None:
            if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = None
                fence_len = 0
            continue
        m = FENCE_RE.match(line)
        if m:
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            continue
        out.append(line)
    return "\n".join(out)


def _strip_inline_comment(val: str) -> str:
    if val.startswith("#"):
        return ""
    return INLINE_COMMENT_RE.sub("", val).rstrip()


def _parse_quoted_scalar(buf: str, key: str, syntax_errors: list[str]) -> str:
    quote = buf[0]
    chars: list[str] = []
    idx = 1
    n = len(buf)
    closed = False

    if quote == '"':
        escapes = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r", "/": "/"}
        while idx < n:
            ch = buf[idx]
            if ch == "\\":
                if idx + 1 < n:
                    nxt = buf[idx + 1]
                    chars.append(escapes.get(nxt, nxt))
                    idx += 2
                    continue
                syntax_errors.append(f"unclosed_quote({key})")
                return "".join(chars)
            if ch == '"':
                closed = True
                idx += 1
                break
            chars.append(ch)
            idx += 1
    else:
        while idx < n:
            ch = buf[idx]
            if ch == "'":
                if idx + 1 < n and buf[idx + 1] == "'":
                    chars.append("'")
                    idx += 2
                    continue
                closed = True
                idx += 1
                break
            chars.append(ch)
            idx += 1

    if not closed:
        syntax_errors.append(f"unclosed_quote({key})")
        return "".join(chars)

    rest = buf[idx:].strip()
    if rest and not rest.startswith("#"):
        syntax_errors.append(f"trailing_chars({key})")
    return "".join(chars)


def _quote_is_closed(buf: str) -> bool:
    quote = buf[0]
    idx = 1
    n = len(buf)
    if quote == '"':
        while idx < n:
            if buf[idx] == "\\":
                idx += 2
                continue
            if buf[idx] == '"':
                return True
            idx += 1
        return False
    while idx < n:
        if buf[idx] == "'":
            if idx + 1 < n and buf[idx + 1] == "'":
                idx += 2
                continue
            return True
        idx += 1
    return False


def parse_frontmatter(text: str) -> ParsedFrontmatter:
    """Parse YAML frontmatter strictly enough to catch silent skill drops by agents without external deps."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ParsedFrontmatter(body=text)

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return ParsedFrontmatter(body=text, syntax_errors=["unclosed_frontmatter"])

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :])
    fields: dict[str, str] = {}
    multiline_keys: set[str] = set()
    syntax_errors: list[str] = []

    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        m = YAML_KEY_RE.match(line)
        if not m:
            syntax_errors.append(f"invalid_line({i + 2})")
            i += 1
            continue

        key = m.group(1)
        raw_val = (m.group(2) or "").strip()

        if raw_val in ("|", ">", "|-", ">-", "|+", ">+"):
            multiline_keys.add(key)
            block_lines: list[str] = []
            i += 1
            while i < len(fm_lines) and (fm_lines[i].startswith((" ", "\t")) or not fm_lines[i].strip()):
                block_lines.append(fm_lines[i].strip())
                i += 1
            while block_lines and not block_lines[-1]:
                block_lines.pop()
            joiner = "\n" if raw_val.startswith("|") else " "
            fields[key] = joiner.join(block_lines).strip()
            continue

        if raw_val == "":
            sub_lines: list[str] = []
            i += 1
            while i < len(fm_lines) and fm_lines[i].startswith((" ", "\t")):
                sub_lines.append(fm_lines[i].strip())
                i += 1
            if sub_lines:
                multiline_keys.add(key)
                fields[key] = " ".join(s for s in sub_lines if s and not s.startswith("#")).strip()
            else:
                fields[key] = ""
            continue

        if raw_val[0] in ('"', "'"):
            buf = raw_val
            i += 1
            while not _quote_is_closed(buf) and i < len(fm_lines):
                multiline_keys.add(key)
                buf += " " + fm_lines[i].strip()
                i += 1
            fields[key] = _parse_quoted_scalar(buf, key, syntax_errors)
            continue

        parts = [_strip_inline_comment(raw_val)]
        i += 1
        while i < len(fm_lines) and fm_lines[i].startswith((" ", "\t")):
            multiline_keys.add(key)
            parts.append(_strip_inline_comment(fm_lines[i].strip()))
            i += 1
        has_colon_err = any(UNQUOTED_COLON_RE.search(pt) for pt in parts if pt)
        if has_colon_err:
            syntax_errors.append(f"unquoted_colon({key})")
        fields[key] = " ".join(pt for pt in parts if pt).strip()

    return ParsedFrontmatter(
        fields=fields,
        body=body,
        has_frontmatter=True,
        multiline_keys=multiline_keys,
        syntax_errors=list(dict.fromkeys(syntax_errors)),
    )


def find_history_note(workspace: Path | None) -> Path | None:
    """Find the audit history note in the workspace, or in a my-vault checkout next to this repo."""
    script_repo = Path(__file__).resolve().parents[4]
    for base in (workspace, script_repo.parent / "my-vault"):
        if base is not None and (base / HISTORY_NOTE).is_file():
            return base / HISTORY_NOTE
    return None


def load_audit_dates(
    note: Path | None,
) -> tuple[dict[str, str], dict[str, str], dict[tuple[str, str], str]]:
    """Return the latest audit date per skill, repository, and (repo, relative_path) from the note."""
    skills: dict[str, str] = {}
    repos: dict[str, str] = {}
    files: dict[tuple[str, str], str] = {}
    if note is None or not note.is_file():
        return skills, repos, files
    day = ""
    for line in note.read_text(encoding="utf-8", errors="replace").splitlines():
        if m := HISTORY_DAY_RE.match(line):
            day = m.group(1)
        elif day and (m := HISTORY_ENTRY_RE.match(line)):
            head = m.group(2).split("（")[0]
            if m.group(1) == "単発" and (fms := list(HISTORY_FILE_AUDIT_RE.finditer(head))):
                for fm in fms:
                    repo = fm.group(1)
                    for rel in re.findall(r"`([^`]+)`", fm.group(2)):
                        key = (repo, rel.removeprefix("./").strip("/"))
                        files[key] = max(files.get(key, ""), day)
            else:
                bucket = skills if m.group(1) == "単発" else repos
                for name in re.findall(r"`([^`]+)`", head):
                    bucket[name] = max(bucket.get(name, ""), day)
    return skills, repos, files


def load_skill_lock_names(agents_home: Path | None = None) -> set[str]:
    """Read skill names installed by gh skill / skill-lock.json if present."""
    base = agents_home if agents_home is not None else (Path.home() / ".agents")
    lock_file = base / ".skill-lock.json"
    if not lock_file.is_file():
        return set()
    try:
        data = json.loads(lock_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    skills = data.get("skills") if isinstance(data, dict) else None
    if isinstance(skills, dict):
        return {str(k) for k in skills.keys()}
    return set()


def is_under(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (OSError, ValueError):
        return False


def classify_skill_origin(
    skill_dir: Path,
    claude_home: Path | None = None,
    agents_home: Path | None = None,
    lock_names: set[str] | None = None,
    extra_homes: tuple[Path | None, ...] = (),
) -> str:
    """Classify a skill directory into 'own', 'vendored', or 'third-party'."""
    try:
        real_dir = skill_dir.resolve()
    except OSError:
        real_dir = skill_dir
    name = real_dir.name
    if name in VENDORED_SKILLS:
        return "vendored"

    global_skill_roots: list[Path] = []
    for home_cfg in (claude_home, agents_home, *extra_homes):
        if home_cfg is not None:
            sd = home_cfg / "skills"
            if sd.is_dir():
                try:
                    global_skill_roots.append(sd.resolve())
                except OSError:
                    pass

    if any(real_dir.parent == groot for groot in global_skill_roots):
        return "third-party"
    if lock_names and name in lock_names and any(is_under(real_dir, groot) for groot in global_skill_roots):
        return "third-party"
    return "own"
