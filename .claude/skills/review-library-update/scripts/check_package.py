#!/usr/bin/env python3
"""Package metadata, supply-chain diff, and GitHub Advisory checker for library update PRs.

Subcommands:
  npm        Compare old/new npm package metadata (age, publisher, maintainers, install scripts, provenance, engines/peerDeps)
  rubygems   Fetch version-specific RubyGems metadata, release age, yanked status, and Ruby requirement changes
  advisories Query paginated GitHub Advisory Database (excluding withdrawn) and compare old vs new versions

Exit codes:
  0: ok
  1: upstream CLI / network / lookup error
  2: invalid argument
"""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

INSTALL_SCRIPT_KEYS = ("preinstall", "install", "postinstall")
NPM_VIEW_FIELDS = (
    "name",
    "version",
    "time",
    "deprecated",
    "engines",
    "peerDependencies",
    "peerDependenciesMeta",
    "repository",
    "maintainers",
    "scripts",
    "dist",
    "_npmUser",
    "_npmUser.trustedPublisher",
)
RANGE_CHARS_RE = re.compile(r"[\^~><*|]")
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
LEADING_V_RE = re.compile(r"^[vV](?=[0-9])")
GEM_PLATFORM_SPLIT_RE = re.compile(r"^(?P<number>[0-9][0-9A-Za-z.]*)-(?P<platform>[A-Za-z0-9_.-]+)$")
GEM_PLATFORM_OS_RE = re.compile(
    r"(?:^|-)(?:aix|bitrig|cygwin|dalvik|darwin|dotnet|emscripten|freebsd|hpux|java|jruby|linux|macruby|mingw|mswin|netbsd|openbsd|ruby|solaris|wasi)(?:[-_0-9.]|$)",
    re.IGNORECASE,
)


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def validate_token(raw: str | None, label: str) -> str:
    val = (raw or "").strip()
    if not val or val.startswith("-") or any(ch.isspace() for ch in val):
        raise ValueError(f"不正な {label} です: {raw!r}")
    return val


def validate_exact_version(raw: str | None, label: str, *, reject_sha: bool = False) -> str:
    val = validate_token(raw, label)
    if RANGE_CHARS_RE.search(val) or val.startswith("="):
        raise ValueError(
            f"{label} に範囲指定（{val}）は使えません。lockfile の解決済みバージョンを指定してください"
        )
    if reject_sha and COMMIT_SHA_RE.fullmatch(val):
        raise ValueError(
            f"{label} にコミット SHA（{val[:12]}...）は使えません。対応するリリースタグ（例: v4.2.0）を指定してください"
        )
    return val


def split_rubygem_spec(ver_spec: str) -> tuple[str, str | None]:
    cleaned = LEADING_V_RE.sub("", ver_spec)
    m = GEM_PLATFORM_SPLIT_RE.match(cleaned)
    if m and GEM_PLATFORM_OS_RE.search(m.group("platform")):
        plat = m.group("platform")
        return m.group("number"), (None if plat.lower() == "ruby" else plat)
    return cleaned, None


def normalize_advisory_version(ecosystem: str, ver: str) -> str:
    if ecosystem == "rubygems":
        num, _ = split_rubygem_spec(ver)
        return num
    return LEADING_V_RE.sub("", ver)


def parse_iso_utc(raw: str | None) -> dt.datetime | None:
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def calc_age_days(created_iso: str | None, now: dt.datetime | None = None) -> float | None:
    ts = parse_iso_utc(created_iso)
    if ts is None:
        return None
    ref = now or dt.datetime.now(dt.timezone.utc)
    return max(0.0, round((ref - ts).total_seconds() / 86400.0, 2))


def npm_cmd_prefix() -> list[str]:
    if shutil.which("mise"):
        return ["mise", "exec", "--", "npm"]
    return ["npm"]


def run_json_cmd(cmd: list[str], *, timeout: int = 45) -> tuple[Any, str | None]:
    env = {
        **os.environ,
        "GH_PROMPT_DISABLED": "1",
        "NPM_CONFIG_UPDATE_NOTIFIER": "false",
        "NO_COLOR": "1",
    }
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
    out = proc.stdout.strip()
    if not out:
        return None, None
    try:
        return json.loads(out), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON from {cmd[0]}: {exc}"


