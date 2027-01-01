#!/usr/bin/env python3
"""Collect skill inventory metrics across skill repositories and local agent logs.

Outputs for each skill:
  - scope (own vs vendored), description character length, and markdown line counts (SKILL.md + references/*.md)
  - invocation counts across Claude Code, Codex, and Antigravity,
    split into manual ($skill / /skill / <command-name>) and auto (Skill tool / .agents/skills SKILL.md read),
    excluding subagent sidechains and deduplicating manual+auto within the same user turn
  - references from other skills (Markdown + scripts) and repo configs (AGENTS.md, CLAUDE.md, rules, hooks)
  - last updated date (git log, falling back to mtime) and last individual audit date (audit history note)

Usage:
  /usr/bin/env python3 -B -I skill_inventory.py
      [--root DIR ...]
      [--claude-projects-dir DIR] [--codex-sessions-dir DIR] [--antigravity-dir DIR ...]
      [--history-note PATH] [--audit-queue] [--json]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    VENDORED_SKILLS,
    find_history_note,
    is_under,
    load_audit_dates,
    parse_frontmatter,
)

COMMAND_NAME_RE = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
COMMAND_TAGS_RE = re.compile(r"<command-(?:name|message|args)>.*?</command-(?:name|message|args)>", re.S)
LEADING_SKILL_RE = re.compile(r"^\s*[\$/]([a-z][a-z0-9-]+)(?=\s|$)")
INLINE_DOLLAR_SKILL_RE = re.compile(r"(?<!\S)\$([a-z][a-z0-9-]+)(?=\s|$|[、。,.!?)」）])")
AGENTS_SKILL_READ_RE = re.compile(r"/\.agents/skills/([a-z0-9-]+)/SKILL\.md\b")

HARNESS_PREFIXES = (
    "<task-notification>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<local-command-stdout>",
    "<system-reminder>",
)
CODEX_NOISE = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<user_instructions>",
    "<permissions instructions>",
    "<turn_aborted>",
)
CODEX_WRITE_TOOLS = frozenset({"apply_patch", "write_file", "edit_file"})

AGY_USER_REQ_RE = re.compile(r"<user_request>\s*(.*?)\s*</user_request>", re.S)
AGY_UPPER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
AGY_STRIP_TAGS_RE = re.compile(
    r"<(?:runtime_info|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?"
    r"</(?:runtime_info|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.S,
)

TOOLS = ("claude", "codex", "antigravity")


def find_repo_root(path: Path) -> Path:
    cur = path.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return cur


def has_skill_dir(root: Path) -> bool:
    return any((root / rel).is_dir() for rel in (".claude/skills", ".agents/skills", ".gemini/skills"))


def discover_default_roots() -> list[Path]:
    """Auto-discover dotfiles (from this script) and current workspace repo root if distinct."""
    roots: list[Path] = []
    script_repo = Path(__file__).resolve().parents[4]
    if has_skill_dir(script_repo):
        roots.append(script_repo)

    cwd_root = find_repo_root(Path.cwd())
    if has_skill_dir(cwd_root) and cwd_root not in roots:
        roots.append(cwd_root)

    return roots


def default_antigravity_roots() -> list[Path]:
    home = Path.home()
    candidates = [
        home / ".gemini" / "antigravity",
        home / ".gemini" / "antigravity-cli",
    ]
    return [p for p in candidates if p.is_dir()]


def get_last_updated(repo_root: Path, skill_dir: Path) -> str:
    try:
        rel = skill_dir.relative_to(repo_root)
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "log", "-1", "--format=%cs", "--", str(rel)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        out = proc.stdout.strip()
        if proc.returncode == 0 and out:
            return out
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    try:
        mtime = (skill_dir / "SKILL.md").stat().st_mtime
        return dt.date.fromtimestamp(mtime).isoformat()
    except OSError:
        return "-"


def count_ref_lines(skill_dir: Path) -> int:
    refs_dir = skill_dir / "references"
    if not refs_dir.is_dir():
        return 0
    total = 0
    for ref_md in sorted(refs_dir.rglob("*.md")):
        if not ref_md.is_file() or ref_md.name.startswith("."):
            continue
        try:
            total += len(ref_md.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
    return total


def collect_skills(roots: list[Path]) -> list[dict[str, Any]]:
    """Scan skill directories under each root (deduplicating internal symlinks, skipping external ones)."""
    skills: list[dict[str, Any]] = []
    seen_real_dirs: set[Path] = set()

    for root in roots:
        resolved_root = root.resolve()
        repo_name = resolved_root.name
        commands_dir = resolved_root / ".claude" / "commands"
        for rel_parent in (".claude/skills", ".agents/skills", ".gemini/skills"):
            parent = resolved_root / rel_parent
            if not parent.is_dir():
                continue
            for entry in sorted(parent.iterdir()):
                if entry.name.startswith(".") or not entry.is_dir():
                    continue
                if entry.name.startswith("source-command-"):
                    cmd = entry.name.removeprefix("source-command-")
                    if (commands_dir / f"{cmd}.md").is_file():
                        continue
                try:
                    real_dir = entry.resolve()
                except OSError:
                    continue
                if entry.is_symlink() and not is_under(real_dir, resolved_root):
                    continue
                skill_md = real_dir / "SKILL.md"
                if not skill_md.is_file() or real_dir in seen_real_dirs:
                    continue
                seen_real_dirs.add(real_dir)

                text = skill_md.read_text(encoding="utf-8", errors="replace")
                fm = parse_frontmatter(text)
                name = fm.fields.get("name", "").strip() or real_dir.name
                desc = fm.fields.get("description", "").strip()
                dmi = fm.fields.get("disable-model-invocation", "").strip().lower() == "true"
                scope = "vendored" if (name in VENDORED_SKILLS or real_dir.name in VENDORED_SKILLS) else "own"

                skills.append(
                    {
                        "repo": repo_name,
                        "root": resolved_root,
                        "dir": real_dir,
                        "skill_md": skill_md,
                        "name": name,
                        "dir_name": real_dir.name,
                        "scope": scope,
                        "description_len": len(desc),
                        "lines": len(text.splitlines()),
                        "ref_lines": count_ref_lines(real_dir),
                        "disable_model_invocation": dmi,
                        "by_tool": {t: {"manual": 0, "auto": 0} for t in TOOLS},
                        "manual_count": 0,
                        "auto_count": 0,
                        "referenced_by": [],
                        "last_updated": get_last_updated(resolved_root, real_dir),
                    }
                )
    return skills


def extract_manual_skills(text: str, known_names: set[str]) -> set[str]:
    """Extract manually invoked skill names from a single user message without matching arguments or paths."""
    found: set[str] = set()
    for m in COMMAND_NAME_RE.finditer(text):
        cmd = m.group(1)
        if cmd in known_names:
            found.add(cmd)

    stripped = COMMAND_TAGS_RE.sub(" ", text).strip()
    if not stripped:
        return found

    lead = LEADING_SKILL_RE.match(stripped)
    if lead:
        cmd = lead.group(1)
        if cmd in known_names:
            found.add(cmd)
        return found

    for m in INLINE_DOLLAR_SKILL_RE.finditer(stripped):
        cmd = m.group(1)
        if cmd in known_names:
            found.add(cmd)
    return found


def make_tool_meta(paths_desc: str) -> dict[str, Any]:
    return {
        "source": paths_desc,
        "log_files": 0,
        "oldest_date": None,
        "newest_date": None,
    }


def finalize_mtimes(meta: dict[str, Any], mtimes: list[float]) -> None:
    if mtimes:
        meta["oldest_date"] = dt.date.fromtimestamp(min(mtimes)).isoformat()
        meta["newest_date"] = dt.date.fromtimestamp(max(mtimes)).isoformat()


def count_claude_invocations(
    projects_dir: Path,
    known_names: set[str],
) -> tuple[dict[str, int], dict[str, int], dict[str, Any]]:
    """Count Claude Code invocations from top-level project jsonl logs (excluding subagent sidechains)."""
    manual = {name: 0 for name in known_names}
    auto = {name: 0 for name in known_names}
    meta = make_tool_meta(str(projects_dir))
    if not projects_dir.is_dir():
        return manual, auto, meta

    mtimes: list[float] = []
    for jsonl_path in sorted(projects_dir.glob("*/*.jsonl")):
        if not jsonl_path.is_file():
            continue
        meta["log_files"] += 1
        try:
            mtimes.append(jsonl_path.stat().st_mtime)
        except OSError:
            pass

        turn_manual: set[str] = set()
        turn_auto_seen: set[str] = set()
        try:
            with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "<command-name>" not in line and '"Skill"' not in line and "$" not in line and '"user"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict) or obj.get("isSidechain"):
                        continue
                    rec_type = obj.get("type")
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    content = msg.get("content")

                    if rec_type == "user":
                        if obj.get("isMeta"):
                            continue
                        texts: list[str] = []
                        if isinstance(content, str):
                            texts.append(content)
                        elif isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    t = block.get("text")
                                    if isinstance(t, str):
                                        texts.append(t)
                        user_texts = [t for t in texts if t.strip() and not t.lstrip().startswith(HARNESS_PREFIXES)]
                        if not user_texts:
                            continue
                        turn_manual = set()
                        turn_auto_seen = set()
                        turn_hits: set[str] = set()
                        for t in user_texts:
                            turn_hits |= extract_manual_skills(t, known_names)
                        for cmd in turn_hits:
                            manual[cmd] += 1
                            turn_manual.add(cmd)
                    elif rec_type == "assistant" and isinstance(content, list):
                        for block in content:
                            if (
                                isinstance(block, dict)
                                and block.get("type") == "tool_use"
                                and block.get("name") == "Skill"
                            ):
                                inp = block.get("input")
                                if isinstance(inp, dict):
                                    skill_name = inp.get("skill")
                                    if isinstance(skill_name, str):
                                        skill_name = skill_name.lstrip("/")
                                        if (
                                            skill_name in auto
                                            and skill_name not in turn_manual
                                            and skill_name not in turn_auto_seen
                                        ):
                                            auto[skill_name] += 1
                                            turn_auto_seen.add(skill_name)
        except OSError:
            continue

    finalize_mtimes(meta, mtimes)
    return manual, auto, meta


def iter_jsonl_lines(path: Path, warned_zstd: list[bool]):
    """Yield lines from .jsonl or .jsonl.zst without external Python packages."""
    if path.name.endswith(".zst"):
        try:
            proc = subprocess.run(["zstd", "-dc", str(path)], capture_output=True, check=False, timeout=15)
        except FileNotFoundError:
            if not warned_zstd[0]:
                print("WARN: zstd not found; skipping compressed Codex logs (*.zst)", file=sys.stderr)
                warned_zstd[0] = True
            return
        except subprocess.TimeoutExpired:
            return
        if proc.returncode != 0:
            return
        yield from proc.stdout.decode("utf-8", errors="replace").splitlines()
    else:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                yield from fh
        except OSError:
            return


def count_codex_invocations(
    codex_dir: Path,
    known_names: set[str],
) -> tuple[dict[str, int], dict[str, int], dict[str, Any]]:
    """Count Codex invocations from rollout-*.jsonl(.zst) logs, skipping spawned subagents."""
    manual = {name: 0 for name in known_names}
    auto = {name: 0 for name in known_names}
    meta = make_tool_meta(str(codex_dir))
    if not codex_dir.is_dir():
        return manual, auto, meta

    mtimes: list[float] = []
    warned_zstd = [False]
    for path in sorted(codex_dir.rglob("rollout-*.jsonl*")):
        if not path.is_file() or not (path.name.endswith(".jsonl") or path.name.endswith(".jsonl.zst")):
            continue

        is_subagent = False
        file_manual: dict[str, int] = {}
        file_auto: dict[str, int] = {}
        turn_manual: set[str] = set()
        turn_auto_seen: set[str] = set()

        for line in iter_jsonl_lines(path, warned_zstd):
            if "session_meta" not in line and "response_item" not in line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            rtype = rec.get("type")
            payload = rec.get("payload")
            if not isinstance(payload, dict):
                continue

            if rtype == "session_meta":
                if not isinstance(payload.get("source"), str):
                    is_subagent = True
                    break
                continue
            if rtype != "response_item":
                continue

            ptype = payload.get("type")
            if ptype == "message" and payload.get("role") == "user":
                raw_content = payload.get("content")
                if isinstance(raw_content, str):
                    text = raw_content
                elif isinstance(raw_content, list):
                    text = " ".join(c.get("text", "") for c in raw_content if isinstance(c, dict))
                else:
                    text = ""
                if not text.strip() or text.lstrip().startswith(CODEX_NOISE):
                    continue
                turn_manual = set()
                turn_auto_seen = set()
                for cmd in extract_manual_skills(text, known_names):
                    file_manual[cmd] = file_manual.get(cmd, 0) + 1
                    turn_manual.add(cmd)
            elif ptype in ("function_call", "custom_tool_call"):
                tname = str(payload.get("name") or "")
                if tname in CODEX_WRITE_TOOLS:
                    continue
                raw_args = payload.get("arguments") or payload.get("input") or ""
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False)
                if "/.agents/skills/" not in args_str:
                    continue
                for m in AGENTS_SKILL_READ_RE.finditer(args_str):
                    cmd = m.group(1)
                    if cmd in known_names and cmd not in turn_manual and cmd not in turn_auto_seen:
                        file_auto[cmd] = file_auto.get(cmd, 0) + 1
                        turn_auto_seen.add(cmd)

        if is_subagent:
            continue
        meta["log_files"] += 1
        try:
            mtimes.append(path.stat().st_mtime)
        except OSError:
            pass
        for cmd, cnt in file_manual.items():
            manual[cmd] += cnt
        for cmd, cnt in file_auto.items():
            auto[cmd] += cnt

    finalize_mtimes(meta, mtimes)
    return manual, auto, meta


def load_antigravity_subagents(root_dir: Path) -> set[str]:
    """Return conversation IDs that are subagents according to conversation_summaries.db."""
    db_path = root_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return set()
    subagents: set[str] = set()
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cur = con.execute(
                "SELECT conversation_id, parent_conversation_id, nesting_depth FROM conversation_summaries"
            )
            for conv_id, parent_id, depth in cur.fetchall():
                if bool(parent_id) or (isinstance(depth, int) and depth > 0):
                    subagents.add(str(conv_id))
        finally:
            con.close()
    except sqlite3.Error:
        return set()
    return subagents


def clean_antigravity_user_text(raw: str) -> str:
    m = AGY_USER_REQ_RE.search(raw)
    if m:
        return m.group(1).strip()
    m_up = AGY_UPPER_REQ_RE.search(raw)
    body = m_up.group(1) if m_up else raw
    return AGY_STRIP_TAGS_RE.sub("", body).strip()


def count_antigravity_invocations(
    agy_roots: list[Path],
    known_names: set[str],
) -> tuple[dict[str, int], dict[str, int], dict[str, Any]]:
    """Count Antigravity invocations, skipping subagent conversations."""
    manual = {name: 0 for name in known_names}
    auto = {name: 0 for name in known_names}
    meta = make_tool_meta(", ".join(str(r) for r in agy_roots) if agy_roots else "-")
    if not agy_roots:
        return manual, auto, meta

    mtimes: list[float] = []
    seen_convs: set[str] = set()
    for root in agy_roots:
        if not root.is_dir():
            continue
        subagent_ids = load_antigravity_subagents(root)
        brain_dir = root / "brain"
        if not brain_dir.is_dir():
            continue
        for transcript in sorted(brain_dir.glob("*/.system_generated/logs/transcript.jsonl")):
            if not transcript.is_file():
                continue
            conv_id = transcript.parents[2].name
            if conv_id in subagent_ids or conv_id in seen_convs:
                continue
            seen_convs.add(conv_id)
            meta["log_files"] += 1
            try:
                mtimes.append(transcript.stat().st_mtime)
            except OSError:
                pass

            turn_manual: set[str] = set()
            turn_auto_seen: set[str] = set()
            try:
                with transcript.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if "USER_INPUT" not in line and "PLANNER_RESPONSE" not in line:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        rtype = rec.get("type")

                        if rtype == "USER_INPUT":
                            if rec.get("source") not in (None, "", "USER_EXPLICIT"):
                                continue
                            text = clean_antigravity_user_text(str(rec.get("content") or ""))
                            if not text:
                                continue
                            turn_manual = set()
                            turn_auto_seen = set()
                            for cmd in extract_manual_skills(text, known_names):
                                manual[cmd] += 1
                                turn_manual.add(cmd)
                        elif rtype == "PLANNER_RESPONSE":
                            tool_calls = rec.get("tool_calls")
                            if not isinstance(tool_calls, list):
                                continue
                            for tc in tool_calls:
                                if not isinstance(tc, dict) or tc.get("name") not in ("read_file", "view_file"):
                                    continue
                                path_str = str((tc.get("args") or {}).get("Path") or "").strip('"')
                                m = AGENTS_SKILL_READ_RE.search(path_str)
                                if not m:
                                    continue
                                cmd = m.group(1)
                                if cmd in known_names and cmd not in turn_manual and cmd not in turn_auto_seen:
                                    auto[cmd] += 1
                                    turn_auto_seen.add(cmd)
            except OSError:
                continue

    finalize_mtimes(meta, mtimes)
    return manual, auto, meta


SCRIPT_TEXT_EXTS = frozenset({".py", ".sh", ".bash", ".zsh", ".rb", ".js", ".ts", ".mjs", ".cjs", ".pl", ".swift"})
IGNORED_SCRIPT_DIRS = frozenset({"__pycache__", "node_modules", "vendor", "tests"})
GENERIC_GIT_VERB_SKILLS = frozenset({"pull", "push"})
COMMENT_LINE_RE = re.compile(r"^\s*#")


def list_non_ignored_script_files(scripts_dir: Path, repo_root: Path | None) -> list[Path]:
    if not scripts_dir.is_dir():
        return []
    if repo_root is not None and (repo_root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files", "-co", "--exclude-standard", "--", str(scripts_dir)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                return [repo_root / rel for rel in proc.stdout.splitlines() if rel.strip()]
        except (OSError, subprocess.TimeoutExpired):
            pass
    out: list[Path] = []
    for p in sorted(scripts_dir.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(scripts_dir).parts
        if any(pt.startswith(".") or pt in IGNORED_SCRIPT_DIRS for pt in rel_parts):
            continue
        out.append(p)
    return out


def read_text_script(path: Path) -> str:
    if not path.is_file() or path.name.startswith(".") or path.suffix in (".pyc", ".pyo"):
        return ""
    if path.suffix.lower() not in SCRIPT_TEXT_EXTS:
        try:
            if path.stat().st_size > 256_000:
                return ""
            head = path.read_bytes()[:4096]
        except OSError:
            return ""
        if b"\x00" in head or not head.startswith(b"#!"):
            return ""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(line for line in raw.splitlines() if not COMMENT_LINE_RE.match(line))


def read_skill_texts(skill_dir: Path, repo_root: Path | None = None) -> str:
    parts: list[str] = []
    for p in sorted(skill_dir.rglob("*.md")):
        if not p.is_file() or p.name.startswith(".") or "tests" in p.parts:
            continue
        try:
            parts.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    for sp in list_non_ignored_script_files(skill_dir / "scripts", repo_root):
        txt = read_text_script(sp)
        if txt:
            parts.append(txt)
    return "\n".join(parts)


def build_reference_pattern(name: str) -> re.Pattern[str]:
    esc = re.escape(name)
    if name in GENERIC_GIT_VERB_SKILLS:
        return re.compile(
            rf"skills/{esc}(?![A-Za-z0-9_.-])"
            rf"|(?<![A-Za-z0-9_.:/-])[\$/]{esc}(?![A-Za-z0-9_./-])"
            rf"|`?{esc}`?\s*(?:スキル|skill\b)"
            rf"|`{esc}`\s*(?:を使う|で行う|へ委譲|に委譲)"
        )
    return re.compile(
        rf"skills/{esc}(?![A-Za-z0-9_.-])"
        rf"|(?<!git )(?<![A-Za-z0-9_./-]){esc}(?![A-Za-z0-9_.-])"
        rf"|(?<![A-Za-z0-9_.:/-])/{esc}(?![A-Za-z0-9_./-])"
    )


def collect_repo_config_sources(roots: list[Path]) -> list[tuple[str, str]]:
    """Collect (label, text) from repo-level instruction, rule, command, and hook files."""
    sources: list[tuple[str, str]] = []
    multi = len(roots) > 1
    for root in roots:
        resolved = root.resolve()
        prefix = f"{resolved.name}:" if multi else ""
        for doc_name in ("AGENTS.md", ".agents/AGENTS.md", "CLAUDE.md", "GEMINI.md"):
            p = resolved / doc_name
            if p.is_file():
                try:
                    sources.append((f"{prefix}{doc_name}", p.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    pass
        for sub, label_dir in (
            (".claude/rules", "rules"),
            (".claude/agent_docs", "agent_docs"),
            (".claude/commands", "commands"),
            (".claude/hooks", "hooks"),
        ):
            d = resolved / sub
            if not d.is_dir():
                continue
            for p in sorted(d.iterdir()):
                if not p.is_file() or p.name.startswith("."):
                    continue
                if label_dir != "hooks" and p.suffix != ".md":
                    continue
                try:
                    sources.append((f"{prefix}{label_dir}/{p.name}", p.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    continue
    return sources


def collect_cross_references(skills: list[dict[str, Any]], roots: list[Path]) -> None:
    """Find mentions of each skill name in own skills' Markdown/scripts and repo config/hook files."""
    patterns = {s["name"]: build_reference_pattern(s["name"]) for s in skills}
    texts_by_skill = [
        (s["name"], read_skill_texts(s["dir"], s["root"]))
        for s in skills
        if s["scope"] != "vendored"
    ]
    config_sources = collect_repo_config_sources(roots)

    for target in skills:
        tname = target["name"]
        pat = patterns[tname]
        refs: list[str] = []
        for src_name, content in texts_by_skill:
            if src_name != tname and pat.search(content):
                refs.append(src_name)
        for cfg_label, content in config_sources:
            if pat.search(content):
                refs.append(cfg_label)
        target["referenced_by"] = sorted(set(refs))


