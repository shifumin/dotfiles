#!/usr/bin/env python3
"""Scan agent config documents for changes and static contamination signals.

Usage:
  /usr/bin/env python3 -B -I scan_agent_config.py
      [--workspace DIR] [--extra-root DIR ...]
      [--since YYYY-MM-DD | --all]
      [--include-third-party] [--include-generated]
      [--history-note PATH] [--state-file PATH] [--mark-done] [--json]

Scans:
  - Global ~/.claude/, ~/.agents/, ~/.codex/, and ~/.gemini/ (if present): instructions, rules, output-styles, skills
  - Workspace (and repo roots under --extra-root): AGENTS.md, CLAUDE.md, GEMINI.md, REVIEW.md, CLAUDE.local.md
    across repo hierarchy, plus .{claude,agents,gemini}/{rules,agent_docs,skills,commands,output-styles}
  - Skill subdirectories: references/*.md (prose + change tracking) and scripts/* (change tracking)
  - ~/.claude/settings.json and <repo>/.claude/settings*.json for classifier-bypassing allow rules / local allow bloat
  - ~/.claude/projects/*/memory/ for index/contamination hints (delegates cleanup to audit-memory)
Skips generated files ("GENERATED FILE") unless --include-generated, and skips third-party / vendored
skills unless --include-third-party.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    classify_skill_origin,
    find_history_note,
    is_under,
    load_audit_dates,
    load_skill_lock_names,
    parse_frontmatter,
    strip_fences,
)

CACHE_DIR = Path.home() / ".cache" / "audit-agent-config"
DEFAULT_STATE_FILE = CACHE_DIR / "state.json"
LEGACY_STATE_FILE = CACHE_DIR / "last-audit.txt"
GLOBAL_SCOPE_KEY = "__global__"

INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
QUOTED_SPAN_RE = re.compile(r"「[^」\n]{1,40}」")

DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
DIARY_PHRASE_RE = re.compile(
    r"(実例あり|実績あり|実証済み|検証時|に発生|に指摘された|に修正済み|real failure|hit for real|verified empirically)",
    re.I,
)
STRONG_EMPHASIS_RE = re.compile(
    r"(激しく|突破不能|全滅|一発で|時間を溶かす|厳禁|絶対禁止|圧倒的|絶対(?!パス|URL|日付|時刻|値|上限|下限|参照|座標|評価))"
)
CLAUDE_TOOL_LEAK_RE = re.compile(r"\b(?:AskUserQuestion|WebFetch|TodoWrite)\b|(?<![A-Za-z0-9_-])(?:Read|Edit|Write)`? ?ツール")
SCRATCHPAD_LEAK_RE = re.compile(r"\bscratchpad\b|スクラッチパッド", re.I)
SLASH_ARG_RE = re.compile(r"\$[0-9](?![0-9])")
MEMORY_LINK_RE = re.compile(r"\]\(([^)#]+\.md)\)")
LOCAL_ALLOW_BLOAT_THRESHOLD = 15
RISKY_ALLOW_RE = re.compile(
    r"^(?:"
    r"(?:Bash|PowerShell|Edit|Write|NotebookEdit)(?:\(\*{1,2}\))?"
    r"|Bash\((?:git\s+(?:push|remote|stash|reset|clean|checkout|restore)\b"
    r"|rm\b|sudo\b|gh\s+(?:pr\s+merge|repo\s+delete)\b|npm\s+publish\b|gem\s+push\b)[^()]*\)"
    r"|mcp__[^()]+__(?:reply|send|post|delete|remove|publish|deploy)[^()]*"
    r")$"
)


@dataclass(frozen=True)
class Candidate:
    kind: str
    path: Path
    origin: str = "own"
    skill_dir: Path | None = None


def is_generated_file(text: str) -> bool:
    head = "\n".join(text.splitlines()[:8])
    return "GENERATED FILE" in head


def clean_prose_for_signals(body: str) -> str:
    """Drop inline code and 「」-quoted examples (trigger phrases, negative examples) to avoid false positives."""
    cleaned_lines: list[str] = []
    for line in body.splitlines():
        s = INLINE_CODE_RE.sub("", line)
        s = QUOTED_SPAN_RE.sub("", s)
        cleaned_lines.append(s)
    return "\n".join(cleaned_lines)


def count_tool_leaks(raw_body_no_fences: str) -> int:
    """Count tool-specific terms leaked into multi-agent files, allowing lines explicitly scoped to Claude Code."""
    hits = 0
    for raw_line in raw_body_no_fences.splitlines():
        if "Claude Code" in raw_line:
            continue
        cleaned = QUOTED_SPAN_RE.sub("", raw_line)
        hits += len(SCRATCHPAD_LEAK_RE.findall(cleaned))
        hits += len(CLAUDE_TOOL_LEAK_RE.findall(cleaned))
    return hits


class GitHelper:
    """Cache git root, remote slug, and path timestamps to minimize subprocess calls."""

    def __init__(self) -> None:
        self._dir_to_root: dict[Path, str | None] = {}
        self._root_to_slug: dict[str, str] = {}

    def repo_root(self, directory: Path) -> str | None:
        try:
            resolved_dir = directory.resolve()
        except OSError:
            resolved_dir = directory
        if resolved_dir in self._dir_to_root:
            return self._dir_to_root[resolved_dir]
        root: str | None = None
        if resolved_dir.is_dir():
            try:
                proc = subprocess.run(
                    ["git", "-C", str(resolved_dir), "rev-parse", "--show-toplevel"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    root = str(Path(proc.stdout.strip()).resolve())
            except (OSError, subprocess.TimeoutExpired):
                root = None
        self._dir_to_root[resolved_dir] = root
        return root

    def repo_slug(self, repo_root: str) -> str:
        if repo_root in self._root_to_slug:
            return self._root_to_slug[repo_root]
        slug = ""
        try:
            proc = subprocess.run(
                ["git", "-C", repo_root, "remote", "get-url", "origin"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                url = proc.stdout.strip().removesuffix(".git")
                m = re.search(r"[:/]([^/:]+/[^/:]+)$", url)
                slug = m.group(1) if m else url
        except (OSError, subprocess.TimeoutExpired):
            pass
        self._root_to_slug[repo_root] = slug
        return slug

    def latest_commit_ts(self, repo_root: str, target: Path) -> float | None:
        try:
            proc = subprocess.run(
                ["git", "-C", repo_root, "log", "-1", "--format=%ct", "--", str(target)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip().isdigit():
                return float(proc.stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    def info(self, path: Path) -> tuple[str | None, str, float | None]:
        root = self.repo_root(path.parent)
        if not root:
            return None, "", None
        return root, self.repo_slug(root), self.latest_commit_ts(root, path)

    def find_hierarchical_docs(self, repo_dir: Path) -> list[Path]:
        root = self.repo_root(repo_dir)
        if not root or Path(root) != repo_dir.resolve():
            return []
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-C",
                    root,
                    "ls-files",
                    "-co",
                    "--exclude-standard",
                    "--",
                    ":(glob)**/AGENTS.md",
                    ":(glob)**/CLAUDE.md",
                    ":(glob)**/GEMINI.md",
                    ":(glob)**/REVIEW.md",
                    ":(glob)**/CLAUDE.local.md",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                return [Path(root) / rel for rel in proc.stdout.splitlines() if rel.strip()]
        except (OSError, subprocess.TimeoutExpired):
            pass
        return []


    def list_non_ignored_files(self, repo_root: str, directory: Path) -> list[Path] | None:
        try:
            proc = subprocess.run(
                ["git", "-C", repo_root, "ls-files", "-co", "--exclude-standard", "--", str(directory)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                base = Path(repo_root)
                return [base / rel for rel in proc.stdout.splitlines() if rel.strip()]
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None


IGNORED_WALK_DIRS = frozenset({"__pycache__", "node_modules", "vendor"})


def latest_subtree_ts(directory: Path, git_helper: GitHelper, repo_root: str | None) -> float | None:
    """Return max(file mtimes, latest git commit) across non-ignored, non-cache files under directory."""
    if not directory.is_dir():
        return None
    ts_candidates: list[float] = []

    files: list[Path] | None = git_helper.list_non_ignored_files(repo_root, directory) if repo_root else None
    if files is None:
        files = []
        for p in directory.rglob("*"):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(directory).parts
            if any(pt.startswith(".") or pt in IGNORED_WALK_DIRS for pt in rel_parts):
                continue
            files.append(p)

    for p in files:
        if not p.is_file() or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo") or p.name.startswith("."):
            continue
        try:
            ts_candidates.append(p.stat().st_mtime)
        except OSError:
            continue
    if repo_root:
        commit_ts = git_helper.latest_commit_ts(repo_root, directory)
        if commit_ts is not None:
            ts_candidates.append(commit_ts)
    return max(ts_candidates) if ts_candidates else None


def collect_memory_hints(claude_home: Path) -> list[dict[str, Any]]:
    """Summarize memory directories that have index or prose signals for audit-memory."""
    projects_dir = claude_home / "projects"
    if not projects_dir.is_dir():
        return []
    hints: list[dict[str, Any]] = []
    for proj_dir in sorted(projects_dir.iterdir()):
        mem_dir = proj_dir / "memory"
        if not mem_dir.is_dir():
            continue
        signals = check_memory_dir(mem_dir)

        prose_flagged = 0
        for p in sorted(mem_dir.glob("*.md")):
            if p.name.startswith(".") or p.name == "MEMORY.md":
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            fm = parse_frontmatter(text)
            prose = clean_prose_for_signals(strip_fences(fm.body))
            if STRONG_EMPHASIS_RE.search(prose) or DIARY_PHRASE_RE.search(prose):
                prose_flagged += 1
        if prose_flagged:
            signals.append(f"prose_signals({prose_flagged}files)")

        if signals:
            hints.append({"mem_dir": str(mem_dir.resolve()), "signals": signals})
    return hints


def check_memory_dir(mem_dir: Path) -> list[str]:
    """Return index-level signals (limits, broken links, orphan files) for a memory directory."""
    idx_file = mem_dir / "MEMORY.md"
    if not idx_file.is_file():
        return []

    md_files = [p for p in sorted(mem_dir.glob("*.md")) if not p.name.startswith(".")]
    idx_text = idx_file.read_text(encoding="utf-8", errors="replace")
    idx_lines = len(idx_text.splitlines())
    idx_bytes = idx_file.stat().st_size

    signals: list[str] = []
    if idx_lines > 180 or idx_bytes > 20480:
        signals.append(f"memory_index_near_limit({idx_lines}L/{idx_bytes}B)")

    linked = {Path(m).name for m in MEMORY_LINK_RE.findall(idx_text)}
    actual = {p.name for p in md_files if p.name != "MEMORY.md"}
    missing = sorted(linked - actual)
    orphans = sorted(actual - linked)
    if missing:
        signals.append(f"broken_links({','.join(missing[:3])})")
    if orphans:
        signals.append(f"orphan_files({','.join(orphans[:3])})")
    return signals


def check_settings_file(settings_path: Path, is_local: bool = False) -> list[str]:
    """Inspect a Claude Code settings JSON file for classifier-bypassing allow rules without reading secrets."""
    if not settings_path.is_file():
        return []
    try:
        obj = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return ["invalid_json"]
    if not isinstance(obj, dict):
        return ["invalid_json"]

    signals: list[str] = []
    perms = obj.get("permissions")
    allow = perms.get("allow") if isinstance(perms, dict) else None
    if isinstance(allow, list):
        str_rules = [r.strip() for r in allow if isinstance(r, str) and r.strip()]
        risky = [r for r in str_rules if RISKY_ALLOW_RE.search(r)]
        if risky:
            signals.append(f"risky_allow({','.join(risky[:3])})")
        if is_local and len(str_rules) > LOCAL_ALLOW_BLOAT_THRESHOLD:
            signals.append(f"local_allow_bloat({len(str_rules)}rules)")
    return signals


def collect_settings_hints(
    claude_home: Path,
    workspace: Path | None,
    extra_roots: list[Path],
    git_helper: GitHelper,
) -> list[dict[str, Any]]:
    """Collect permission hygiene hints across user and scanned repository .claude/settings*.json files."""
    targets: list[tuple[Path, bool]] = [(claude_home / "settings.json", False)]
    repo_dirs: list[Path] = []
    if workspace is not None and workspace.is_dir():
        ws_root = git_helper.repo_root(workspace)
        repo_dirs.append(Path(ws_root) if ws_root else workspace)
    for root in extra_roots:
        repo_dirs.extend(discover_repo_roots(root))
    for rdir in repo_dirs:
        targets.append((rdir / ".claude" / "settings.json", False))
        targets.append((rdir / ".claude" / "settings.local.json", True))

    seen: set[Path] = set()
    hints: list[dict[str, Any]] = []
    for raw_path, is_local in targets:
        if not raw_path.is_file():
            continue
        try:
            real = raw_path.resolve()
        except OSError:
            continue
        if real in seen:
            continue
        seen.add(real)
        signals = check_settings_file(real, is_local=is_local)
        if signals:
            hints.append({"settings_file": str(real), "signals": signals})
    return hints


def discover_repo_roots(root: Path, max_depth: int = 3) -> list[Path]:
    """Find git repo roots (or context-bearing dirs) up to max_depth without walking inside repos."""
    roots: list[Path] = []

    def walk(cur: Path, depth: int) -> None:
        if not cur.is_dir():
            return
        if (
            (cur / ".git").exists()
            or (cur / "AGENTS.md").is_file()
            or (cur / "CLAUDE.md").is_file()
            or (cur / "GEMINI.md").is_file()
            or (cur / ".claude").is_dir()
            or (cur / ".agents").is_dir()
            or (cur / ".gemini").is_dir()
        ):
            roots.append(cur)
            return
        if depth >= max_depth:
            return
        for child in sorted(cur.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and child.name not in ("node_modules", "vendor"):
                walk(child, depth + 1)

    walk(root, 0)
    return roots


def collect_candidates(
    workspace: Path | None,
    extra_roots: list[Path],
    claude_home: Path,
    agents_home: Path,
    gemini_home: Path,
    git_helper: GitHelper,
    include_third_party: bool = False,
    codex_home: Path | None = None,
) -> tuple[list[Candidate], set[Path], set[str]]:
    """Return (candidates, skipped_third_party_dirs, covered_scope_keys)."""
    found: list[Candidate] = []
    seen_files: set[Path] = set()
    skipped_third_party: set[Path] = set()
    covered_scopes: set[str] = set()
    lock_names = load_skill_lock_names(agents_home)

    def add_file(kind: str, p: Path, origin: str = "own", skill_dir: Path | None = None) -> None:
        if not p.is_file():
            return
        try:
            real = p.resolve()
        except OSError:
            return
        if real in seen_files:
            return
        seen_files.add(real)
        found.append(Candidate(kind=kind, path=real, origin=origin, skill_dir=skill_dir))

    def add_skill_dir(d: Path, commands_dir: Path | None = None) -> None:
        if d.name.startswith(".") or not d.is_dir():
            return
        # Skip sync-skills.sh auto-generated wrappers when the source .claude/commands/<c>.md exists.
        if d.name.startswith("source-command-") and commands_dir is not None:
            cmd_name = d.name.removeprefix("source-command-")
            if (commands_dir / f"{cmd_name}.md").is_file():
                return
        skill_md = d / "SKILL.md"
        if not skill_md.is_file():
            return
        try:
            real_dir = d.resolve()
        except OSError:
            return
        origin = classify_skill_origin(d, claude_home, agents_home, lock_names, extra_homes=(gemini_home, codex_home))
        if origin in ("vendored", "third-party") and not include_third_party:
            skipped_third_party.add(real_dir)
            return
        add_file("skill", skill_md, origin=origin, skill_dir=real_dir)
        refs_dir = real_dir / "references"
        if refs_dir.is_dir():
            for ref_md in sorted(refs_dir.rglob("*.md")):
                if not ref_md.name.startswith("."):
                    add_file("skill-ref", ref_md, origin=origin, skill_dir=real_dir)

    def collect_repo_context(repo_dir: Path) -> None:
        if not repo_dir.is_dir():
            return
        resolved_repo = repo_dir.resolve()
        root = git_helper.repo_root(resolved_repo)
        covered_scopes.add(root if root else str(resolved_repo))

        add_file("rule", resolved_repo / "AGENTS.md")
        add_file("rule", resolved_repo / "CLAUDE.md")
        add_file("rule", resolved_repo / "GEMINI.md")
        add_file("rule", resolved_repo / "REVIEW.md")
        add_file("local-rule", resolved_repo / "CLAUDE.local.md")

        for doc in git_helper.find_hierarchical_docs(resolved_repo):
            doc_kind = "local-rule" if doc.name == "CLAUDE.local.md" else "rule"
            add_file(doc_kind, doc)

        commands_dir = resolved_repo / ".claude" / "commands"
        for cfg_name in (".claude", ".agents", ".gemini"):
            cfg = resolved_repo / cfg_name
            if not cfg.is_dir():
                continue
            add_file("rule", cfg / "CLAUDE.md")
            add_file("rule", cfg / "GEMINI.md")
            for sub, kind in (
                ("rules", "rule"),
                ("agent_docs", "agent-doc"),
                ("commands", "command"),
                ("output-styles", "output-style"),
            ):
                sub_dir = cfg / sub
                if sub_dir.is_dir():
                    for p in sorted(sub_dir.glob("*.md")):
                        if not p.name.startswith("."):
                            add_file(kind, p)
            skills_dir = cfg / "skills"
            if skills_dir.is_dir():
                for d in sorted(skills_dir.iterdir()):
                    add_skill_dir(d, commands_dir=commands_dir)

    # 1. Global ~/.claude, ~/.agents, ~/.codex, and ~/.gemini
    global_repos: list[Path] = []
    home_configs = [claude_home, agents_home, gemini_home]
    if codex_home is not None:
        home_configs.append(codex_home)
    for home_cfg in home_configs:
        if not home_cfg.is_dir():
            continue
        covered_scopes.add(GLOBAL_SCOPE_KEY)
        if home_cfg != agents_home:
            for doc_name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                doc_p = home_cfg / doc_name
                add_file("rule", doc_p)
                if doc_p.is_symlink() and doc_p.is_file():
                    target_root = git_helper.repo_root(doc_p.resolve().parent)
                    if target_root and Path(target_root) not in global_repos:
                        global_repos.append(Path(target_root))
            for sub, kind in (("rules", "rule"), ("output-styles", "output-style")):
                sub_dir = home_cfg / sub
                if sub_dir.is_dir():
                    for p in sorted(sub_dir.glob("*.md")):
                        if not p.name.startswith("."):
                            add_file(kind, p)
        skills_dir = home_cfg / "skills"
        if skills_dir.is_dir():
            for d in sorted(skills_dir.iterdir()):
                add_skill_dir(d)

    for grepo in global_repos:
        collect_repo_context(grepo)

    # 2. Workspace and extra roots
    if workspace is not None and workspace.is_dir():
        ws_root = git_helper.repo_root(workspace)
        collect_repo_context(Path(ws_root) if ws_root else workspace)
    for root in extra_roots:
        for repo_dir in discover_repo_roots(root):
            collect_repo_context(repo_dir)

    for cand in found:
        c_root = git_helper.repo_root(cand.path.parent)
        if c_root:
            covered_scopes.add(c_root)

    return found, skipped_third_party, covered_scopes


def scope_key_for_path(
    path: Path,
    git_helper: GitHelper,
    non_git_roots: list[Path],
) -> str:
    root = git_helper.repo_root(path.parent)
    if root:
        return root
    for r in non_git_roots:
        if is_under(path, r):
            return str(r)
    return GLOBAL_SCOPE_KEY


def parse_iso_ts(raw: str) -> float | None:
    try:
        return dt.datetime.fromisoformat(raw.strip()).timestamp()
    except ValueError:
        return None


def load_state_data(state_file: Path, allow_legacy_fallback: bool) -> dict[str, Any]:
    """Load per-root audit state JSON (with transparent fallback from plain-text timestamp)."""
    target = state_file
    if not target.is_file() and allow_legacy_fallback and LEGACY_STATE_FILE.is_file():
        target = LEGACY_STATE_FILE
    if not target.is_file():
        return {"roots": {}, "default_since": None}

    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return {"roots": {}, "default_since": None}

    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                roots_raw = obj.get("roots")
                roots = {str(k): str(v) for k, v in roots_raw.items()} if isinstance(roots_raw, dict) else {}
                default_since = obj.get("default_since")
                return {
                    "roots": roots,
                    "default_since": str(default_since) if isinstance(default_since, str) else None,
                }
        except json.JSONDecodeError:
            print(f"WARN: invalid JSON in {target}; scanning all", file=sys.stderr)
            return {"roots": {}, "default_since": None}

    if parse_iso_ts(raw) is not None:
        return {"roots": {}, "default_since": raw}

    print(f"WARN: invalid timestamp in {target}: {raw!r}; scanning all", file=sys.stderr)
    return {"roots": {}, "default_since": None}


def resolve_since_resolver(
    since_arg: str | None,
    show_all: bool,
    state_data: dict[str, Any],
) -> tuple[Any, str]:
    """Return (fn(scope_key) -> float | None, mode_label)."""
    if show_all:
        return (lambda _scope: None), "all"
    if since_arg:
        ts = parse_iso_ts(since_arg)
        if ts is None:
            sys.exit(f"Error: invalid --since format (expected YYYY-MM-DD or ISO8601): {since_arg}")
        return (lambda _scope: ts), f"since:{since_arg}"

    roots: dict[str, str] = state_data.get("roots", {})
    default_since: str | None = state_data.get("default_since")
    if not roots and not default_since:
        return (lambda _scope: None), "first-run(all)"

    def resolver(scope_key: str) -> float | None:
        raw = roots.get(scope_key, default_since)
        return parse_iso_ts(raw) if raw else None

    if roots:
        latest = max(roots.values())
        return resolver, f"per-root(roots={len(roots)},latest={latest})"
    return resolver, f"last-audit:{default_since}"


def latest_audit_ts(
    cand: Candidate,
    scope_key: str,
    stored_ts: float | None,
    skill_audits: dict[str, str],
    repo_audits: dict[str, str],
    file_audits: dict[tuple[str, str], str] | None = None,
) -> float | None:
    """Latest of the stored baseline and the history note's dates, each of which covers its whole day."""
    repo_name = Path(scope_key).name
    days = [repo_audits.get(repo_name, "")]
    if cand.skill_dir is not None:
        days.append(skill_audits.get(cand.skill_dir.name, ""))
    if file_audits and scope_key != GLOBAL_SCOPE_KEY:
        try:
            rel = cand.path.relative_to(scope_key).as_posix()
            days.append(file_audits.get((repo_name, rel), ""))
        except ValueError:
            pass
    stamps = [ts + 86400 for d in days if (ts := parse_iso_ts(d)) is not None]
    if stored_ts is not None:
        stamps.append(stored_ts)
    return max(stamps, default=None)