def flatten_slurp(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if isinstance(entry, list):
            out.extend(item for item in entry if isinstance(item, dict))
        elif isinstance(entry, dict):
            out.append(entry)
    return out


def normalize_maintainers(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        result: list[str] = []
        for item in raw:
            if isinstance(item, str) and item.strip():
                result.append(item.strip())
            elif isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                email = str(item.get("email") or "").strip()
                formatted = f"{name} <{email}>".strip() if email else name
                if formatted:
                    result.append(formatted)
        return sorted(set(result))
    return []


def extract_npm_user(raw: Any) -> str | None:
    if isinstance(raw, dict):
        name = str(raw.get("name") or "").strip()
        email = str(raw.get("email") or "").strip()
        return f"{name} <{email}>".strip() if email else (name or None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def extract_trusted_publisher(manifest: Any) -> str | None:
    if not isinstance(manifest, dict):
        return None
    tp = manifest.get("_npmUser.trustedPublisher")
    if tp is None and isinstance(manifest.get("_npmUser"), dict):
        tp = manifest["_npmUser"].get("trustedPublisher")
    if isinstance(tp, dict):
        tp_id = str(tp.get("id") or "").strip()
        return tp_id or "enabled"
    if tp:
        return str(tp)
    return None


def fetch_npm_manifest(prefix: list[str], spec: str) -> tuple[Any, str | None]:
    data, err = run_json_cmd([*prefix, "view", spec, *NPM_VIEW_FIELDS, "--json"])
    if err and "Cannot convert undefined or null to object" in err:
        return run_json_cmd([*prefix, "view", spec, "--json"])
    return data, err


def extract_install_scripts(scripts: Any) -> dict[str, str]:
    if not isinstance(scripts, dict):
        return {}
    return {
        k: str(scripts[k]).strip()
        for k in INSTALL_SCRIPT_KEYS
        if k in scripts and scripts[k] is not None and str(scripts[k]).strip()
    }


def cmd_npm(args: argparse.Namespace) -> int:
    pkg = validate_token(args.package, "package")
    old_arg = validate_exact_version(args.old, "--old") if args.old is not None else None
    new_arg = validate_exact_version(args.new, "--new") if args.new is not None else None

    prefix = npm_cmd_prefix()
    new_spec = f"{pkg}@{new_arg}" if new_arg else pkg

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_new = pool.submit(fetch_npm_manifest, prefix, new_spec)
        fut_old: Future[tuple[Any, str | None]] | None = (
            pool.submit(fetch_npm_manifest, prefix, f"{pkg}@{old_arg}")
            if old_arg
            else None
        )
        raw_new, err = fut_new.result()
        raw_old, old_err = fut_old.result() if fut_old else (None, None)

    if isinstance(raw_new, list):
        emit({
            "status": "invalid_argument",
            "package": pkg,
            "error": f"--new ({new_arg}) が複数バージョンに一致しました。具体的なバージョンを指定してください",
        })
        return 2
    if isinstance(raw_old, list):
        emit({
            "status": "invalid_argument",
            "package": pkg,
            "error": f"--old ({old_arg}) が複数バージョンに一致しました。具体的なバージョンを指定してください",
        })
        return 2

    if err or not isinstance(raw_new, dict):
        emit({"status": "error", "package": pkg, "error": err or "unexpected npm view output"})
        return 1
    new_data = raw_new

    old_data: dict[str, Any] | None = None
    if old_arg:
        if isinstance(raw_old, dict):
            old_data = raw_old
        elif not old_err:
            old_err = "unexpected npm view output for --old"

    time_map = new_data.get("time") if isinstance(new_data.get("time"), dict) else None
    if time_map is None:
        raw_time, _ = run_json_cmd([*prefix, "view", pkg, "time", "--json"])
        if isinstance(raw_time, dict):
            time_map = raw_time

    new_ver = str(new_data.get("version") or new_arg or "")
    old_ver = str(old_data.get("version") or old_arg) if old_data else old_arg
    published_at = time_map.get(new_ver) if isinstance(time_map, dict) else None
    age_days = calc_age_days(published_at)

    new_user = extract_npm_user(new_data.get("_npmUser"))
    old_user = extract_npm_user(old_data.get("_npmUser")) if old_data else None
    new_tp = extract_trusted_publisher(new_data)
    old_tp = extract_trusted_publisher(old_data) if old_data else None
    new_maintainers = normalize_maintainers(new_data.get("maintainers"))
    old_maintainers = normalize_maintainers(old_data.get("maintainers")) if old_data else []
    new_scripts = extract_install_scripts(new_data.get("scripts"))
    old_scripts = extract_install_scripts(old_data.get("scripts")) if old_data else {}
    new_att = bool((new_data.get("dist") or {}).get("attestations"))
    old_att = bool((old_data.get("dist") or {}).get("attestations")) if old_data else None
    new_deprecated = new_data.get("deprecated") or None

    new_engines = new_data.get("engines") or None
    old_engines = (old_data.get("engines") or None) if old_data else None
    new_peers = new_data.get("peerDependencies") or None
    old_peers = (old_data.get("peerDependencies") or None) if old_data else None
    new_peer_meta = new_data.get("peerDependenciesMeta") or None
    old_peer_meta = (old_data.get("peerDependenciesMeta") or None) if old_data else None

    repo = new_data.get("repository")
    repo_url = repo.get("url") if isinstance(repo, dict) else (repo if isinstance(repo, str) else None)

    signals: list[str] = []
    if age_days is not None and age_days < 3.0:
        signals.append(f"recent_release ({age_days}d)")
    if new_deprecated:
        signals.append("deprecated")
    if old_data is not None:
        if old_user and new_user and old_user != new_user:
            tp_note = f" [trustedPublisher:{new_tp}]" if new_tp else ""
            signals.append(f"publisher_changed ({old_user} -> {new_user}{tp_note})")
        if old_tp and not new_tp:
            signals.append("trusted_publisher_lost")
        added_m = sorted(set(new_maintainers) - set(old_maintainers))
        removed_m = sorted(set(old_maintainers) - set(new_maintainers))
        if added_m or removed_m:
            signals.append(f"maintainers_changed (+{len(added_m)}/-{len(removed_m)})")
        added_scripts = {k: v for k, v in new_scripts.items() if k not in old_scripts or old_scripts[k] != v}
        if added_scripts:
            signals.append(f"install_scripts_added_or_changed ({', '.join(added_scripts)})")
        if old_att is True and not new_att:
            signals.append("provenance_lost")
        if old_engines != new_engines:
            signals.append("engines_changed")
        if old_peers != new_peers or old_peer_meta != new_peer_meta:
            signals.append("peer_dependencies_changed")
    else:
        if old_arg:
            signals.append("old_version_unavailable")
        if new_scripts:
            signals.append(f"has_install_scripts ({', '.join(new_scripts)})")

    emit({
        "status": "ok",
        "ecosystem": "npm",
        "package": pkg,
        "old_version": old_ver,
        "new_version": new_ver,
        "repository_url": repo_url,
        "published_at": published_at,
        "age_days": age_days,
        "deprecated": new_deprecated,
        "engines": {"old": old_engines, "new": new_engines},
        "peerDependencies": {"old": old_peers, "new": new_peers},
        "peerDependenciesMeta": {"old": old_peer_meta, "new": new_peer_meta},
        "publisher": {"old": old_user, "new": new_user},
        "trusted_publisher": {"old": old_tp, "new": new_tp},
        "maintainers": {
            "added": sorted(set(new_maintainers) - set(old_maintainers)) if old_data else [],
            "removed": sorted(set(old_maintainers) - set(new_maintainers)) if old_data else [],
            "new_count": len(new_maintainers),
        },
        "install_scripts": {"old": old_scripts, "new": new_scripts},
        "provenance": {"old": old_att, "new": new_att},
        "signals": signals,
        "old_fetch_error": old_err,
    })
    return 0


def fetch_http_json(url: str, *, timeout: int = 20) -> tuple[Any, str | None, int | None]:
    req = urllib.request.Request(url, headers={"User-Agent": "review-library-update/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            return json.loads(resp.read().decode("utf-8")), None, status
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}: {exc.reason}", exc.code
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, str(exc), None


def fetch_rubygem_v2(base: str, gem_quoted: str, number: str, platform: str | None = None) -> tuple[dict[str, Any] | None, str | None, int | None]:
    ver_q = urllib.parse.quote(number, safe="")
    url = f"{base}/api/v2/rubygems/{gem_quoted}/versions/{ver_q}.json"
    if platform:
        url = f"{url}?platform={urllib.parse.quote(platform, safe='')}"
    data, err, code = fetch_http_json(url)
    if err or not isinstance(data, dict):
        return None, err or "unexpected RubyGems v2 response", code
    return data, None, code


def resolve_rubygem_version(
    base: str,
    gem_quoted: str,
    ver_spec: str,
    versions_list: list[dict[str, Any]] | None = None,
    *,
    skip_initial_v2: bool = False,
) -> tuple[dict[str, Any] | None, str | None, list[dict[str, Any]] | None]:
    num_spec, plat_spec = split_rubygem_spec(ver_spec)
    if not skip_initial_v2:
        data, err, code = fetch_rubygem_v2(base, gem_quoted, num_spec, plat_spec)
        if data is not None:
            return data, None, versions_list
        if code != 404:
            return None, err, versions_list

    # Fallback for platform-only gems (e.g. sorbet-static without a `platform=ruby` build)
    if versions_list is None:
        raw_versions, ver_err, ver_code = fetch_http_json(f"{base}/api/v1/versions/{gem_quoted}.json")
        if ver_err or not isinstance(raw_versions, list):
            if ver_code == 404:
                return None, "gem not found on RubyGems", None
            return None, ver_err or "unexpected RubyGems versions response", None
        versions_list = [v for v in raw_versions if isinstance(v, dict)]

    candidates = [
        v for v in versions_list
        if (str(v.get("number") or "") == num_spec and (plat_spec is None or v.get("platform") == plat_spec))
        or f"{v.get('number')}-{v.get('platform')}" == num_spec
    ]
    if not candidates:
        return None, f"version not found: {ver_spec}", versions_list

    chosen = next((v for v in candidates if v.get("platform") == "ruby"), candidates[0])
    num = str(chosen.get("number") or num_spec)
    plat = str(chosen.get("platform") or "") or None
    v2_data, _, _ = fetch_rubygem_v2(base, gem_quoted, num, None if plat == "ruby" else plat)
    return v2_data or chosen, None, versions_list


def extract_gem_ruby_req(meta: dict[str, Any] | None) -> str | None:
    if not isinstance(meta, dict):
        return None
    nested = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
    req = meta.get("ruby_version") or nested.get("required_ruby_version")
    return str(req).strip() if req and str(req).strip() else None


def cmd_rubygems(args: argparse.Namespace) -> int:
    gem_name = validate_token(args.gem, "gem")
    old_arg = validate_exact_version(args.old, "--old") if args.old is not None else None
    new_arg = validate_exact_version(args.new, "--new") if args.new is not None else None

    gem_quoted = urllib.parse.quote(gem_name, safe="")
    base = args.api_base.rstrip("/")

    gem_info: dict[str, Any] | None = None
    target_new = new_arg
    if not target_new:
        info, err, _ = fetch_http_json(f"{base}/api/v1/gems/{gem_quoted}.json")
        if err or not isinstance(info, dict) or not info.get("version"):
            emit({"status": "error", "gem": gem_name, "error": err or "unexpected RubyGems response"})
            return 1
        gem_info = info
        target_new = str(info["version"])

    versions_cache: list[dict[str, Any]] | None = None
    old_meta: dict[str, Any] | None = None
    old_err: str | None = None

    if old_arg:
        new_num, new_plat = split_rubygem_spec(target_new)
        old_num, old_plat = split_rubygem_spec(old_arg)
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_new = pool.submit(fetch_rubygem_v2, base, gem_quoted, new_num, new_plat)
            fut_old = pool.submit(fetch_rubygem_v2, base, gem_quoted, old_num, old_plat)
            new_v2, new_v2_err, new_code = fut_new.result()
            old_v2, old_v2_err, old_code = fut_old.result()

        if new_v2 is not None:
            new_meta, new_err = new_v2, None
        elif new_code == 404:
            new_meta, new_err, versions_cache = resolve_rubygem_version(
                base, gem_quoted, target_new, versions_cache, skip_initial_v2=True
            )
        else:
            new_meta, new_err = None, new_v2_err

        if old_v2 is not None:
            old_meta, old_err = old_v2, None
        elif old_code == 404:
            old_meta, old_err, versions_cache = resolve_rubygem_version(
                base, gem_quoted, old_arg, versions_cache, skip_initial_v2=True
            )
        else:
            old_meta, old_err = None, old_v2_err
    else:
        new_meta, new_err, versions_cache = resolve_rubygem_version(base, gem_quoted, target_new, versions_cache)

    if new_err or not isinstance(new_meta, dict):
        emit({"status": "error", "gem": gem_name, "error": new_err or "unexpected RubyGems version response"})
        return 1

    nested_meta = new_meta.get("metadata") if isinstance(new_meta.get("metadata"), dict) else {}
    fallback_info = gem_info or {}
    new_ver = str(new_meta.get("version") or new_meta.get("number") or split_rubygem_spec(target_new)[0])
    old_ver = (
        str(old_meta.get("version") or old_meta.get("number") or split_rubygem_spec(old_arg)[0])
        if old_meta and old_arg
        else (split_rubygem_spec(old_arg)[0] if old_arg else None)
    )
    platform = new_meta.get("platform")
    published_at = new_meta.get("version_created_at") or new_meta.get("created_at")
    age_days = calc_age_days(published_at)
    yanked = bool(new_meta.get("yanked"))
    new_ruby_req = extract_gem_ruby_req(new_meta)
    old_ruby_req = extract_gem_ruby_req(old_meta)

    signals: list[str] = []
    if yanked:
        signals.append("yanked")
    if age_days is not None and age_days < 3.0:
        signals.append(f"recent_release ({age_days}d)")
    if old_meta is not None:
        if old_meta.get("authors") != new_meta.get("authors"):
            signals.append("authors_changed")
        if old_ruby_req != new_ruby_req:
            signals.append(f"required_ruby_version_changed ({old_ruby_req} -> {new_ruby_req})")
    elif old_arg:
        signals.append("old_version_unavailable")

    emit({
        "status": "ok",
        "ecosystem": "rubygems",
        "gem": gem_name,
        "old_version": old_ver,
        "new_version": new_ver,
        "platform": platform,
        "yanked": yanked,
        "source_code_uri": new_meta.get("source_code_uri") or nested_meta.get("source_code_uri") or fallback_info.get("source_code_uri"),
        "changelog_uri": new_meta.get("changelog_uri") or nested_meta.get("changelog_uri") or fallback_info.get("changelog_uri"),
        "homepage_uri": new_meta.get("homepage_uri") or nested_meta.get("homepage_uri") or fallback_info.get("homepage_uri"),
        "required_ruby_version": {"old": old_ruby_req, "new": new_ruby_req},
        "published_at": published_at,
        "age_days": age_days,
        "authors": {
            "old": old_meta.get("authors") if old_meta else None,
            "new": new_meta.get("authors"),
        },
        "sha": new_meta.get("sha"),
        "signals": signals,
        "old_fetch_error": old_err,
    })
    return 0


def extract_first_patched_version(item: dict[str, Any], ecosystem: str, package: str) -> str | None:
    vulns = item.get("vulnerabilities")
    if not isinstance(vulns, list):
        return None
    pkg_lower = package.lower()
    eco_lower = ecosystem.lower()
    matched_pkg = False
    patched_for_pkg: list[str] = []
    fallback: list[str] = []
    for v in vulns:
        if not isinstance(v, dict):
            continue
        v_pkg = v.get("package") if isinstance(v.get("package"), dict) else {}
        v_name = str(v_pkg.get("name") or "").lower()
        v_eco = str(v_pkg.get("ecosystem") or "").lower()
        is_target = v_name == pkg_lower and (not v_eco or v_eco == eco_lower)
        if is_target:
            matched_pkg = True
        patched = v.get("first_patched_version")
        if isinstance(patched, dict):
            patched = patched.get("identifier")
        patched_str = str(patched).strip() if patched and str(patched).strip() else None
        if not patched_str:
            continue
        if is_target and patched_str not in patched_for_pkg:
            patched_for_pkg.append(patched_str)
        elif not v_name and patched_str not in fallback:
            fallback.append(patched_str)
    chosen = patched_for_pkg if matched_pkg else fallback
    return ", ".join(chosen) if chosen else None


def advisory_identity(item: dict[str, Any]) -> str:
    return str(item.get("ghsa_id") or item.get("cve_id") or item.get("html_url") or "")


def query_advisories(ecosystem: str, package: str, version: str) -> tuple[list[dict[str, Any]], str | None]:
    affects = f"{package}@{version}"
    data, err = run_json_cmd([
        "gh", "api", "--method", "GET", "/advisories",
        "--paginate", "--slurp",
        "-f", "per_page=100",
        "-f", f"ecosystem={ecosystem}",
        "-f", f"affects={affects}",
    ])
    if err:
        return [], err
    items = flatten_slurp(data)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if item.get("withdrawn_at"):
            continue
        entry = {
            "ghsa_id": item.get("ghsa_id"),
            "cve_id": item.get("cve_id"),
            "type": item.get("type"),
            "severity": item.get("severity"),
            "summary": item.get("summary"),
            "first_patched_version": extract_first_patched_version(item, ecosystem, package),
            "html_url": item.get("html_url"),
        }
        key = advisory_identity(entry)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(entry)
    return out, None


def cmd_advisories(args: argparse.Namespace) -> int:
    pkg = validate_token(args.package, "--package")
    if args.old is None and args.new is None:
        emit({"status": "invalid_argument", "error": "--old または --new の少なくとも一方を指定してください"})
        return 2

    raw_old = validate_exact_version(args.old, "--old", reject_sha=True) if args.old is not None else None
    raw_new = validate_exact_version(args.new, "--new", reject_sha=True) if args.new is not None else None
    old_ver = normalize_advisory_version(args.ecosystem, raw_old) if raw_old is not None else None
    new_ver = normalize_advisory_version(args.ecosystem, raw_new) if raw_new is not None else None

    old_list: list[dict[str, Any]] = []
    new_list: list[dict[str, Any]] = []
    errors: dict[str, str] = {}

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_old = pool.submit(query_advisories, args.ecosystem, pkg, old_ver) if old_ver else None
        fut_new = pool.submit(query_advisories, args.ecosystem, pkg, new_ver) if new_ver else None
        if fut_old:
            old_list, err = fut_old.result()
            if err:
                errors["old"] = err
        if fut_new:
            new_list, err = fut_new.result()
            if err:
                errors["new"] = err

    if errors:
        emit({
            "status": "error",
            "ecosystem": args.ecosystem,
            "package": pkg,
            "errors": errors,
        })
        return 1

    old_ids = {advisory_identity(a) for a in old_list if advisory_identity(a)}
    new_ids = {advisory_identity(a) for a in new_list if advisory_identity(a)}

    if old_ver and new_ver:
        fixed = [a for a in old_list if advisory_identity(a) not in new_ids]
        remaining = [a for a in new_list if advisory_identity(a) in old_ids]
        only_new = [a for a in new_list if advisory_identity(a) not in old_ids]
    elif new_ver:
        fixed = []
        remaining = new_list
        only_new = []
    else:
        fixed = []
        remaining = []
        only_new = []

    payload: dict[str, Any] = {
        "status": "ok",
        "ecosystem": args.ecosystem,
        "package": pkg,
        "old_version": old_ver,
        "new_version": new_ver,
        "fixed_by_update": fixed,
        "remaining_in_new": remaining,
        "new_version_only": only_new,
    }
    if old_ver and not new_ver:
        payload["affecting_old"] = old_list
    emit(payload)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Library update package & advisory checker")
    sub = ap.add_subparsers(dest="command", required=True)

    p_npm = sub.add_parser("npm", help="Compare old/new npm package metadata")
    p_npm.add_argument("package", help="npm package name (scoped supported)")
    p_npm.add_argument("--old", help="Previous version")
    p_npm.add_argument("--new", help="Updated version")
    p_npm.set_defaults(func=cmd_npm)

    p_gem = sub.add_parser("rubygems", help="Fetch RubyGems metadata and release age")
    p_gem.add_argument("gem", help="Ruby gem name")
    p_gem.add_argument("--old", help="Previous version")
    p_gem.add_argument("--new", help="Updated version")
    p_gem.add_argument("--api-base", default="https://rubygems.org", help=argparse.SUPPRESS)
    p_gem.set_defaults(func=cmd_rubygems)

    p_adv = sub.add_parser("advisories", help="Query GitHub Advisory Database for old/new versions")
    p_adv.add_argument(
        "--ecosystem",
        required=True,
        choices=("npm", "rubygems", "actions", "pip", "go", "rust", "composer", "maven", "nuget"),
    )
    p_adv.add_argument("--package", required=True, help="Package name")
    p_adv.add_argument("--old", help="Previous version")
    p_adv.add_argument("--new", help="Updated version")
    p_adv.set_defaults(func=cmd_advisories)

    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        emit({"status": "invalid_argument", "error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