def fmt_ma(pair: dict[str, int]) -> str:
    m, a = pair["manual"], pair["auto"]
    return "-" if (m == 0 and a == 0) else f"{m}/{a}"


def fmt_lines(lines: int, ref_lines: int) -> str:
    return f"{lines}+{ref_lines}" if ref_lines else str(lines)


def fmt_log_summary(tool: str, meta: dict[str, Any]) -> str:
    span = f"{meta['oldest_date'] or '-'}..{meta['newest_date'] or '-'}"
    return f"{tool}={meta['log_files']} ({span})"


def order_skills(skills: list[dict[str, Any]], audit_queue: bool) -> list[dict[str, Any]]:
    """Sort by repo and name, or keep own skills only with the never- or longest-unaudited ones first."""
    if not audit_queue:
        return sorted(skills, key=lambda s: (s["repo"], s["name"]))
    own = [s for s in skills if s["scope"] == "own"]
    return sorted(own, key=lambda s: (s["last_audit"], s["last_updated"], s["repo"], s["name"]))


def format_markdown(
    skills: list[dict[str, Any]], logs_meta: dict[str, dict[str, Any]], audit_queue: bool = False
) -> str:
    own_skills = [s for s in skills if s["scope"] == "own"]
    vendored_count = len(skills) - len(own_skills)
    total_desc = sum(s["description_len"] for s in skills)
    own_desc = sum(s["description_len"] for s in own_skills)
    log_parts = ", ".join(fmt_log_summary(t, logs_meta[t]) for t in TOOLS)

    lines = [
        (
            f"Skills: {len(skills)} (own: {len(own_skills)}, vendored: {vendored_count}) | "
            f"Total description chars: {total_desc} (own: {own_desc})"
        ),
        f"Logs (M/A = Manual/Auto): {log_parts}",
        "",
        "| Repo | Skill | Scope | Desc | Lines | Claude | Codex | AGY | Manual | Auto | Total | DMI | Referenced By | Last Updated | Last Audit |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|---|",
    ]
    for s in order_skills(skills, audit_queue):
        total = s["manual_count"] + s["auto_count"]
        dmi = "yes" if s["disable_model_invocation"] else ""
        refs = ", ".join(s["referenced_by"]) if s["referenced_by"] else "-"
        bt = s["by_tool"]
        lines.append(
            f"| {s['repo']} | {s['name']} | {s['scope']} | {s['description_len']} | {fmt_lines(s['lines'], s['ref_lines'])} | "
            f"{fmt_ma(bt['claude'])} | {fmt_ma(bt['codex'])} | {fmt_ma(bt['antigravity'])} | "
            f"{s['manual_count']} | {s['auto_count']} | {total} | "
            f"{dmi} | {refs} | {s['last_updated']} | {s['last_audit'] or '-'} |"
        )
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inventory skills and usage counts across local coding agents.")
    parser.add_argument(
        "--root",
        action="append",
        dest="roots",
        help="Repository root containing .{claude,agents,gemini}/skills (repeatable; defaults to script repo + cwd)",
    )
    parser.add_argument(
        "--claude-projects-dir",
        default=str(Path.home() / ".claude" / "projects"),
        help="Directory holding Claude Code *.jsonl session logs",
    )
    parser.add_argument(
        "--codex-sessions-dir",
        default=str(Path.home() / ".codex" / "sessions"),
        help="Directory holding Codex rollout-*.jsonl(.zst) session logs",
    )
    parser.add_argument(
        "--antigravity-dir",
        action="append",
        default=None,
        help="Antigravity root dir(s) containing brain/ (repeatable; pass empty string to disable)",
    )
    parser.add_argument("--history-note", default=None, help="Audit history note to read dates from (default: auto-detect)")
    parser.add_argument(
        "--audit-queue",
        action="store_true",
        help="List own skills only, never- or longest-unaudited first",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    roots = [Path(r).expanduser().resolve() for r in args.roots] if args.roots else discover_default_roots()
    if not roots:
        print("error: no skill repository roots found", file=sys.stderr)
        return 1

    if args.antigravity_dir is None:
        agy_roots = default_antigravity_roots()
    else:
        agy_roots = [Path(r).expanduser() for r in args.antigravity_dir if r]

    skills = collect_skills(roots)
    known_names = {s["name"] for s in skills}
    note = Path(args.history_note).expanduser() if args.history_note else find_history_note(find_repo_root(Path.cwd()))
    skill_audits, _, _ = load_audit_dates(note)
    for s in skills:
        s["last_audit"] = skill_audits.get(s["dir_name"], "")

    c_man, c_auto, c_meta = count_claude_invocations(Path(args.claude_projects_dir).expanduser(), known_names)
    x_man, x_auto, x_meta = count_codex_invocations(Path(args.codex_sessions_dir).expanduser(), known_names)
    a_man, a_auto, a_meta = count_antigravity_invocations(agy_roots, known_names)
    logs_meta = {"claude": c_meta, "codex": x_meta, "antigravity": a_meta}

    for s in skills:
        name = s["name"]
        bt = {
            "claude": {"manual": c_man.get(name, 0), "auto": c_auto.get(name, 0)},
            "codex": {"manual": x_man.get(name, 0), "auto": x_auto.get(name, 0)},
            "antigravity": {"manual": a_man.get(name, 0), "auto": a_auto.get(name, 0)},
        }
        s["by_tool"] = bt
        s["manual_count"] = sum(bt[t]["manual"] for t in TOOLS)
        s["auto_count"] = sum(bt[t]["auto"] for t in TOOLS)

    collect_cross_references(skills, roots)

    if args.json:
        own_skills = [s for s in skills if s["scope"] == "own"]
        payload = {
            "total_skills": len(skills),
            "own_skills": len(own_skills),
            "vendored_skills": len(skills) - len(own_skills),
            "total_description_chars": sum(s["description_len"] for s in skills),
            "own_description_chars": sum(s["description_len"] for s in own_skills),
            "logs": logs_meta,
            "skills": [
                {
                    "repo": s["repo"],
                    "name": s["name"],
                    "scope": s["scope"],
                    "description_len": s["description_len"],
                    "lines": s["lines"],
                    "ref_lines": s["ref_lines"],
                    "disable_model_invocation": s["disable_model_invocation"],
                    "by_tool": s["by_tool"],
                    "manual_count": s["manual_count"],
                    "auto_count": s["auto_count"],
                    "total_count": s["manual_count"] + s["auto_count"],
                    "referenced_by": s["referenced_by"],
                    "last_updated": s["last_updated"],
                    "last_audit": s["last_audit"] or None,
                }
                for s in order_skills(skills, args.audit_queue)
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_markdown(skills, logs_meta, args.audit_queue))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