def analyze_file(
    cand: Candidate,
    since_ts: float | None,
    git_helper: GitHelper,
    include_generated: bool = False,
) -> dict[str, Any] | None:
    path = cand.path
    kind = cand.kind
    text = path.read_text(encoding="utf-8", errors="replace")
    generated = is_generated_file(text)
    if generated and not include_generated:
        return None

    lines = text.splitlines()
    size_bytes = path.stat().st_size
    mtime = path.stat().st_mtime

    repo_root, repo_slug, commit_ts = git_helper.info(path)
    doc_ts = max(mtime, commit_ts) if commit_ts is not None else mtime
    doc_changed = True if since_ts is None else (doc_ts > since_ts)

    scripts_changed = False
    effective_ts = doc_ts
    if kind == "skill" and cand.skill_dir is not None:
        scripts_ts = latest_subtree_ts(cand.skill_dir / "scripts", git_helper, repo_root)
        if scripts_ts is not None:
            effective_ts = max(effective_ts, scripts_ts)
            if since_ts is not None and scripts_ts > since_ts:
                scripts_changed = True

    changed = doc_changed or scripts_changed
    change_detail = "CHANGED"
    if since_ts is not None and scripts_changed and not doc_changed:
        change_detail = "CHANGED(scripts)"
    elif since_ts is not None and scripts_changed and doc_changed:
        change_detail = "CHANGED(doc+scripts)"

    signals: list[str] = []
    if not generated:
        fm = parse_frontmatter(text)
        body_no_fences = strip_fences(fm.body)
        prose = clean_prose_for_signals(body_no_fences)

        date_hits = DATE_RE.findall(prose)
        diary_hits = DIARY_PHRASE_RE.findall(prose)
        if len(date_hits) >= 2 or diary_hits:
            signals.append(f"date_diary(dates={len(date_hits)},phrases={len(diary_hits)})")

        emph_hits = STRONG_EMPHASIS_RE.findall(prose)
        if emph_hits:
            uniq = sorted(set(emph_hits))[:3]
            signals.append(f"strong_emphasis({','.join(uniq)})")

        is_claude_only = (
            kind == "local-rule"
            or path.name == "CLAUDE.md"
            or (path.parent.name == "rules" and path.parent.parent.name == ".claude")
        )
        if not is_claude_only:
            leak_count = count_tool_leaks(body_no_fences)
            if leak_count:
                signals.append(f"tool_leak({leak_count})")

        if kind == "skill":
            if not fm.has_frontmatter:
                signals.append("frontmatter_error(missing_frontmatter)")
            else:
                if fm.syntax_errors:
                    signals.append(f"frontmatter_error({','.join(fm.syntax_errors[:3])})")
                skill_name = fm.fields.get("name", "").strip()
                dir_name = path.parent.name
                if not skill_name or skill_name != dir_name:
                    signals.append(f"bad_name({skill_name or 'missing'}!={dir_name})")
                desc = fm.fields.get("description", "").strip()
                is_multi = "description" in fm.multiline_keys
                if not desc:
                    signals.append("missing_description")
                elif len(desc) > 240:
                    signals.append(f"long_description({len(desc)}ch{'/multiline' if is_multi else ''})")
                elif is_multi:
                    signals.append(f"multiline_description({len(desc)}ch)")

        if kind in ("skill", "command") and cand.origin == "own":
            slash_hits = SLASH_ARG_RE.findall(fm.body)
            if slash_hits:
                uniq_args = sorted(set(slash_hits))[:3]
                signals.append(f"slash_arg_expansion({','.join(uniq_args)})")

        if kind in ("rule", "output-style") and (len(lines) > 250 or size_bytes > 12288):
            signals.append(f"large_always_on({len(lines)}L/{size_bytes}B)")

    return {
        "kind": kind,
        "origin": cand.origin,
        "generated": generated,
        "path": str(path),
        "repo": repo_slug,
        "lines": len(lines),
        "bytes": size_bytes,
        "mtime": dt.datetime.fromtimestamp(effective_ts).strftime("%Y-%m-%dT%H:%M"),
        "changed": changed,
        "change_label": change_detail if changed else "",
        "signals": signals,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan agent config files for changes and contamination signals.")
    parser.add_argument("--workspace", default=".", help="Primary workspace directory to scan (default: .)")
    parser.add_argument("--extra-root", action="append", default=[], help="Additional root directory to scan (repeatable)")
    parser.add_argument("--claude-home", default=str(Path.home() / ".claude"), help="Override ~/.claude directory")
    parser.add_argument("--agents-home", default=str(Path.home() / ".agents"), help="Override ~/.agents directory")
    parser.add_argument("--codex-home", default=str(Path.home() / ".codex"), help="Override ~/.codex directory")
    parser.add_argument("--gemini-home", default=str(Path.home() / ".gemini"), help="Override ~/.gemini directory")
    parser.add_argument("--no-memory", action="store_true", help="Skip ~/.claude/projects/*/memory/")
    parser.add_argument("--no-settings", action="store_true", help="Skip .claude/settings*.json permission checks")
    parser.add_argument(
        "--include-third-party",
        action="store_true",
        help="Include non-git third-party skills and vendored skills (skipped by default)",
    )
    parser.add_argument(
        "--include-generated",
        action="store_true",
        help="Include files marked GENERATED FILE (useful for full inventory)",
    )
    parser.add_argument("--since", default=None, help="Only flag changes after YYYY-MM-DD (or ISO8601)")
    parser.add_argument("--all", action="store_true", help="Include unchanged and unflagged files in output")
    parser.add_argument("--history-note", default=None, help="Audit history note to read dates from (default: auto-detect)")
    parser.add_argument("--state-file", default=str(DEFAULT_STATE_FILE), help="Path storing per-root audit timestamps")
    parser.add_argument("--mark-done", action="store_true", help="Record current timestamp for scanned roots and exit")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args(argv)

    state_file = Path(args.state_file).expanduser()
    allow_legacy = args.state_file == str(DEFAULT_STATE_FILE)

    claude_home = Path(args.claude_home).expanduser()
    agents_home = Path(args.agents_home).expanduser()
    codex_home = Path(args.codex_home).expanduser()
    gemini_home = Path(args.gemini_home).expanduser()
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else None
    extra_roots = [Path(r).expanduser().resolve() for r in args.extra_root if r]

    git_helper = GitHelper()
    candidates, skipped_tp, covered_scopes = collect_candidates(
        workspace=workspace,
        extra_roots=extra_roots,
        claude_home=claude_home,
        agents_home=agents_home,
        gemini_home=gemini_home,
        git_helper=git_helper,
        include_third_party=args.include_third_party,
        codex_home=codex_home,
    )

    state_data = load_state_data(state_file, allow_legacy_fallback=allow_legacy)
    if args.mark_done:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        now_s = dt.datetime.now().isoformat(timespec="milliseconds")
        roots_map: dict[str, str] = dict(state_data.get("roots", {}))
        targets = sorted(covered_scopes) if covered_scopes else [GLOBAL_SCOPE_KEY]
        for sc in targets:
            roots_map[sc] = now_s
        payload: dict[str, Any] = {"roots": dict(sorted(roots_map.items()))}
        if state_data.get("default_since"):
            payload["default_since"] = state_data["default_since"]
        state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"MARKED_DONE: {now_s} scopes={len(targets)} ({state_file})")
        return 0

    since_for_scope, mode_label = resolve_since_resolver(args.since, args.all, state_data)
    skill_audits: dict[str, str] = {}
    repo_audits: dict[str, str] = {}
    file_audits: dict[tuple[str, str], str] = {}
    if not args.since and not args.all:
        note = Path(args.history_note).expanduser() if args.history_note else find_history_note(workspace)
        skill_audits, repo_audits, file_audits = load_audit_dates(note)
        all_dates = [*skill_audits.values(), *repo_audits.values(), *file_audits.values()]
        if all_dates:
            mode_label += f",history-note:{max(all_dates)}"
    non_git_roots = [r for r in ([workspace] if workspace else []) + extra_roots if r.is_dir() and not git_helper.repo_root(r)]
    memory_hints = [] if args.no_memory else collect_memory_hints(claude_home)
    settings_hints = (
        []
        if args.no_settings
        else collect_settings_hints(
            claude_home=claude_home,
            workspace=workspace,
            extra_roots=extra_roots,
            git_helper=git_helper,
        )
    )

    results = []
    for cand in candidates:
        scope_key = scope_key_for_path(cand.path, git_helper, non_git_roots)
        res = analyze_file(
            cand,
            since_ts=latest_audit_ts(
                cand, scope_key, since_for_scope(scope_key), skill_audits, repo_audits, file_audits
            ),
            git_helper=git_helper,
            include_generated=args.include_generated,
        )
        if res is not None:
            results.append(res)

    changed_count = sum(1 for r in results if r["changed"])
    flagged_count = sum(1 for r in results if r["signals"])
    shown = results if args.all else [r for r in results if r["changed"] or r["signals"]]

    if args.json:
        print(
            json.dumps(
                {
                    "mode": mode_label,
                    "scanned": len(results),
                    "changed": changed_count,
                    "flagged": flagged_count,
                    "skipped_third_party": len(skipped_tp),
                    "items": shown,
                    "memory_hints": memory_hints,
                    "settings_hints": settings_hints,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(
        f"SUMMARY: mode={mode_label} scanned={len(results)} changed={changed_count} "
        f"flagged={flagged_count} skipped_third_party={len(skipped_tp)} "
        f"memory_hints={len(memory_hints)} settings_hints={len(settings_hints)}"
    )
    if not shown:
        print("CLEAN: 対象に新規変更・汚染シグナルはありません")
    else:
        for r in shown:
            flags = []
            if r["changed"]:
                flags.append(r["change_label"] or "CHANGED")
            flags.extend(r["signals"])
            repo_part = f" repo={r['repo']}" if r["repo"] else ""
            flag_str = " | ".join(flags) if flags else "-"
            tag = r["kind"]
            if r["generated"]:
                tag = f"{tag}:generated"
            elif r["origin"] != "own":
                tag = f"{tag}:{r['origin']}"
            print(f"[{tag}] {r['path']} ({r['lines']}L/{r['bytes']}B{repo_part}) :: {flag_str}")

    for hint in memory_hints:
        print(f"MEMORY_HINT: {hint['mem_dir']} :: {' | '.join(hint['signals'])} (run audit-memory)")
    for shint in settings_hints:
        print(f"SETTINGS_HINT: {shint['settings_file']} :: {' | '.join(shint['signals'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
