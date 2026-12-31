#!/usr/bin/env python3
"""Public repository privacy, business-info, and secret scanner.

Scans working tree (tracked + non-ignored untracked files) and Git history
(commits, diffs, messages, author/committer metadata, and deleted sensitive
paths across all branches and tags) without external Python dependencies.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_ALLOWLIST = Path.home() / ".config" / "public-audit-allowlist.txt"

# Lockfiles / minified bundles where generic high-entropy checks produce noise.
ENTROPY_SKIP_BASENAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "Gemfile.lock",
    "Cargo.lock",
    "poetry.lock",
    "composer.lock",
    "Podfile.lock",
    "go.sum",
    "flake.lock",
}
ENTROPY_SKIP_SUFFIXES = (".min.js", ".min.css", ".map", ".svg", ".woff", ".woff2")

# Clearly sensitive filenames (excluding safe template suffixes).
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist", ".schema")
SENSITIVE_FILENAMES = {
    ".env",
    ".netrc",
    ".pypirc",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "credentials.json",
    "token.json",
    "secrets.yml",
    "secrets.yaml",
    "secrets.json",
    "master.key",
    "cookies.txt",
}
SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ovpn"}
SUSPICIOUS_HISTORY_EXTENSIONS = {".sqlite", ".sqlite3", ".dump", ".bak", ".orig"}
JUNK_FILENAMES = {".DS_Store", "Thumbs.db"}

# Regex patterns (split literal markers where needed to avoid self-matching).
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN "
    r"(?:RSA |DSA |EC |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"
)

TOKEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("GitHub token", re.compile(r"\b(?:gh" r"[pousr]_[A-Za-z0-9]{20,}|github_" r"pat_[A-Za-z0-9_]{22,})\b")),
    ("AWS access key ID", re.compile(r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA)[A-Z0-9]{16}\b")),
    ("Slack token", re.compile(r"\bxox" r"[abprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9_-])")),
    (
        "Slack webhook URL",
        re.compile(r"https://hooks\.slack\.com/services/T[A-Z0-9]{6,}/B[A-Z0-9]{6,}/[A-Za-z0-9]{16,}"),
    ),
    ("Anthropic API key", re.compile(r"\bsk-" r"ant-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("OpenAI / generic sk- key", re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}(?![A-Za-z0-9_-])")),
    ("xAI API key", re.compile(r"\bxai-[A-Za-z0-9]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])")),
    ("Stripe live key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{24,}\b")),
    ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("PyPI token", re.compile(r"\bpypi-[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_-])")),
    ("CircleCI PAT", re.compile(r"\bCCIPAT_[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])")),
    ("SendGrid API key", re.compile(r"\bSG\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("Discord webhook URL", re.compile(r"https://discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]{20,}")),
    ("JWT token", re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}(?![A-Za-z0-9_-])")),
]

AUTH_URL_RE = re.compile(r"https?://([^\s:/@\"'`<>]{2,}):([^\s/@\"'`<>]{6,})@([A-Za-z0-9._-]+)")
GENERIC_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(?:api[_-]?key|api[_-]?secret|access[_-]?token|auth[_-]?token|secret[_-]?key|client[_-]?secret|private[_-]?key|password|passwd|db_pass(?:word)?)\b"
    r"[\"']?\s*[:=]\s*[\"']([^\"'\s]{12,})[\"']"
)

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SAFE_EMAIL_DOMAINS = {
    "users.noreply.github.com",
    "anthropic.com",
}
RESERVED_EXAMPLE_TLDS = (".example", ".test", ".invalid", ".localhost")
RESERVED_EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net")
PUBLIC_GIT_SSH_HOSTS = {
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "ssh.dev.azure.com",
    "codeberg.org",
    "sr.ht",
    "git.sr.ht",
}
SAFE_EMAIL_LOCAL_PREFIXES = ("noreply", "no-reply", "donotreply", "do-not-reply", "bot", "dependabot", "renovate")
NOREPLY_LOCAL_TOKENS = ("noreply", "no-reply", "donotreply", "do-not-reply")

PRIVATE_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)
INTERNAL_URL_RE = re.compile(
    r"https?://(?:[A-Za-z0-9-]+\.)*(?:internal|corp|intranet|localdomain)(?::\d+)?(?:/[^\s\"'`<>]*)?|"
    r"https?://[A-Za-z0-9-]+\.slack\.com/archives/[A-Z0-9]+|"
    r"https?://[A-Za-z0-9-]+\.atlassian\.net/(?:browse|wiki)/[^\s\"'`<>]+",
    re.IGNORECASE,
)

# Local absolute paths containing a username segment.
LOCAL_PATH_RE = re.compile(
    r"(?:/Users/([A-Za-z0-9._-]+)(?=/|\b)|/home/([A-Za-z0-9._-]+)(?=/|\b)|[A-Za-z]:\\Users\\([A-Za-z0-9._-]+)(?=\\|\b))"
)
GENERIC_USERNAMES = {
    "user",
    "username",
    "yourname",
    "your-name",
    "your_name",
    "alice",
    "bob",
    "example",
    "foo",
    "bar",
    "admin",
    "runner",
    "ubuntu",
    "vscode",
    "node",
    "app",
    "me",
    "name",
    "test",
    "shared",
    "x",
}

PLACEHOLDER_WORDS = (
    "example",
    "sample",
    "dummy",
    "placeholder",
    "changeme",
    "your_",
    "your-",
    "replace",
    "xxxxxx",
    "******",
    "test_",
    "fake_",
    "mock_",
    "redacted",
    "todo",
)

JP_PHONE_RE = re.compile(r"(?<!\d)0(?:70|80|90)-\d{4}-\d{4}(?!\d)")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
COMBINED_HUNK_RE = re.compile(r"^(@{2,})\s+.*?\+(\d+)(?:,\d+)?\s+\1")

SEVERITY_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


@dataclass(frozen=True)
class Finding:
    severity: str
    category: str
    scope: str  # "worktree" | "history" | "metadata" | "staged" | "pre-push"
    location: str
    masked_value: str
    detail: str
    commit: str = ""
    reachability: str = ""


class Allowlist:
    def __init__(
        self,
        literals: list[str],
        regexes: list[re.Pattern[str]],
        path_globs: list[str],
        status: str = "not configured",
    ) -> None:
        self.literals = [s.lower() for s in literals]
        self.regexes = regexes
        self.path_globs = path_globs
        self.status = status

    @classmethod
    def load(cls, path: Path, repo_id: str = "") -> "Allowlist":
        literals: list[str] = []
        regexes: list[re.Pattern[str]] = []
        path_globs: list[str] = []
        try:
            raw_text = path.read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, IsADirectoryError):
            return cls(literals, regexes, path_globs, status="not configured")
        except OSError as exc:
            return cls(literals, regexes, path_globs, status=f"unreadable ({type(exc).__name__})")
        repo_low = repo_id.strip().lower()
        for raw in raw_text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("repo:"):
                scope_part, _, rest = line.partition(" ")
                repo_pat = scope_part[5:].strip().lower()
                line = rest.strip()
                if not line or not repo_low or not fnmatch.fnmatch(repo_low, repo_pat):
                    continue
            if line.startswith("re:"):
                try:
                    regexes.append(re.compile(line[3:].strip()))
                except re.error:
                    pass
            elif line.startswith("path:"):
                path_globs.append(line[5:].strip())
            else:
                literals.append(line)
        return cls(literals, regexes, path_globs, status="loaded")

    def matches_path(self, rel_path: str) -> bool:
        return any(fnmatch.fnmatch(rel_path, g) for g in self.path_globs)

    def matches_value(self, value: str, line_text: str = "") -> bool:
        v_low = value.lower()
        l_low = line_text.lower()
        for lit in self.literals:
            if lit in v_low or (line_text and lit in l_low):
                return True
        for rx in self.regexes:
            if rx.search(value) or (line_text and rx.search(line_text)):
                return True
        return False


def run_git(repo: Path, args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def mask_value(value: str) -> str:
    s = value.strip()
    if not s:
        return "****"
    if "@" in s and not s.startswith("http") and " " not in s:
        local, _, domain = s.partition("@")
        m_local = (local[:2] + "****") if len(local) > 2 else "****"
        parts = domain.split(".")
        if len(parts) >= 2:
            m_dom = (parts[0][:2] + "****." + parts[-1]) if len(parts[0]) > 2 else ("****." + parts[-1])
        else:
            m_dom = "****"
        return f"{m_local}@{m_dom}"
    n = len(s)
    if n <= 4:
        return "****"
    if n <= 10:
        return f"{s[:2]}****{s[-1:]}"
    return f"{s[:4]}****{s[-4:]}"


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    length = len(s)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def is_reserved_domain(host: str) -> bool:
    low = host.lower().strip(".")
    if not low:
        return False
    if low in ("localhost", "example", "test", "invalid") or low in RESERVED_EXAMPLE_DOMAINS:
        return True
    if low.endswith(RESERVED_EXAMPLE_TLDS):
        return True
    if any(low.endswith("." + d) for d in RESERVED_EXAMPLE_DOMAINS):
        return True
    return False


def is_placeholder(value: str) -> bool:
    low = value.lower()
    if any(w in low for w in PLACEHOLDER_WORDS):
        return True
    if value.startswith(("$", "${", "<", "{{", "%")):
        return True
    if (len(low) >= 2 and len(set(low)) == 1) or (len(low) >= 8 and len(set(low)) <= 3):
        return True
    return False


def is_safe_email(email: str) -> bool:
    low = email.lower()
    local, _, domain = low.partition("@")
    if is_reserved_domain(domain) or domain in SAFE_EMAIL_DOMAINS or domain.endswith(".noreply.github.com"):
        return True
    if local == "git" and domain in PUBLIC_GIT_SSH_HOSTS:
        return True
    if any(
        local == p
        or local.startswith((p + "+", p + "-", p + ".", p + "_"))
        or local.endswith("[bot]")
        for p in SAFE_EMAIL_LOCAL_PREFIXES
    ):
        return True
    if any(local.endswith(sep + tok) for tok in NOREPLY_LOCAL_TOKENS for sep in ("-", "_", ".", "+")):
        return True
    if is_placeholder(local):
        return True
    return False


def is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample


GITHUB_SLUG_RE = re.compile(r"github\.com[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$")
ZERO_OID_RE = re.compile(r"^0+$")


def should_skip_entropy(path: str) -> bool:
    norm = path.replace("\\", "/")
    name = os.path.basename(norm)
    if name in ENTROPY_SKIP_BASENAMES or name.endswith(ENTROPY_SKIP_SUFFIXES):
        return True
    if "/.obsidian/plugins/" in f"/{norm}" and name == "main.js":
        return True
    return False


def extract_github_slug(url: str) -> str:
    m = GITHUB_SLUG_RE.search((url or "").strip())
    return m.group(1) if m else ""


def extract_public_handles(repo: Path) -> set[str]:
    handles: set[str] = set()
    res = run_git(repo, ["remote", "-v"])
    for line in res.stdout.splitlines():
        m = re.search(r"github\.com[:/]([A-Za-z0-9._-]+)/[A-Za-z0-9._-]+", line)
        if m:
            handles.add(m.group(1).lower())
    return handles


def resolve_remote_url(repo: Path, remote_name: str = "origin", remote_url: str = "") -> str:
    target_url = (remote_url or "").strip()
    if not target_url and remote_name:
        if "/" in remote_name or ":" in remote_name:
            target_url = remote_name.strip()
        else:
            cfg = run_git(repo, ["config", "--get", f"remote.{remote_name}.url"])
            if cfg.returncode == 0:
                target_url = cfg.stdout.strip()
    if not target_url:
        cfg = run_git(repo, ["config", "--get", "remote.origin.url"])
        if cfg.returncode == 0:
            target_url = cfg.stdout.strip()
    return target_url


def resolve_repo_slug(repo: Path, remote_name: str = "origin", remote_url: str = "") -> str:
    return extract_github_slug(resolve_remote_url(repo, remote_name=remote_name, remote_url=remote_url))


def get_visibility(repo: Path, remote_name: str = "origin", remote_url: str = "") -> tuple[str, str]:
    target_url = resolve_remote_url(repo, remote_name=remote_name, remote_url=remote_url)
    slug = extract_github_slug(target_url)
    # Non-GitHub or unconfigured remote URL: skip gh network call.
    if not slug:
        return "UNKNOWN", ""

    gh_cmd = ["gh", "repo", "view", slug, "--json", "visibility,nameWithOwner"]
    try:
        res = subprocess.run(
            gh_cmd,
            cwd=str(repo),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if res.returncode == 0:
            data = json.loads(res.stdout)
            return data.get("visibility", "UNKNOWN"), (data.get("nameWithOwner") or slug)
    except (FileNotFoundError, subprocess.TimeoutExpired, json.JSONDecodeError):
        pass
    return "UNKNOWN", slug


def check_filename(rel_path: str, scope: str, commit: str = "", reachability: str = "") -> list[Finding]:
    findings: list[Finding] = []
    base = os.path.basename(rel_path)
    low = base.lower()
    _, ext = os.path.splitext(low)

    if low == ".env" or (low.startswith(".env.") and not low.endswith(SAFE_ENV_SUFFIXES)):
        findings.append(
            Finding("Critical", "Sensitive file", scope, rel_path, base, "Environment file may contain secrets", commit, reachability)
        )
    elif low in SENSITIVE_FILENAMES or ext in SENSITIVE_EXTENSIONS or (
        low.startswith("service-account") and low.endswith(".json")
    ):
        findings.append(
            Finding("Critical", "Sensitive file", scope, rel_path, base, "Key/credential filename detected", commit, reachability)
        )
    elif base in JUNK_FILENAMES:
        findings.append(
            Finding("Low", "OS junk file", scope, rel_path, base, "OS metadata file committed/untracked", commit, reachability)
        )
    elif scope == "history" and ext in SUSPICIOUS_HISTORY_EXTENSIONS:
        findings.append(
            Finding("Medium", "Suspicious history file", scope, rel_path, base, "Backup/DB file existed in history", commit, reachability)
        )
    return findings


def scan_text_line(
    line: str,
    location: str,
    rel_path: str,
    scope: str,
    allowlist: Allowlist,
    public_handles: set[str],
    commit: str = "",
    reachability: str = "",
) -> list[Finding]:
    findings: list[Finding] = []
    if allowlist.matches_path(rel_path):
        return findings

    # 1. Private key header
    m = PRIVATE_KEY_RE.search(line)
    if m and not allowlist.matches_value(m.group(0), line):
        findings.append(Finding("Critical", "Private key", scope, location, mask_value(m.group(0)), "Private key header", commit, reachability))

    # 2. Known token patterns
    for label, rx in TOKEN_PATTERNS:
        for m in rx.finditer(line):
            val = m.group(0)
            if is_placeholder(val) or allowlist.matches_value(val, line):
                continue
            findings.append(Finding("Critical", label, scope, location, mask_value(val), f"Matched {label} pattern", commit, reachability))

    # 3. URL with embedded credentials
    auth_url_spans: list[tuple[int, int]] = []
    for m in AUTH_URL_RE.finditer(line):
        auth_url_spans.append(m.span())
        user, pwd, host = m.group(1), m.group(2), m.group(3)
        if is_placeholder(user) or is_placeholder(pwd) or is_reserved_domain(host) or host == "127.0.0.1":
            continue
        full = m.group(0)
        if allowlist.matches_value(full, line):
            continue
        findings.append(
            Finding(
                "Critical",
                "Credential in URL",
                scope,
                location,
                f"https://{mask_value(user)}:{mask_value(pwd)}@{host}",
                "Embedded password in URL",
                commit,
                reachability,
            )
        )

    # 4. Generic secret assignment (skip lockfiles/minified)
    if not should_skip_entropy(rel_path):
        for m in GENERIC_SECRET_ASSIGN_RE.finditer(line):
            val = m.group(1)
            if is_placeholder(val) or allowlist.matches_value(val, line):
                continue
            ent = shannon_entropy(val)
            if ent >= 3.6:
                findings.append(
                    Finding("Critical", "High-entropy secret assignment", scope, location, mask_value(val), f"entropy={ent:.2f}", commit, reachability)
                )
            elif ent >= 2.8:
                findings.append(
                    Finding("Medium", "Potential secret assignment", scope, location, mask_value(val), f"entropy={ent:.2f}", commit, reachability)
                )

    # 5. Emails (ignore the password@host tail of already-matched credential URLs)
    for m in EMAIL_RE.finditer(line):
        if any(s <= m.start() < e for s, e in auth_url_spans):
            continue
        email = m.group(0)
        if is_safe_email(email) or allowlist.matches_value(email, line):
            continue
        findings.append(Finding("High", "Email address", scope, location, mask_value(email), "Non-noreply email address", commit, reachability))

    # 6. Japanese mobile phone number
    for m in JP_PHONE_RE.finditer(line):
        val = m.group(0)
        if allowlist.matches_value(val, line):
            continue
        findings.append(Finding("High", "Phone number", scope, location, mask_value(val), "Japanese mobile number pattern", commit, reachability))

    # 7. Internal URLs & Private IPs
    for m in INTERNAL_URL_RE.finditer(line):
        val = m.group(0)
        if allowlist.matches_value(val, line):
            continue
        findings.append(Finding("Medium", "Internal URL", scope, location, mask_value(val), "Internal/workspace URL pattern", commit, reachability))

    for m in PRIVATE_IP_RE.finditer(line):
        ip = m.group(0)
        if ip in ("192.168.0.1", "192.168.1.1", "10.0.0.1") or allowlist.matches_value(ip, line):
            continue
        findings.append(Finding("Medium", "Private IP", scope, location, ip, "Private network IPv4 address", commit, reachability))

    # 8. Local absolute paths (/Users/<name>, /home/<name>, C:\Users\<name>)
    for m in LOCAL_PATH_RE.finditer(line):
        uname = m.group(1) or m.group(2) or m.group(3) or ""
        if not uname or uname.lower() in GENERIC_USERNAMES or uname.startswith(("$", "<")):
            continue
        if allowlist.matches_value(m.group(0), line):
            continue
        if uname.lower() in public_handles:
            findings.append(
                Finding("Low", "Local path (public handle)", scope, location, f"/Users/{uname}/...", "Matches repo owner handle", commit, reachability)
            )
        else:
            findings.append(
                Finding("High", "Local path (non-public username)", scope, location, f"/Users/{mask_value(uname)}/...", "Username differs from repo owner handle", commit, reachability)
            )

    return findings


def list_worktree_files(repo: Path, mode: str) -> list[str]:
    if mode == "full":
        tracked = run_git(repo, ["ls-files", "-z"]).stdout.split("\0")
        untracked = run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"]).stdout.split("\0")
        return sorted({p for p in tracked + untracked if p})
    if mode in ("diff", "unpushed"):
        changed = run_git(repo, ["diff", "--name-only", "-z"]).stdout.split("\0")
        staged = run_git(repo, ["diff", "--cached", "--name-only", "-z"]).stdout.split("\0")
        untracked = run_git(repo, ["ls-files", "--others", "--exclude-standard", "-z"]).stdout.split("\0")
        return sorted({p for p in changed + staged + untracked if p})
    return []


def scan_worktree(
    repo: Path,
    files: list[str],
    allowlist: Allowlist,
    public_handles: set[str],
) -> tuple[list[Finding], list[dict[str, object]], list[str]]:
    findings: list[Finding] = []
    inventory: list[dict[str, object]] = []
    skipped_binary: list[str] = []

    for rel in files:
        if allowlist.matches_path(rel):
            continue
        full = repo / rel
        if full.is_symlink() or not full.is_file():
            continue
        findings.extend(check_filename(rel, "worktree"))
        try:
            raw = full.read_bytes()
        except OSError:
            continue
        if is_binary_bytes(raw[:8192]):
            skipped_binary.append(rel)
            continue
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        inventory.append({"path": rel, "lines": len(lines), "bytes": len(raw)})
        for idx, line in enumerate(lines, start=1):
            findings.extend(
                scan_text_line(line, f"{rel}:{idx}", rel, "worktree", allowlist, public_handles)
            )
    return findings, inventory, skipped_binary


@dataclass
class CommitReachability:
    has_remotes: bool
    published: set[str]
    local_branches: set[str]
    tags_only: set[str]
    standard_no_remotes: set[str]
    other_by_prefix: dict[str, set[str]]

    def classify(self, full_sha: str) -> str:
        if not full_sha:
            return ""
        if self.has_remotes:
            if full_sha in self.published:
                return "published"
            if full_sha in self.local_branches:
                return "local-branch"
            if full_sha in self.tags_only:
                return "tag-only"
        elif full_sha in self.standard_no_remotes:
            return "local (no remote refs)"
        matched = [pref for pref, shas in self.other_by_prefix.items() if full_sha in shas]
        if matched:
            return f"local-only ({', '.join(matched)})"
        return "local-only"


def build_commit_reachability(repo: Path) -> CommitReachability:
    refs_out = [r for r in run_git(repo, ["for-each-ref", "--format=%(refname)"]).stdout.splitlines() if r]
    has_remotes = any(r.startswith("refs/remotes/") for r in refs_out)
    other_specs: dict[str, list[str]] = defaultdict(list)
    for r in refs_out:
        if r.startswith(("refs/heads/", "refs/tags/", "refs/remotes/")):
            continue
        parts = r.split("/")
        if len(parts) <= 2:
            pref, spec = r, r
        else:
            pref = f"{parts[0]}/{parts[1]}"
            spec = f"--glob={pref}/*"
        if spec not in other_specs[pref]:
            other_specs[pref].append(spec)

    other_by_prefix: dict[str, set[str]] = {}
    if has_remotes:
        published = set(run_git(repo, ["rev-list", "--remotes"]).stdout.splitlines())
        local_branches = set(run_git(repo, ["rev-list", "--branches", "--not", "--remotes"]).stdout.splitlines())
        tags_only = set(run_git(repo, ["rev-list", "--tags", "--not", "--branches", "--remotes"]).stdout.splitlines())
        standard_no_remotes: set[str] = set()
        for pref, specs in sorted(other_specs.items()):
            other_by_prefix[pref] = set(
                run_git(repo, ["rev-list", *specs, "--not", "--branches", "--tags", "--remotes"]).stdout.splitlines()
            )
    else:
        published = set()
        local_branches = set()
        tags_only = set()
        standard_no_remotes = set(run_git(repo, ["rev-list", "--branches", "--tags"]).stdout.splitlines())
        for pref, specs in sorted(other_specs.items()):
            other_by_prefix[pref] = set(
                run_git(repo, ["rev-list", *specs, "--not", "--branches", "--tags"]).stdout.splitlines()
            )

    return CommitReachability(
        has_remotes=has_remotes,
        published=published,
        local_branches=local_branches,
        tags_only=tags_only,
        standard_no_remotes=standard_no_remotes,
        other_by_prefix=other_by_prefix,
    )


def exposure_rank(reachability: str) -> int:
    if not reachability:
        return 0  # worktree / staged / pre-push
    if reachability == "published":
        return 1
    if reachability in ("tag-only", "local (no remote refs)"):
        return 2
    if reachability == "local-branch":
        return 3
    return 4  # local-only (...)


def is_unpushed_or_local_only(reachability: str) -> bool:
    return reachability == "local-branch" or reachability.startswith("local-only")


def resolve_history_rev_args(repo: Path, mode: str, rev_range: str | None) -> tuple[list[str], str, list[str]]:
    warnings: list[str] = []
    if mode == "full":
        return ["--all"], "all refs (--all)", warnings
    if mode == "diff":
        return [], "none (worktree diff only)", warnings
    if mode == "range":
        if not rev_range:
            raise SystemExit("--range is required when --mode range")
        return [rev_range], rev_range, warnings
    if mode == "unpushed":
        chk = run_git(repo, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"])
        if chk.returncode == 0 and chk.stdout.strip():
            up = chk.stdout.strip()
            return [f"{up}..HEAD"], f"{up}..HEAD", warnings
        has_remotes = bool(run_git(repo, ["for-each-ref", "--count=1", "refs/remotes"]).stdout.strip())
        if has_remotes:
            warnings.append("No upstream tracking branch; scanning all commits not on any remote (HEAD --not --remotes).")
            return ["HEAD", "--not", "--remotes"], "HEAD --not --remotes (no upstream)", warnings
        warnings.append("No upstream tracking branch or remote refs; scanning all reachable commits from HEAD.")
        return ["HEAD"], "HEAD (no remotes)", warnings
    return [], "none", warnings


def scan_history(
    repo: Path,
    rev_args: list[str],
    allowlist: Allowlist,
    public_handles: set[str],
) -> tuple[list[Finding], dict[str, object]]:
    findings: list[Finding] = []
    stats: dict[str, object] = {
        "commits_scanned": 0,
        "commits_by_reachability": {},
        "unique_emails": [],
    }
    if not rev_args:
        return findings, stats

    reach_map = build_commit_reachability(repo)
    reach_counts: Counter[str] = Counter()

    # 1. Commit metadata (author/committer emails) + commit messages
    sep = "\x1f"
    rec = "\x1e"
    fmt = f"%H{sep}%ad{sep}%an{sep}%ae{sep}%cn{sep}%ce{sep}%B{rec}"
    meta_res = run_git(repo, ["log", *rev_args, "--date=short", f"--format={fmt}"])
    seen_meta_emails: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    commit_count = 0
    for entry in meta_res.stdout.split(rec):
        entry = entry.strip("\n")
        if not entry:
            continue
        parts = entry.split(sep, 6)
        if len(parts) < 7:
            continue
        commit_count += 1
        sha, date_s, an, ae, cn, ce, body = parts
        short = sha[:8]
        reach = reach_map.classify(sha)
        reach_counts[reach] += 1
        for role, email in (("author", ae.strip()), ("committer", ce.strip())):
            if email and not is_safe_email(email) and not allowlist.matches_value(email):
                seen_meta_emails[(role, email, reach)].append(short)

        for line_no, mline in enumerate(body.splitlines(), start=1):
            if not mline.strip():
                continue
            findings.extend(
                scan_text_line(
                    mline,
                    f"commit:{short} (msg:{line_no}, {date_s})",
                    "",
                    "history",
                    allowlist,
                    public_handles,
                    commit=short,
                    reachability=reach,
                )
            )
    stats["commits_scanned"] = commit_count
    stats["commits_by_reachability"] = dict(
        sorted(reach_counts.items(), key=lambda kv: (exposure_rank(kv[0]), kv[0]))
    )
    stats["unique_emails"] = sorted({email for _, email, _ in seen_meta_emails})
    for (role, email, reach), shas in sorted(
        seen_meta_emails.items(),
        key=lambda item: (exposure_rank(item[0][2]), item[0][0], item[0][1], item[0][2]),
    ):
        sample = ", ".join(shas[:3]) + (f" (+{len(shas) - 3} more)" if len(shas) > 3 else "")
        findings.append(
            Finding(
                "High",
                f"Git {role} email",
                "metadata",
                f"{len(shas)} commits ({sample})",
                mask_value(email),
                "Non-noreply email in Git commit metadata",
                shas[0],
                reach,
            )
        )

    # 2. Historical file paths (including deleted files and merge commits)
    paths_res = run_git(repo, ["log", *rev_args, "-m", "--name-status", "--format=__COMMIT__ %H"])
    current_sha = ""
    current_reach = ""
    seen_hist_files: set[tuple[str, str]] = set()
    for line in paths_res.stdout.splitlines():
        if line.startswith("__COMMIT__ "):
            full_sha = line.split()[1]
            current_sha = full_sha[:8]
            current_reach = reach_map.classify(full_sha)
            continue
        if "\t" not in line:
            continue
        cols = line.split("\t")
        for p in cols[1:]:
            if not p or allowlist.matches_path(p):
                continue
            key = (p, current_sha)
            if key in seen_hist_files:
                continue
            seen_hist_files.add(key)
            for f in check_filename(p, "history", commit=current_sha, reachability=current_reach):
                # Keep newest occurrence per (category, path, reachability) so local-only refs never hide published leaks.
                if not any(
                    ex.scope == "history"
                    and ex.category == f.category
                    and ex.location == f.location
                    and ex.reachability == f.reachability
                    for ex in findings
                ):
                    findings.append(f)

    # 3. Streaming diff scan across all commits in scope (added lines only; --cc covers merge commits)
    cmd = [
        "git",
        "-c",
        "core.quotepath=false",
        "-C",
        str(repo),
        "log",
        *rev_args,
        "--cc",
        "-p",
        "-U0",
        "--no-color",
        "--no-ext-diff",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--format=__AUDIT_COMMIT__ %H %ad",
        "--date=short",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    assert proc.stdout is not None
    cur_sha = ""
    cur_reach = ""
    cur_date = ""
    cur_file = ""
    cur_line = 0
    plus_cols = 1
    in_hunk = False
    for line in proc.stdout:
        line = line.rstrip("\r\n")
        if line.startswith("__AUDIT_COMMIT__ "):
            parts = line.split()
            full_sha = parts[1] if len(parts) > 1 else ""
            cur_sha = full_sha[:8]
            cur_reach = reach_map.classify(full_sha)
            cur_date = parts[2] if len(parts) > 2 else ""
            cur_file = ""
            cur_line = 0
            plus_cols = 1
            in_hunk = False
            continue
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            in_hunk = False
            continue
        if not in_hunk and line.startswith("+++ b/"):
            cur_file = line[6:].rstrip("\t")
            cur_line = 0
            plus_cols = 1
            continue
        if not in_hunk and line.startswith("+++ "):
            cur_file = ""
            cur_line = 0
            plus_cols = 1
            continue
        if line.startswith("@@"):
            cm = COMBINED_HUNK_RE.match(line)
            if cm:
                plus_cols = max(1, len(cm.group(1)) - 1)
                cur_line = int(cm.group(2))
                in_hunk = True
            continue
        if not in_hunk:
            continue
        prefix = line[:plus_cols]
        if not prefix or "+" not in prefix or any(ch not in ("+", " ") for ch in prefix):
            continue
        content = line[plus_cols:]
        line_no = cur_line
        if cur_line:
            cur_line += 1
        if not content.strip():
            continue
        if cur_file and line_no:
            loc = f"commit:{cur_sha} {cur_file} (L{line_no}, {cur_date})"
        elif cur_file:
            loc = f"commit:{cur_sha} {cur_file} ({cur_date})"
        else:
            loc = f"commit:{cur_sha} ({cur_date})"
        findings.extend(
            scan_text_line(content, loc, cur_file, "history", allowlist, public_handles, commit=cur_sha, reachability=cur_reach)
        )
    proc.wait()

    return findings, stats


def scan_staged(
    repo: Path,
    allowlist: Allowlist,
    public_handles: set[str],
) -> list[Finding]:
    """Fast pre-commit gate for staged changes.

    Blocks on Critical findings (secrets, private keys, credential URLs,
    high-entropy secret assignments, sensitive filenames).
    """
    findings: list[Finding] = []

    # 1. Check staged filenames (Added / Copied / Modified / Renamed)
    names = run_git(repo, ["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"]).stdout.split("\0")
    for rel in names:
        if not rel or allowlist.matches_path(rel):
            continue
        for f in check_filename(rel, "staged"):
            if f.severity == "Critical":
                findings.append(f)

    # 2. Check staged added lines with accurate line numbers
    diff_res = run_git(repo, ["diff", "--cached", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "-U0", "--no-color"])
    cur_file = ""
    cur_line = 0
    in_hunk = False
    for line in diff_res.stdout.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
            continue
        if not in_hunk and line.startswith("+++ b/"):
            cur_file = line[6:].rstrip("\t")
            cur_line = 0
            continue
        if not in_hunk and line.startswith("+++ "):
            cur_file = ""
            cur_line = 0
            continue
        if line.startswith("@@ "):
            m = HUNK_RE.match(line)
            if m:
                cur_line = int(m.group(1))
                in_hunk = True
            continue
        if not in_hunk or not line.startswith("+"):
            continue
        content = line[1:]
        loc = f"{cur_file}:{cur_line}" if cur_file and cur_line else (cur_file or "<staged>")
        if cur_line:
            cur_line += 1
        if not content.strip():
            continue
        for f in scan_text_line(content, loc, cur_file, "staged", allowlist, public_handles):
            if f.severity == "Critical":
                findings.append(f)

    return findings


def parse_pre_push_lines(raw_stdin: str) -> list[tuple[str, str, str, str]]:
    updates: list[tuple[str, str, str, str]] = []
    for raw in raw_stdin.splitlines():
        parts = raw.strip().split()
        if len(parts) != 4:
            continue
        local_ref, local_oid, remote_ref, remote_oid = parts
        if ZERO_OID_RE.match(local_oid):
            continue
        updates.append((local_ref, local_oid, remote_ref, remote_oid))
    return updates


def collect_pre_push_commits(
    repo: Path,
    updates: list[tuple[str, str, str, str]],
    remote_name: str,
) -> list[str]:
    named_remote = bool(remote_name and "/" not in remote_name and ":" not in remote_name)
    has_remote_refs = (
        bool(run_git(repo, ["for-each-ref", "--count=1", f"refs/remotes/{remote_name}"]).stdout.strip())
        if named_remote
        else False
    )
    has_any_remote_refs = bool(run_git(repo, ["for-each-ref", "--count=1", "refs/remotes"]).stdout.strip())

    commits: list[str] = []
    seen: set[str] = set()
    for _, local_oid, _, remote_oid in updates:
        if run_git(repo, ["cat-file", "-e", f"{local_oid}^{{commit}}"]).returncode != 0:
            continue
        if not ZERO_OID_RE.match(remote_oid) and run_git(
            repo, ["cat-file", "-e", f"{remote_oid}^{{commit}}"]
        ).returncode == 0:
            rev_args = [f"{remote_oid}..{local_oid}"]
        elif has_remote_refs:
            rev_args = [local_oid, "--not", f"--remotes={remote_name}"]
        elif has_any_remote_refs:
            rev_args = [local_oid, "--not", "--remotes"]
        else:
            rev_args = [local_oid]

        res = run_git(repo, ["rev-list", *rev_args])
        for sha in res.stdout.splitlines():
            sha = sha.strip()
            if sha and sha not in seen:
                seen.add(sha)
                commits.append(sha)
    return commits


def scan_pre_push(
    repo: Path,
    updates: list[tuple[str, str, str, str]],
    remote_name: str,
    allowlist: Allowlist,
    public_handles: set[str],
) -> list[Finding]:
    """Fast pre-push gate for commits leaving the machine.

    Blocks on Critical findings (secrets, private keys, credential URLs,
    high-entropy secret assignments, sensitive filenames).
    """
    findings: list[Finding] = []

    commits = collect_pre_push_commits(repo, updates, remote_name)
    if not commits:
        return findings

    stdin_shas = "\n".join(commits) + "\n"

    # 1. Commit messages
    sep = "\x1f"
    rec = "\x1e"
    meta_proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(repo), "log", "--no-walk", "--stdin", "--date=short", f"--format=%H{sep}%ad{sep}%B{rec}"],
        input=stdin_shas,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for entry in meta_proc.stdout.split(rec):
        entry = entry.strip("\n")
        if not entry:
            continue
        parts = entry.split(sep, 2)
        if len(parts) < 3:
            continue
        sha, date_s, body = parts
        short = sha[:8]
        for line_no, mline in enumerate(body.splitlines(), start=1):
            if not mline.strip():
                continue
            for f in scan_text_line(
                mline,
                f"commit:{short} (msg:{line_no}, {date_s})",
                "",
                "pre-push",
                allowlist,
                public_handles,
                commit=short,
            ):
                if f.severity == "Critical":
                    findings.append(f)

    # 2. Added/Copied/Modified/Renamed filenames across pushed commits
    paths_proc = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-C",
            str(repo),
            "log",
            "--no-walk",
            "--root",
            "-m",
            "--first-parent",
            "--stdin",
            "--diff-filter=ACMR",
            "--name-only",
            "--format=__COMMIT__ %H",
        ],
        input=stdin_shas,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    cur_sha = ""
    seen_files: set[tuple[str, str]] = set()
    for line in paths_proc.stdout.splitlines():
        if line.startswith("__COMMIT__ "):
            cur_sha = line.split()[1][:8]
            continue
        rel = line.strip()
        if not rel or allowlist.matches_path(rel) or (rel, cur_sha) in seen_files:
            continue
        seen_files.add((rel, cur_sha))
        for f in check_filename(rel, "pre-push", commit=cur_sha):
            if f.severity == "Critical":
                findings.append(f)

    # 3. Added diff lines across pushed commits (--root covers initial commit; --cc covers conflict resolutions)
    diff_proc = subprocess.Popen(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-C",
            str(repo),
            "log",
            "--no-walk",
            "--root",
            "--cc",
            "--stdin",
            "-p",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--format=__AUDIT_COMMIT__ %H %ad",
            "--date=short",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert diff_proc.stdin is not None and diff_proc.stdout is not None
    diff_proc.stdin.write(stdin_shas)
    diff_proc.stdin.close()

    cur_sha = ""
    cur_date = ""
    cur_file = ""
    cur_line = 0
    plus_cols = 1
    in_hunk = False
    for raw_line in diff_proc.stdout:
        line = raw_line.rstrip("\r\n")
        if line.startswith("__AUDIT_COMMIT__ "):
            parts = line.split()
            cur_sha = parts[1][:8] if len(parts) > 1 else ""
            cur_date = parts[2] if len(parts) > 2 else ""
            cur_file = ""
            cur_line = 0
            plus_cols = 1
            in_hunk = False
            continue
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            in_hunk = False
            continue
        if not in_hunk and line.startswith("+++ b/"):
            cur_file = line[6:].rstrip("\t")
            cur_line = 0
            plus_cols = 1
            continue
        if not in_hunk and line.startswith("+++ "):
            cur_file = ""
            cur_line = 0
            plus_cols = 1
            continue
        if line.startswith("@@"):
            cm = COMBINED_HUNK_RE.match(line)
            if cm:
                plus_cols = max(1, len(cm.group(1)) - 1)
                cur_line = int(cm.group(2))
                in_hunk = True
            continue
        if not in_hunk:
            continue
        prefix = line[:plus_cols]
        if not prefix or "+" not in prefix or any(ch not in ("+", " ") for ch in prefix):
            continue
        content = line[plus_cols:]
        file_loc = f"{cur_file}:{cur_line}" if (cur_file and cur_line) else cur_file
        loc = f"commit:{cur_sha} {file_loc} ({cur_date})".strip() if file_loc else f"commit:{cur_sha} ({cur_date})"
        if cur_line:
            cur_line += 1
        if not content.strip():
            continue
        for f in scan_text_line(
            content,
            loc,
            cur_file,
            "pre-push",
            allowlist,
            public_handles,
            commit=cur_sha,
        ):
            if f.severity == "Critical":
                findings.append(f)
    diff_proc.wait()

    return findings


HIST_LOC_LINE_RE = re.compile(r" \(L\d+, ")


def deduplicate_and_summarize(findings: list[Finding]) -> tuple[list[Finding], dict[str, int]]:
    seen: set[tuple[str, str, str, str, str, str]] = set()
    unique: list[Finding] = []
    for f in findings:
        loc_key = HIST_LOC_LINE_RE.sub(" (", f.location) if f.scope == "history" else f.location
        key = (f.severity, f.category, f.scope, f.reachability, loc_key, f.masked_value)
        if key in seen:
            continue
        seen.add(key)
        unique.append(f)
    unique.sort(
        key=lambda x: (
            SEVERITY_ORDER.get(x.severity, 9),
            exposure_rank(x.reachability),
            x.scope,
            x.location,
            x.category,
        )
    )
    counts = Counter(f.severity for f in unique)
    return unique, dict(counts)


def summarize_by_exposure(findings: list[Finding]) -> dict[str, dict[str, int]]:
    primary: Counter[str] = Counter()
    local_only: Counter[str] = Counter()
    for f in findings:
        if is_unpushed_or_local_only(f.reachability):
            local_only[f.severity] += 1
        else:
            primary[f.severity] += 1
    return {
        "worktree_or_published": dict(primary),
        "unpushed_or_local_only": dict(local_only),
    }


def format_scope_label(f: Finding) -> str:
    return f"{f.scope} | {f.reachability}" if f.reachability else f.scope


def render_markdown(
    repo: Path,
    visibility: str,
    name_with_owner: str,
    mode: str,
    history_desc: str,
    allowlist_path: Path,
    allowlist_status: str,
    warnings: list[str],
    findings: list[Finding],
    counts: dict[str, int],
    history_stats: dict[str, object],
    inventory: list[dict[str, object]],
    skipped_binary: list[str],
    max_per_bucket: int,
) -> str:
    out: list[str] = []
    out.append("# Mechanical Scan Report")
    out.append("")
    out.append(f"- **Repository**: `{name_with_owner or repo.name}` (`{repo}`)")
    out.append(f"- **Visibility**: `{visibility}`")

    reach_breakdown = history_stats.get("commits_by_reachability") or {}
    if isinstance(reach_breakdown, dict) and reach_breakdown:
        parts = [f"`{k}`: {v}" for k, v in reach_breakdown.items()]
        reach_str = " — " + ", ".join(parts)
    else:
        reach_str = ""
    out.append(
        f"- **Mode**: `{mode}` (history: `{history_desc}`, commits scanned: `{history_stats.get('commits_scanned', 0)}`{reach_str})"
    )
    out.append(f"- **Allowlist**: `{allowlist_path}` ({allowlist_status})")
    out.append(
        f"- **Findings**: Critical={counts.get('Critical', 0)}, High={counts.get('High', 0)}, "
        f"Medium={counts.get('Medium', 0)}, Low={counts.get('Low', 0)}"
    )
    by_exp = summarize_by_exposure(findings)
    if by_exp["unpushed_or_local_only"] or any(
        isinstance(reach_breakdown, dict) and is_unpushed_or_local_only(k) for k in reach_breakdown
    ):
        p_cnt = by_exp["worktree_or_published"]
        l_cnt = by_exp["unpushed_or_local_only"]
        out.append(
            f"- **Findings by exposure**: "
            f"worktree + published: Critical={p_cnt.get('Critical', 0)}, High={p_cnt.get('High', 0)}, "
            f"Medium={p_cnt.get('Medium', 0)}, Low={p_cnt.get('Low', 0)} | "
            f"unpushed / local-only refs: Critical={l_cnt.get('Critical', 0)}, High={l_cnt.get('High', 0)}, "
            f"Medium={l_cnt.get('Medium', 0)}, Low={l_cnt.get('Low', 0)}"
        )

    if warnings:
        out.append("")
        out.append("## Warnings")
        for w in warnings:
            out.append(f"- {w}")

    if not findings:
        out.append("")
        out.append("## Findings")
        out.append("No mechanical findings detected.")
    else:
        for sev in ("Critical", "High", "Medium", "Low"):
            bucket = [f for f in findings if f.severity == sev]
            if not bucket:
                continue
            out.append("")
            out.append(f"## {sev} ({len(bucket)})")
            # Group noisy Low findings (e.g., public handle paths) by category + scope + reachability
            if sev == "Low":
                grouped: dict[tuple[str, str], list[Finding]] = defaultdict(list)
                for f in bucket:
                    grouped[(f.category, format_scope_label(f))].append(f)
                for (cat, sc), items in grouped.items():
                    out.append(f"- **{cat}** [{sc}] — {len(items)} occurrence(s)")
                    for it in items[:max_per_bucket]:
                        out.append(f"  - `{it.location}` — `{it.masked_value}` ({it.detail})")
                    if len(items) > max_per_bucket:
                        out.append(f"  - ... and {len(items) - max_per_bucket} more")
            else:
                for f in bucket[:max_per_bucket * 3]:
                    out.append(f"- **[{format_scope_label(f)}] {f.category}** | `{f.location}` | `{f.masked_value}` | {f.detail}")
                if len(bucket) > max_per_bucket * 3:
                    out.append(f"- ... and {len(bucket) - max_per_bucket * 3} more {sev} findings (use `--format json` for full list)")

    out.append("")
    out.append(f"## Worktree Text Inventory ({len(inventory)} files, {len(skipped_binary)} binary skipped)")
    for item in inventory:
        out.append(f"- `{item['path']}` ({item['lines']} lines)")
    if skipped_binary:
        out.append("")
        out.append("### Skipped Binary Files")
        for p in skipped_binary[:30]:
            out.append(f"- `{p}`")
        if len(skipped_binary) > 30:
            out.append(f"- ... and {len(skipped_binary) - 30} more")

    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit a public Git repository for secrets, PII, and work info.")
    parser.add_argument("--repo", default=".", help="Path inside target Git repository (default: .)")
    parser.add_argument(
        "--mode",
        choices=("full", "unpushed", "diff", "range", "staged", "pre-push"),
        default="full",
        help="Audit scope (staged/pre-push exit 1 on Critical findings)",
    )
    parser.add_argument("--range", dest="rev_range", default=None, help="Git revision range when --mode range")
    parser.add_argument("--remote", default="origin", help="Remote name passed to pre-push hook (default: origin)")
    parser.add_argument("--remote-url", default="", help="Remote URL passed to pre-push hook")
    parser.add_argument("--allowlist", default=str(DEFAULT_ALLOWLIST), help="Path to optional allowlist file")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="Output format")
    parser.add_argument("--max-per-bucket", type=int, default=15, help="Max items shown per section in markdown")
    args = parser.parse_args(argv)

    top = run_git(Path(args.repo), ["rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        print(f"ERROR: not a git repository: {args.repo}", file=sys.stderr)
        return 2
    repo = Path(top.stdout.strip())

    allowlist_path = Path(args.allowlist).expanduser()
    public_handles = extract_public_handles(repo)

    if args.mode == "pre-push":
        updates = parse_pre_push_lines(sys.stdin.read())
        if not updates:
            return 0
        name_with_owner = resolve_repo_slug(repo, remote_name=args.remote, remote_url=args.remote_url)
        allowlist = Allowlist.load(allowlist_path, repo_id=name_with_owner)
        raw_findings = scan_pre_push(
            repo,
            updates,
            args.remote,
            allowlist,
            public_handles,
        )
        findings, counts = deduplicate_and_summarize(raw_findings)
        if args.format == "json":
            payload = {
                "repo": str(repo),
                "name_with_owner": name_with_owner,
                "mode": "pre-push",
                "counts": counts,
                "findings": [asdict(f) for f in findings],
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif findings:
            for f in findings:
                print(f"[{f.severity}] {f.category} | {f.location} | {f.masked_value} | {f.detail}", file=sys.stderr)
            print(
                f"ERROR: push blocked — {len(findings)} Critical finding(s) detected",
                file=sys.stderr,
            )
        return 1 if findings else 0

    if args.mode == "staged":
        name_with_owner = resolve_repo_slug(repo, remote_name=args.remote, remote_url=args.remote_url)
        allowlist = Allowlist.load(allowlist_path, repo_id=name_with_owner)
        raw_findings = scan_staged(repo, allowlist, public_handles)
        findings, counts = deduplicate_and_summarize(raw_findings)
        if args.format == "json":
            payload = {
                "repo": str(repo),
                "name_with_owner": name_with_owner,
                "mode": "staged",
                "counts": counts,
                "findings": [asdict(f) for f in findings],
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            if findings:
                for f in findings:
                    print(f"[{f.severity}] {f.category} | {f.location} | {f.masked_value} | {f.detail}")
                print(
                    f"ERROR: {len(findings)} blocking finding(s) detected in staged diff",
                    file=sys.stderr,
                )
            else:
                print("OK: staged diff clean")
        return 1 if findings else 0

    visibility, name_with_owner = get_visibility(repo, remote_name=args.remote, remote_url=args.remote_url)
    allowlist = Allowlist.load(allowlist_path, repo_id=name_with_owner)

    rev_args, history_desc, warnings = resolve_history_rev_args(repo, args.mode, args.rev_range)
    if allowlist.status.startswith("unreadable"):
        warnings.append(
            f"Allowlist {allowlist_path} is {allowlist.status}; rerun outside the sandbox if allowlist rules apply."
        )

    worktree_files = list_worktree_files(repo, args.mode)
    wt_findings, inventory, skipped_binary = scan_worktree(repo, worktree_files, allowlist, public_handles)
    hist_findings, hist_stats = scan_history(repo, rev_args, allowlist, public_handles)

    findings, counts = deduplicate_and_summarize(wt_findings + hist_findings)
    counts_by_exposure = summarize_by_exposure(findings)

    if args.format == "json":
        payload = {
            "repo": str(repo),
            "name_with_owner": name_with_owner,
            "visibility": visibility,
            "mode": args.mode,
            "history_scope": history_desc,
            "allowlist_status": allowlist.status,
            "warnings": warnings,
            "counts": counts,
            "counts_by_exposure": counts_by_exposure,
            "history_stats": hist_stats,
            "findings": [asdict(f) for f in findings],
            "inventory": inventory,
            "skipped_binary": skipped_binary,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            render_markdown(
                repo=repo,
                visibility=visibility,
                name_with_owner=name_with_owner,
                mode=args.mode,
                history_desc=history_desc,
                allowlist_path=allowlist_path,
                allowlist_status=allowlist.status,
                warnings=warnings,
                findings=findings,
                counts=counts,
                history_stats=hist_stats,
                inventory=inventory,
                skipped_binary=skipped_binary,
                max_per_bucket=args.max_per_bucket,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
