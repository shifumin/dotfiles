#!/usr/bin/env python3
"""Unit tests for review-library-update/scripts/check_package.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_package.py"
SPEC = importlib.util.spec_from_file_location("check_package", SCRIPT_PATH)
assert SPEC and SPEC.loader
cp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cp)


def run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cp.main(argv)
    return rc, json.loads(buf.getvalue())


class TestCheckPackage(unittest.TestCase):
    def test_input_validation_rejects_ranges_shas_and_flag_injection(self) -> None:
        bad_cases = [
            ["npm", "--new", "1.0.0", "--", "-malicious"],
            ["npm", "express", "--old", "^4.18.0", "--new", "4.21.2"],
            ["rubygems", "rails", "--new", ">= 8.0.0"],
            ["advisories", "--ecosystem", "npm", "--package=-malicious", "--new", "1.0.0"],
            ["advisories", "--ecosystem", "npm", "--package", "express"],
            ["advisories", "--ecosystem", "npm", "--package", "express", "--old", "~4.18.0", "--new", "4.21.2"],
            [
                "advisories",
                "--ecosystem",
                "actions",
                "--package",
                "tj-actions/changed-files",
                "--old",
                "0e58ed8671d6b60d0890c21b07f8835ace038e67",
                "--new",
                "v45.0.1",
            ],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv):
                rc, payload = run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(payload["status"], "invalid_argument")

    def test_npm_compares_engines_peer_deps_trusted_publisher_and_resolves_tag_time(self) -> None:
        # Real `npm view --json` collapses `_npmUser` to a formatted string and exposes
        # `_npmUser.trustedPublisher` only when queried as an explicit field.
        old_manifest = {
            "name": "pkg",
            "version": "1.0.0",
            "_npmUser": "GitHub Actions <npm-oidc-no-reply@github.com>",
            "_npmUser.trustedPublisher": {"id": "github", "oidcConfigId": "oidc:123"},
            "maintainers": ["alice <alice@example.com>"],
            "scripts": {"test": "vitest"},
            "dist": {"attestations": {"url": "https://registry.npmjs.org/-/npm/v1/attestations/pkg@1.0.0"}},
            "engines": {"node": ">=18"},
            "peerDependencies": {"react": "^18.0.0"},
        }
        new_manifest = {
            "name": "pkg",
            "version": "2.0.0",
            "deprecated": "Use @scope/new-pkg instead",
            "time": {"1.0.0": "2025-01-01T00:00:00Z", "2.0.0": "2099-01-01T00:00:00Z"},
            "_npmUser": "mallory <mallory@example.com>",
            "maintainers": [
                "alice <alice@example.com>",
                "mallory <mallory@example.com>",
            ],
            "scripts": {"postinstall": "node install.js"},
            "dist": {},
            "engines": {"node": ">=22"},
            "peerDependencies": {"react": "^19.0.0"},
            "repository": {"url": "git+https://github.com/example/pkg.git"},
        }

        def fake_run(cmd: list[str], *, timeout: int = 45):
            view_idx = cmd.index("view")
            spec = cmd[view_idx + 1]
            self.assertIn("_npmUser.trustedPublisher", cmd)
            if spec == "pkg@v2.0.0":
                return new_manifest, None
            if spec == "pkg@1.0.0":
                return old_manifest, None
            raise AssertionError(f"unexpected cmd: {cmd}")

        with mock.patch.object(cp, "run_json_cmd", side_effect=fake_run):
            rc, out = run_cli(["npm", "pkg", "--old", "1.0.0", "--new", "v2.0.0"])

        self.assertEqual(rc, 0)
        self.assertEqual(out["new_version"], "2.0.0")
        self.assertEqual(out["published_at"], "2099-01-01T00:00:00Z")
        self.assertEqual(out["age_days"], 0.0)
        self.assertEqual(out["engines"], {"old": {"node": ">=18"}, "new": {"node": ">=22"}})
        self.assertEqual(out["peerDependencies"], {"old": {"react": "^18.0.0"}, "new": {"react": "^19.0.0"}})
        self.assertEqual(out["trusted_publisher"], {"old": "github", "new": None})
        for expected_sig in (
            "recent_release (0.0d)",
            "deprecated",
            "trusted_publisher_lost",
            "maintainers_changed (+1/-0)",
            "install_scripts_added_or_changed (postinstall)",
            "provenance_lost",
            "engines_changed",
            "peer_dependencies_changed",
        ):
            self.assertIn(expected_sig, out["signals"])

    def test_rubygems_uses_version_specific_v2_and_platform_fallback(self) -> None:
        def fake_http(url: str, *, timeout: int = 20):
            if url.endswith("/api/v2/rubygems/rails/versions/7.2.0.json"):
                return {
                    "version": "7.2.0",
                    "platform": "ruby",
                    "authors": "DHH",
                    "ruby_version": ">= 3.1.0",
                    "version_created_at": "2024-08-10T00:00:00Z",
                    "yanked": False,
                    "sha": "oldsha",
                }, None, 200
            if url.endswith("/api/v2/rubygems/rails/versions/8.0.0.json"):
                return {
                    "version": "8.0.0",
                    "platform": "ruby",
                    "authors": "DHH",
                    "ruby_version": ">= 3.2.0",
                    "source_code_uri": "https://github.com/rails/rails/tree/v8.0.0",
                    "changelog_uri": "https://github.com/rails/rails/releases/tag/v8.0.0",
                    "version_created_at": "2024-11-07T00:00:00Z",
                    "yanked": False,
                    "sha": "newsha",
                }, None, 200
            raise AssertionError(f"unexpected url: {url}")

        with mock.patch.object(cp, "fetch_http_json", side_effect=fake_http):
            rc, out = run_cli(["rubygems", "rails", "--old", "v7.2.0", "--new", "v8.0.0"])

        self.assertEqual(rc, 0)
        self.assertEqual(out["old_version"], "7.2.0")
        self.assertEqual(out["new_version"], "8.0.0")
        self.assertEqual(out["changelog_uri"], "https://github.com/rails/rails/releases/tag/v8.0.0")
        self.assertEqual(out["required_ruby_version"], {"old": ">= 3.1.0", "new": ">= 3.2.0"})
        self.assertIn("required_ruby_version_changed (>= 3.1.0 -> >= 3.2.0)", out["signals"])

        # Platform-only gem fallback & missing version error
        def fake_platform_http(url: str, *, timeout: int = 20):
            if url.endswith("/api/v2/rubygems/sorbet-static/versions/0.6.1.json"):
                return None, "HTTP 404: Not Found", 404
            if url.endswith("/api/v1/versions/sorbet-static.json"):
                return [{"number": "0.6.1", "platform": "x86_64-linux"}], None, 200
            if url.endswith("/api/v2/rubygems/sorbet-static/versions/0.6.1.json?platform=x86_64-linux"):
                return {
                    "version": "0.6.1",
                    "platform": "x86_64-linux",
                    "authors": "Stripe",
                    "ruby_version": ">= 3.0.0",
                    "version_created_at": "2026-01-01T00:00:00Z",
                    "yanked": True,
                    "sha": "platsha",
                }, None, 200
            if url.endswith("/api/v2/rubygems/sorbet-static/versions/9.9.9.json"):
                return None, "HTTP 404: Not Found", 404
            raise AssertionError(f"unexpected url: {url}")

        with mock.patch.object(cp, "fetch_http_json", side_effect=fake_platform_http):
            rc_ok, out_ok = run_cli(["rubygems", "sorbet-static", "--new", "0.6.1"])
            rc_missing, out_missing = run_cli(["rubygems", "sorbet-static", "--new", "9.9.9"])

        self.assertEqual(rc_ok, 0)
        self.assertEqual(out_ok["platform"], "x86_64-linux")
        self.assertIn("yanked", out_ok["signals"])
        self.assertEqual(rc_missing, 1)
        self.assertEqual(out_missing["status"], "error")

    def test_advisories_paginates_skips_withdrawn_and_fails_on_partial_error(self) -> None:
        old_pages = [
            [
                {
                    "ghsa_id": "GHSA-fixed-1",
                    "cve_id": "CVE-2024-0001",
                    "type": "reviewed",
                    "severity": "high",
                    "summary": "Fixed bug",
                    "withdrawn_at": None,
                    "html_url": "https://github.com/advisories/GHSA-fixed-1",
                    "vulnerabilities": [
                        {"package": {"ecosystem": "npm", "name": "express"}, "first_patched_version": "4.21.0"}
                    ],
                },
                {
                    "ghsa_id": "GHSA-withdrawn",
                    "cve_id": "CVE-2024-9999",
                    "type": "reviewed",
                    "severity": "low",
                    "summary": "Withdrawn Advisory",
                    "withdrawn_at": "2025-12-02T15:11:19Z",
                    "html_url": "https://github.com/advisories/GHSA-withdrawn",
                    "vulnerabilities": [],
                },
            ],
            [
                {
                    "ghsa_id": "GHSA-remain-2",
                    "cve_id": "CVE-2024-0002",
                    "type": "reviewed",
                    "severity": "medium",
                    "summary": "Still open",
                    "withdrawn_at": None,
                    "html_url": "https://github.com/advisories/GHSA-remain-2",
                    "vulnerabilities": [
                        {"package": {"ecosystem": "npm", "name": "express"}, "first_patched_version": "4.22.0"}
                    ],
                }
            ],
        ]
        new_pages = [
            [
                {
                    "ghsa_id": "GHSA-withdrawn",
                    "cve_id": "CVE-2024-9999",
                    "type": "reviewed",
                    "severity": "low",
                    "summary": "Withdrawn Advisory",
                    "withdrawn_at": "2025-12-02T15:11:19Z",
                    "html_url": "https://github.com/advisories/GHSA-withdrawn",
                },
                {
                    "ghsa_id": "GHSA-remain-2",
                    "cve_id": "CVE-2024-0002",
                    "type": "reviewed",
                    "severity": "medium",
                    "summary": "Still open",
                    "withdrawn_at": None,
                    "html_url": "https://github.com/advisories/GHSA-remain-2",
                    "vulnerabilities": [
                        {"package": {"ecosystem": "npm", "name": "express"}, "first_patched_version": "4.22.0"}
                    ],
                },
            ]
        ]

        def fake_gh(cmd: list[str], *, timeout: int = 45):
            if "affects=express@4.18.0" in cmd:
                return old_pages, None
            if "affects=express@4.21.2" in cmd:
                return new_pages, None
            raise AssertionError(f"unexpected cmd: {cmd}")

        with mock.patch.object(cp, "run_json_cmd", side_effect=fake_gh):
            rc, out = run_cli(
                ["advisories", "--ecosystem", "npm", "--package", "express", "--old", "4.18.0", "--new", "4.21.2"]
            )

        self.assertEqual(rc, 0)
        self.assertEqual([a["ghsa_id"] for a in out["fixed_by_update"]], ["GHSA-fixed-1"])
        self.assertEqual([a["ghsa_id"] for a in out["remaining_in_new"]], ["GHSA-remain-2"])
        self.assertEqual(out["remaining_in_new"][0]["first_patched_version"], "4.22.0")
        self.assertEqual(out["new_version_only"], [])

        # Partial failure on `new` must NOT report old advisories as fixed!
        def fake_gh_partial_fail(cmd: list[str], *, timeout: int = 45):
            if "affects=express@4.18.0" in cmd:
                return old_pages, None
            return None, "HTTP 502 Bad Gateway"

        with mock.patch.object(cp, "run_json_cmd", side_effect=fake_gh_partial_fail):
            rc_err, out_err = run_cli(
                ["advisories", "--ecosystem", "npm", "--package", "express", "--old", "4.18.0", "--new", "4.21.2"]
            )

        self.assertEqual(rc_err, 1)
        self.assertEqual(out_err["status"], "error")
        self.assertIn("new", out_err["errors"])

        # Single-sided `--old` only must not mark advisories as fixed_by_update
        with mock.patch.object(cp, "run_json_cmd", side_effect=fake_gh):
            rc_old, out_old = run_cli(["advisories", "--ecosystem", "npm", "--package", "express", "--old", "4.18.0"])
        self.assertEqual(rc_old, 0)
        self.assertEqual(out_old["fixed_by_update"], [])
        self.assertEqual(len(out_old["affecting_old"]), 2)

    def test_advisories_normalizes_v_tags_gem_platforms_and_multi_branch_patches(self) -> None:
        seen_affects: list[str] = []

        def fake_gh(cmd: list[str], *, timeout: int = 45):
            affects = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("affects="))
            seen_affects.append(affects)
            if affects == "tj-actions/changed-files@45.0.1":
                return [[{"ghsa_id": "GHSA-act-1", "vulnerabilities": []}]], None
            if affects in ("tj-actions/changed-files@45.0.8", "nokogiri@1.16.5"):
                return [[]], None
            if affects == "nokogiri@1.16.0":
                return [[{"ghsa_id": "GHSA-noko-1", "vulnerabilities": []}]], None
            if affects in ("actionpack@7.2.0", "actionpack@7.2.1", "companion@1.0.0", "companion@1.1.0"):
                return [[{
                    "ghsa_id": "GHSA-multi-1",
                    "vulnerabilities": [
                        {"package": {"ecosystem": "rubygems", "name": "actionpack"}, "first_patched_version": "7.0.8.5"},
                        {"package": {"ecosystem": "rubygems", "name": "actionpack"}, "first_patched_version": "7.2.1.1"},
                        {"package": {"ecosystem": "rubygems", "name": "companion"}, "first_patched_version": None},
                    ],
                }]], None
            if affects == "rails@8.0.0-rc1":
                return [[]], None
            raise AssertionError(f"unexpected affects: {affects}")

        with mock.patch.object(cp, "run_json_cmd", side_effect=fake_gh):
            rc_act, out_act = run_cli([
                "advisories", "--ecosystem", "actions", "--package", "tj-actions/changed-files",
                "--old", "v45.0.1", "--new", "v45.0.8",
            ])
            rc_gem, out_gem = run_cli([
                "advisories", "--ecosystem", "rubygems", "--package", "nokogiri",
                "--old", "1.16.0-x86_64-linux", "--new", "1.16.5-arm64-darwin",
            ])
            _, out_multi = run_cli([
                "advisories", "--ecosystem", "rubygems", "--package", "actionpack",
                "--old", "7.2.0", "--new", "7.2.1",
            ])
            _, out_unpatched = run_cli([
                "advisories", "--ecosystem", "rubygems", "--package", "companion",
                "--old", "1.0.0", "--new", "1.1.0",
            ])
            rc_rc, _ = run_cli([
                "advisories", "--ecosystem", "rubygems", "--package", "rails", "--new", "8.0.0-rc1",
            ])

        self.assertEqual(rc_act, 0)
        self.assertEqual([a["ghsa_id"] for a in out_act["fixed_by_update"]], ["GHSA-act-1"])
        self.assertEqual(rc_gem, 0)
        self.assertEqual(out_gem["old_version"], "1.16.0")
        self.assertEqual(out_gem["new_version"], "1.16.5")
        self.assertEqual([a["ghsa_id"] for a in out_gem["fixed_by_update"]], ["GHSA-noko-1"])
        self.assertEqual(out_gem["new_version_only"], [])
        self.assertEqual(out_multi["remaining_in_new"][0]["first_patched_version"], "7.0.8.5, 7.2.1.1")
        self.assertIsNone(out_unpatched["remaining_in_new"][0]["first_patched_version"])
        self.assertEqual(rc_rc, 0)
        self.assertIn("rails@8.0.0-rc1", seen_affects)


if __name__ == "__main__":
    unittest.main()
