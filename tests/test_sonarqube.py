"""Merged-source and failure propagation checks; no live SonarQube calls."""
from __future__ import annotations

import contextlib
import io
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.sonarqube import (
    ROOT,
    ScanError,
    analyze,
    native_fixture,
    prerequisites,
    qualify,
    retain_failed_verification,
    run_verify_coverage,
    verified_coverage,
)


class LocalSonarTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.remote = base / "remote"
        self.remote.mkdir()
        self.command(self.remote, "init", "-b", "main")
        self.command(self.remote, "config", "user.email", "fixture@example.invalid")
        self.command(self.remote, "config", "user.name", "Synthetic fixture")
        (self.remote / "pyproject.toml").write_text('[project]\nversion = "0.0.1"\n')
        (self.remote / "source.py").write_text("MERGED = True\n")
        (self.remote / "sonar-project.properties").write_text("sonar.projectKey=fixture\n")
        self.command(self.remote, "add", ".")
        self.command(self.remote, "commit", "-m", "merged fixture")
        self.revision = self.command(self.remote, "rev-parse", "HEAD")
        self.root = base / "developer"
        self.command(base, "clone", str(self.remote), str(self.root))
        self.command(self.root, "switch", "-c", "feature/unmerged")
        (self.root / "source.py").write_text("UNMERGED = True\n")
        (self.root / "sonar-project.properties").write_text("sonar.projectKey=fixture\n")
        self.scanner = base / "scanner"
        self.scanner.write_text(
            '#!/usr/bin/env python3\n'
            'import os, pathlib, subprocess, sys\n'
            'assert pathlib.Path("source.py").read_text() == "MERGED = True\\n"\n'
            'sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()\n'
            'assert "-Dsonar.scm.revision=" + sha in sys.argv\n'
            'assert not any(a.startswith("-Dproject.settings=") for a in sys.argv)\n'
            'base = next(pathlib.Path(a.split("=", 1)[1]).resolve() for a in sys.argv if a.startswith("-Dsonar.projectBaseDir="))\n'
            'assert base == pathlib.Path.cwd()\n'
            'assert not any("sonar.branch.name" in a or "sonar.pullrequest" in a for a in sys.argv)\n'
            'assert pathlib.Path("sonar-project.properties").read_text() == "sonar.projectKey=fixture\\n"\n'
            'if os.environ.get("FIXTURE_TASK_REPORT") == "1":\n'
            '    task = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("-Dsonar.scanner.metadataFilePath="))\n'
            '    pathlib.Path(task).write_text("ceTaskId=synthetic\\n")\n'
            'print("synthetic diagnostic " + os.environ["SONAR_TOKEN"])\n'
            'sys.exit(int(os.environ.get("FIXTURE_SCANNER_EXIT", "0")))\n'
        )
        self.scanner.chmod(0o700)
        self.environment = patch.dict(os.environ, {
            "CI": "", "GITHUB_ACTIONS": "", "GITLAB_CI": "", "JENKINS_URL": "",
            "SONAR_SCANNER_JSON_PARAMS": "", "FIXTURE_SCANNER_EXIT": "0", "FIXTURE_TASK_REPORT": "0",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    @staticmethod
    def command(root, *args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL, text=True).strip()

    def scan(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            kwargs.setdefault("coverage", False)
            return analyze(self.root, str(self.scanner), "https://sonar.example.invalid", "synthetic-token", **kwargs)

    def test_dirty_feature_checkout_scans_only_merged_main(self):
        self.assertEqual(self.scan(), 0)
        output = next((self.root / ".sonarqube").iterdir())
        receipt = json.loads((output / "receipt.json").read_text())
        self.assertEqual(receipt["source_commit"], self.revision)
        self.assertFalse(receipt["test_coverage_imported"])
        self.assertNotIn("synthetic-token", (output / "scan.log").read_text())
        self.assertEqual((self.root / "source.py").read_text(), "UNMERGED = True\n")
        self.assertEqual(self.command(self.root, "branch", "--show-current"), "feature/unmerged")

    def test_scanner_failure_is_returned(self):
        os.environ["FIXTURE_SCANNER_EXIT"] = "1"
        self.assertEqual(self.scan(), 1)

    def test_dry_run_needs_no_scanner_or_token(self):
        self.assertEqual(self.scan(dry_run=True), 0)
        self.assertFalse((self.root / ".sonarqube").exists())

    def test_analysis_token_requires_https_even_for_loopback(self):
        with self.assertRaisesRegex(ScanError, "HTTPS"):
            prerequisites(str(self.scanner), "http://localhost:9000", "synthetic-token")

    def test_hosted_ci_is_rejected(self):
        os.environ["GITHUB_ACTIONS"] = "true"
        with self.assertRaisesRegex(ScanError, "local analysis"):
            self.scan()

    def test_scanner_override_environment_is_rejected(self):
        os.environ["SONAR_SCANNER_JSON_PARAMS"] = '{"sonar.branch.name":"feature"}'
        with self.assertRaisesRegex(ScanError, "overrides"):
            self.scan()

    def test_missing_main_is_rejected_without_scanner(self):
        self.command(self.remote, "branch", "-m", "feature-only")
        with self.assertRaisesRegex(ScanError, "main branch"):
            self.scan()

    def coverage_fixture(self):
        directory = self.root / ".verify" / "synthetic" / "coverage"
        directory.mkdir(parents=True)
        reports = {}
        for name, filename, content in (("python", "python.xml", "<coverage/>"),
                                        ("javascript", "lcov.info", "SF:source.js\nDA:1,1\nend_of_record\n")):
            path = directory / filename
            path.write_text(content)
            reports[name] = {"path": str(path.relative_to(self.root)),
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        manifest = {"source_commit": self.revision, "result": "passed", "cleanup": "complete",
                    "tests": {"tests": 1, "failures": 0, "errors": 0, "skipped": 0}, "coverage": reports}
        path = directory.parent / "manifest.json"
        path.write_text(json.dumps(manifest))
        return path, manifest

    def test_verified_reports_require_matching_source_and_successful_cleanup(self):
        path, manifest = self.coverage_fixture()
        _, reports = verified_coverage(self.root, self.revision, path)
        self.assertEqual(set(reports), {"python", "javascript"})
        for field, value in (("source_commit", "foreign-head"), ("result", "failed"), ("cleanup", "pending")):
            bad = {**manifest, field: value}
            path.write_text(json.dumps(bad))
            with self.assertRaises(ScanError):
                verified_coverage(self.root, self.revision, path)

    def test_modified_reports_or_external_paths_are_rejected(self):
        path, manifest = self.coverage_fixture()
        report = self.root / manifest["coverage"]["python"]["path"]
        report.write_text("tampered")
        with self.assertRaisesRegex(ScanError, "digest"):
            verified_coverage(self.root, self.revision, path)
        manifest["coverage"]["python"]["path"] = "../../outside.xml"
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ScanError, "belong"):
            verified_coverage(self.root, self.revision, path)

    def test_skipped_tests_are_not_qualified_coverage(self):
        path, manifest = self.coverage_fixture()
        manifest["tests"]["skipped"] = 1
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ScanError, "no failures"):
            verified_coverage(self.root, self.revision, path)

    def test_empty_or_missing_javascript_lcov_is_rejected(self):
        path, manifest = self.coverage_fixture()
        lcov = self.root / manifest["coverage"]["javascript"]["path"]
        lcov.write_text("", encoding="utf-8")
        manifest["coverage"]["javascript"]["sha256"] = hashlib.sha256(b"").hexdigest()
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ScanError, "missing or differs"):
            verified_coverage(self.root, self.revision, path)

        lcov.unlink()
        with self.assertRaisesRegex(ScanError, "missing or differs"):
            verified_coverage(self.root, self.revision, path)

        without_js = {**manifest, "coverage": {"python": manifest["coverage"]["python"]}}
        path.write_text(json.dumps(without_js))
        with self.assertRaisesRegex(ScanError, "belong"):
            verified_coverage(self.root, self.revision, path)

    def _coverage_contract_repo(self, *, fail_js: bool = False):
        repo = Path(self.temporary.name) / ("contract-fail" if fail_js else "contract-pass")
        repo.mkdir()
        self.command(repo, "init", "-b", "main")
        self.command(repo, "config", "user.email", "fixture@example.invalid")
        self.command(repo, "config", "user.name", "Synthetic fixture")
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "contract-fixture"\nversion = "0.0.1"\n'
            '[tool.coverage.run]\nsource = ["sample_pkg"]\nrelative_files = true\n',
            encoding="utf-8",
        )
        (repo / "sample_pkg").mkdir()
        (repo / "sample_pkg" / "__init__.py").write_text(
            "def add(a, b):\n    return a + b\n",
            encoding="utf-8",
        )
        (repo / "tests").mkdir()
        (repo / "tests" / "test_sample.py").write_text(
            "import os\nfrom sample_pkg import add\n\n"
            "def test_add_and_env():\n"
            "    assert add(2, 3) == 5\n"
            "    assert os.environ.get('RADHOUSE_TEST_HERMES_SOURCE') == '/synthetic/hermes'\n"
            "    assert os.environ.get('HERMES_HOME') == '/synthetic/home'\n"
            "    assert 'SONAR_TOKEN' not in os.environ\n",
            encoding="utf-8",
        )
        static_dir = repo / "src" / "radhouse" / "chat" / "static"
        vendor_dir = static_dir / "vendor"
        vendor_dir.mkdir(parents=True)
        (static_dir / "sample-widget.js").write_text(
            "export function greet(name) { return `hi ${name}`; }\n"
            "export function unused() { return 'never'; }\n",
            encoding="utf-8",
        )
        (vendor_dir / "third-party.js").write_text(
            "export function vendorFn() { return 42; }\n",
            encoding="utf-8",
        )
        site_public = repo / "site" / "public"
        site_public.mkdir(parents=True)
        (site_public / "sample-site.js").write_text(
            "export function siteFlag() { return true; }\n",
            encoding="utf-8",
        )
        (repo / "tests" / "sample.test.mjs").write_text(
            'import assert from "node:assert/strict";\n'
            'import test from "node:test";\n'
            'import { greet } from "../src/radhouse/chat/static/sample-widget.js";\n'
            'import { vendorFn } from "../src/radhouse/chat/static/vendor/third-party.js";\n'
            'import { siteFlag } from "../site/public/sample-site.js";\n'
            'test("sample JS unit test", () => {\n'
            f'  assert.equal(greet("radhouse"), "{"wrong" if fail_js else "hi radhouse"}");\n'
            '  assert.equal(vendorFn(), 42);\n'
            '  assert.equal(siteFlag(), true);\n'
            '});\n',
            encoding="utf-8",
        )
        (repo / "tests" / "sample-browser.mjs").write_text(
            'import { mkdir, readFile, writeFile } from "node:fs/promises";\n'
            'import { join } from "node:path";\n'
            'const dir = process.env.RADHOUSE_COVERAGE_DIR;\n'
            'if (!dir) throw new Error("Missing RADHOUSE_COVERAGE_DIR");\n'
            'const source = await readFile(new URL("../src/radhouse/chat/static/sample-widget.js", import.meta.url), "utf8");\n'
            'await mkdir(dir, { recursive: true });\n'
            'const entry = {\n'
            '  url: "/workspace-assets/sample-widget.js",\n'
            '  source,\n'
            '  functions: [{\n'
            '    functionName: "",\n'
            '    isBlockCoverage: true,\n'
            '    ranges: [{ startOffset: 0, endOffset: source.length, count: 1 }],\n'
            '  }],\n'
            '};\n'
            'await writeFile(join(dir, "browser.json"), JSON.stringify({ result: [entry] }));\n',
            encoding="utf-8",
        )
        (repo / "scripts").mkdir()
        shutil.copyfile(ROOT / "package.json", repo / "package.json")
        shutil.copyfile(ROOT / "scripts" / "coverage-report.mjs", repo / "scripts" / "coverage-report.mjs")
        (repo / "node_modules").symlink_to(ROOT / "node_modules")
        self.command(repo, "add", "pyproject.toml", "package.json", "sample_pkg", "src", "site", "scripts", "tests")
        self.command(repo, "commit", "-m", "synthetic coverage contract fixture")
        return repo, self.command(repo, "rev-parse", "HEAD")

    def test_run_verify_coverage_and_verified_coverage_end_to_end_unmocked(self):
        repo, revision = self._coverage_contract_repo(fail_js=False)
        stdout = io.StringIO()
        with patch.dict(os.environ, {
            "SONAR_TOKEN": "synthetic-secret",
            "RADHOUSE_TEST_HERMES_SOURCE": "/synthetic/hermes",
            "HERMES_HOME": "/synthetic/home",
        }):
            with contextlib.redirect_stdout(stdout):
                exit_code = run_verify_coverage(repo, browser_scripts=("tests/sample-browser.mjs",))
        self.assertEqual(exit_code, 0)
        locators = [
            line.removeprefix("Sanitized run manifest: ")
            for line in stdout.getvalue().splitlines()
            if line.startswith("Sanitized run manifest: ")
        ]
        self.assertEqual(len(locators), 1)
        manifest_path = repo / locators[0]
        manifest, reports = verified_coverage(repo, revision, manifest_path)
        self.assertEqual(manifest["result"], "passed")
        self.assertEqual(manifest["tests"], {"tests": 1, "failures": 0, "errors": 0, "skipped": 0})
        self.assertEqual(set(reports), {"python", "javascript"})
        self.assertGreater(reports["python"].stat().st_size, 0)
        self.assertGreater(reports["javascript"].stat().st_size, 0)
        lcov_text = reports["javascript"].read_text(encoding="utf-8")
        self.assertIn("SF:src/radhouse/chat/static/sample-widget.js", lcov_text)
        self.assertIn("SF:site/public/sample-site.js", lcov_text)
        self.assertNotIn("vendor", lcov_text)

    def test_run_verify_coverage_fails_cleanly_when_js_tests_fail_unmocked(self):
        repo, revision = self._coverage_contract_repo(fail_js=True)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.dict(os.environ, {
            "RADHOUSE_TEST_HERMES_SOURCE": "/synthetic/hermes",
            "HERMES_HOME": "/synthetic/home",
        }):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = run_verify_coverage(repo, browser_scripts=("tests/sample-browser.mjs",))
        self.assertNotEqual(exit_code, 0)
        locators = [
            line.removeprefix("Sanitized run manifest: ")
            for line in stdout.getvalue().splitlines()
            if line.startswith("Sanitized run manifest: ")
        ]
        self.assertEqual(len(locators), 1)
        manifest_path = repo / locators[0]
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["result"], "failed")
        self.assertFalse((manifest_path.parent / "coverage" / "lcov.info").exists())
        self.assertNotIn("javascript", manifest["coverage"])
        with self.assertRaisesRegex(ScanError, "passing verification"):
            verified_coverage(repo, revision, manifest_path)

    def test_failed_qualification_prevents_scanner_execution(self):
        with patch("scripts.sonarqube.qualify", side_effect=ScanError("fixture failed")):
            with self.assertRaisesRegex(ScanError, "fixture failed"):
                self.scan(coverage=True)
        output = next((self.root / ".sonarqube").iterdir())
        self.assertFalse((output / "scan.log").exists())
        self.assertFalse(json.loads((output / "receipt.json").read_text())["test_coverage_imported"])

    def test_qualification_copies_bound_reports_and_withholds_analysis_token(self):
        path, _ = self.coverage_fixture()
        output = self.root / "proof"
        output.mkdir()
        def run(args, **kwargs):
            self.assertNotIn("SONAR_TOKEN", kwargs["env"])
            locator = f"Sanitized run manifest: {path.relative_to(self.root)}\n"
            return subprocess.CompletedProcess(args, 0, locator, "")
        with patch.dict(os.environ, {"SONAR_TOKEN": "synthetic-secret"}):
            fixture = contextlib.nullcontext(({}, {"source_commit": "synthetic-upstream"}))
            with patch("scripts.sonarqube.native_fixture", return_value=fixture):
                with patch("scripts.sonarqube.subprocess.run", side_effect=run):
                    reports, evidence = qualify(self.root, self.revision, output)
        self.assertEqual(evidence["tests"]["tests"], 1)
        self.assertEqual(evidence["native_fixture"]["source_commit"], "synthetic-upstream")
        self.assertTrue((output / "verification.json").is_file())
        for report in reports.values():
            self.assertEqual(report.parent, output)
            self.assertTrue(report.is_file())

    def test_failed_qualification_retains_only_typed_fixture_diagnostics(self):
        path, manifest = self.coverage_fixture()
        manifest.update(result="failed", tests={"tests": 2, "failures": 2, "errors": 0, "skipped": 0},
                        private_value="synthetic-private-value")
        path.write_text(json.dumps(manifest))
        (path.parent / "pytest.xml").write_text(
            '<testsuites><testsuite><testcase classname="tests.test_fixture" '
            'name="test_boundary[synthetic-private-value]"><failure message="synthetic-private-value">'
            'synthetic-private-value</failure></testcase>'
            '<testcase classname="tests.test_fixture" name="test_é">'
            '<failure>synthetic-private-value</failure></testcase></testsuite></testsuites>')
        output = self.root / "proof"
        output.mkdir()
        def run(args, **kwargs):
            code = 1 if "--verify-coverage" in args else 0
            return subprocess.CompletedProcess(args, code,
                f"Sanitized run manifest: {path.relative_to(self.root)}\n", "synthetic-private-value")
        fixture = contextlib.nullcontext(({}, {}))
        with patch("scripts.sonarqube.native_fixture", return_value=fixture):
            with patch("scripts.sonarqube.subprocess.run", side_effect=run):
                with self.assertRaisesRegex(ScanError, "no analysis submitted"):
                    qualify(self.root, self.revision, output)
        raw = (output / "failed-verification.json").read_text()
        details = json.loads(raw)
        self.assertEqual(details["state"], "retained")
        self.assertEqual(details["tests"], manifest["tests"])
        self.assertTrue(details["cleanup_complete"])
        self.assertEqual(details["failed_tests"], ["tests.test_fixture.test_boundary"])
        self.assertNotIn("synthetic-private-value", raw)

    def test_failure_diagnostics_reject_external_manifest_and_report_symlinks(self):
        path, _ = self.coverage_fixture()
        output = self.root / "proof"
        output.mkdir()
        outside = self.root.parent / "outside.xml"
        outside.write_text('<testsuites/>')
        (path.parent / "pytest.xml").symlink_to(outside)
        for locator in (str(outside), "../outside.xml", str(path.relative_to(self.root))):
            retain_failed_verification(self.root, output, f"Sanitized run manifest: {locator}\n")
            details = json.loads((output / "failed-verification.json").read_text())
            self.assertEqual(details["state"], "unavailable")
            self.assertNotIn("failed_tests", details)
        path.unlink()
        path.symlink_to(outside)
        retain_failed_verification(self.root, output, f"Sanitized run manifest: {path.relative_to(self.root)}\n")
        self.assertEqual(json.loads((output / "failed-verification.json").read_text())["state"], "unavailable")

    def test_missing_or_malformed_failure_reports_do_not_hide_gate_failure(self):
        path, _ = self.coverage_fixture()
        output = self.root / "proof"
        output.mkdir()
        for data in (None, "invalid xml"):
            if data is not None:
                (path.parent / "pytest.xml").write_text(data)
            retain_failed_verification(self.root, output, f"Sanitized run manifest: {path.relative_to(self.root)}\n")
            details = json.loads((output / "failed-verification.json").read_text())
            self.assertEqual(details["state"], "unavailable")
            self.assertTrue(details["cleanup_complete"])

    def native_lock(self, revision):
        directory = self.root / "runtime/hermes"
        directory.mkdir(parents=True)
        (directory / "source-lock.json").write_text(json.dumps({"upstream_commit": revision}))

    def test_native_fixture_uses_pinned_source_and_isolated_home_then_cleans_up(self):
        self.native_lock(self.revision)
        (self.remote / "source.py").write_text("LATER = True\n")
        self.command(self.remote, "commit", "-am", "later upstream")
        environment = {**os.environ, "SONAR_TOKEN": "synthetic-secret",
                       "HERMES_HOME": "/synthetic-owner-profile", "PYTHONPATH": "/foreign-source"}
        with native_fixture(self.root, environment, remote=str(self.remote)) as (env, evidence):
            source = Path(env["RADHOUSE_TEST_HERMES_SOURCE"])
            home = Path(env["HERMES_HOME"])
            self.assertEqual(self.command(source, "rev-parse", "HEAD"), self.revision)
            self.assertEqual((source / "source.py").read_text(), "MERGED = True\n")
            self.assertFalse(source.is_relative_to(self.root))
            self.assertEqual(list(home.iterdir()), [])
            self.assertEqual(home.stat().st_mode & 0o777, 0o700)
            self.assertNotIn("SONAR_TOKEN", env)
            self.assertNotIn("/foreign-source", env["PYTHONPATH"])
            self.assertEqual(evidence["source_commit"], self.revision)
        self.assertFalse(source.exists())
        self.assertFalse(home.exists())
        self.assertEqual(environment["HERMES_HOME"], "/synthetic-owner-profile")

    def test_native_fixture_rejects_non_commit_pin_before_fetch(self):
        self.native_lock("main")
        with patch("scripts.sonarqube.subprocess.run") as run:
            with contextlib.ExitStack() as cleanup:
                fixture = native_fixture(self.root, {})
                with self.assertRaisesRegex(ScanError, "full pinned"):
                    cleanup.enter_context(fixture)
        run.assert_not_called()

    def test_native_fixture_cleans_up_after_qualification_exception(self):
        self.native_lock(self.revision)
        source = None
        def failed_verification():
            nonlocal source
            with native_fixture(self.root, os.environ, remote=str(self.remote)) as (env, _):
                source = Path(env["RADHOUSE_TEST_HERMES_SOURCE"])
                raise RuntimeError("synthetic failure")
        with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
            failed_verification()
        self.assertFalse(source.exists())

    def test_native_fixture_rejects_upstream_mutation_during_verification(self):
        self.native_lock(self.revision)
        with contextlib.ExitStack() as cleanup:
            fixture = native_fixture(self.root, os.environ, remote=str(self.remote))
            env, _ = cleanup.enter_context(fixture)
            source = Path(env["RADHOUSE_TEST_HERMES_SOURCE"])
            (source / "source.py").write_text("CHANGED = True\n")
            with self.assertRaisesRegex(ScanError, "changed during verification"):
                cleanup.close()
        self.assertFalse(source.exists())

    def test_main_moving_after_tests_prevents_submission(self):
        def move_main(*args):
            (self.remote / "source.py").write_text("MERGED = False\n")
            self.command(self.remote, "add", ".")
            self.command(self.remote, "commit", "-m", "new merged fixture")
            return {"python": self.root / "python.xml", "javascript": self.root / "lcov.info"}, {}
        with patch("scripts.sonarqube.qualify", side_effect=move_main):
            with self.assertRaisesRegex(ScanError, "moved"):
                self.scan(coverage=True)
        output = next((self.root / ".sonarqube").iterdir())
        self.assertFalse((output / "scan.log").exists())

    def coverage_receipt(self, *, scanner_exit, uploaded):
        os.environ["FIXTURE_SCANNER_EXIT"] = str(scanner_exit)
        os.environ["FIXTURE_TASK_REPORT"] = "1" if uploaded else "0"
        reports = {"python": self.root / "python.xml", "javascript": self.root / "lcov.info"}
        with patch("scripts.sonarqube.qualify", return_value=(reports, {})):
            self.assertEqual(self.scan(coverage=True), scanner_exit)
        output = next((self.root / ".sonarqube").iterdir())
        return json.loads((output / "receipt.json").read_text())

    def test_failed_scanner_before_upload_never_claims_imported_coverage(self):
        receipt = self.coverage_receipt(scanner_exit=1, uploaded=False)
        self.assertFalse(receipt["report_submitted"])
        self.assertFalse(receipt["test_coverage_submitted"])
        self.assertFalse(receipt["test_coverage_imported"])

    def test_submitted_analysis_failure_does_not_confirm_import(self):
        receipt = self.coverage_receipt(scanner_exit=3, uploaded=True)
        self.assertTrue(receipt["report_submitted"])
        self.assertTrue(receipt["test_coverage_submitted"])
        self.assertFalse(receipt["test_coverage_imported"])

    def test_successful_scanner_with_submission_confirms_import(self):
        receipt = self.coverage_receipt(scanner_exit=0, uploaded=True)
        self.assertTrue(receipt["report_submitted"])
        self.assertTrue(receipt["test_coverage_submitted"])
        self.assertTrue(receipt["test_coverage_imported"])

    def test_scanner_zero_exit_without_upload_does_not_confirm_import(self):
        receipt = self.coverage_receipt(scanner_exit=0, uploaded=False)
        self.assertFalse(receipt["test_coverage_imported"])


if __name__ == "__main__":
    unittest.main()
