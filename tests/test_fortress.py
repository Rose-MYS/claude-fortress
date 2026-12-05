"""Cross-platform stdlib regression tests for claude-fortress (zero third-party deps)."""
import hashlib
import json
import os
import pathlib
import py_compile
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
ASSETS = ROOT / "assets"
REFS = ROOT / "references"
IS_WINDOWS = os.name == "nt"


class TestStaticIntegrity(unittest.TestCase):
    def test_all_json_files_valid(self):
        json_files = sorted(ROOT.rglob("*.json"))
        self.assertGreaterEqual(len(json_files), 6)
        for path in json_files:
            with self.subTest(file=str(path.relative_to(ROOT))):
                json.loads(path.read_text(encoding="utf-8"))

    def test_all_python_files_compile(self):
        py_files = sorted(SCRIPTS.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 2)
        for path in py_files:
            with self.subTest(file=path.name):
                py_compile.compile(str(path), doraise=True)

    def test_node_esm_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        for path in sorted(SCRIPTS.glob("*.mjs")):
            with self.subTest(file=path.name):
                res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_shell_scripts_posix_syntax(self):
        sh = shutil.which("sh")
        if not sh or IS_WINDOWS:
            self.skipTest("POSIX sh syntax check runs on Linux/macOS")
        for path in sorted(SCRIPTS.glob("*.sh")) + sorted(ASSETS.glob("*.init")):
            with self.subTest(file=path.name):
                res = subprocess.run([sh, "-n", str(path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_powershell_ast_syntax(self):
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            self.skipTest("PowerShell not installed")
        cmd = (
            "$errs = @(); "
            f"Get-ChildItem -LiteralPath '{SCRIPTS}' -Filter '*.ps1' | ForEach-Object {{ "
            "$t=$null; $e=$null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$t,[ref]$e); "
            "if ($e.Count) { $errs += \"$($_.Name): $($e.Count)\" } "
            "}; if ($errs.Count) { Write-Error ($errs -join '; '); exit 1 }"
        )
        res = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_markdown_relative_links_exist(self):
        link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
        broken = []
        total = 0
        for path in sorted(ROOT.rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            for match in link_re.finditer(text):
                target = match.group(1).strip().split()[0]
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                rel_part = target.split("#")[0]
                if not rel_part:
                    continue
                total += 1
                if not (path.parent / rel_part).resolve().exists():
                    broken.append((str(path.relative_to(ROOT)), target))
        self.assertGreater(total, 50)
        self.assertEqual(broken, [], f"Broken local links: {broken}")

    def test_references_en_zh_parity(self):
        zh = {p.name for p in REFS.glob("*.md")}
        en = {p.name for p in (REFS / "en").glob("*.md")}
        self.assertEqual(zh, en, f"Parity diff: {sorted(zh ^ en)}")

    def test_zero_pii_and_secrets(self):
        patterns = {
            "email": re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"),
            "secret": re.compile(r"(?:sk-ant-|ghp_|gho_|AIza[0-9A-Za-z\-_]{20,}|AKIA[0-9A-Z]{16})"),
            "personal_path": re.compile(r"(?:[A-Za-z]:\\Users\\(?!<)|D:\\Claude|/Users/(?!<)[a-zA-Z0-9_-]+)"),
        }
        leaks = []
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.name == "test_fortress.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for kind, pat in patterns.items():
                hits = pat.findall(text)
                if hits:
                    leaks.append((kind, str(path.relative_to(ROOT)), hits[:3]))
        self.assertEqual(leaks, [], f"Potential PII/secret leaks: {leaks}")


class TestOfflineFailClosedAndTooling(unittest.TestCase):
    def test_to_md_convert_cache_force_and_security(self):
        to_md = SCRIPTS / "to_md.py"
        with tempfile.TemporaryDirectory(prefix="cf_test_tomd_") as td:
            lab = pathlib.Path(td)
            src = lab / "src"
            out = lab / "out"
            src.mkdir()
            (src / "sample.txt").write_text("Hello Claude Fortress\n", encoding="utf-8")

            r1 = subprocess.run([sys.executable, str(to_md), str(src), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("CONVERTED", r1.stdout)

            r2 = subprocess.run([sys.executable, str(to_md), str(src), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("CACHED", r2.stdout)

            r3 = subprocess.run([sys.executable, str(to_md), str(src), "--out", str(out), "--force"], capture_output=True, text=True)
            self.assertEqual(r3.returncode, 0, r3.stderr)
            self.assertIn("CONVERTED", r3.stdout)

            # Reject input inside --out
            r_in_out = subprocess.run([sys.executable, str(to_md), str(out), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(r_in_out.returncode, 2)

            # Reject parent traversal
            r_trav = subprocess.run([sys.executable, str(to_md), str(src / ".." / "src"), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(r_trav.returncode, 2)

    @unittest.skipUnless(IS_WINDOWS, "Windows-only Route A1 & B script tests")
    def test_route_a1_launcher_rejects_unavailable_proxy(self):
        res = subprocess.run(
            [sys.executable, str(SCRIPTS / "route-a1-browser-launcher.py"),
             str(ASSETS / "route-a1-nodes.example.json"), "taipei"],
            capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn("REFUSED:", res.stderr)

    @unittest.skipUnless(IS_WINDOWS, "Windows-only Chromium profile handling")
    def test_route_a1_recovers_omitted_new_tab_preference_on_relaunch(self):
        launcher = runpy.run_path(str(SCRIPTS / "route-a1-browser-launcher.py"))
        with tempfile.TemporaryDirectory(prefix="cf_test_a1_profile_") as td:
            profile = pathlib.Path(td)
            preferences = profile / "Default" / "Preferences"
            configure = launcher["configure_preferences"]
            configure(profile)
            original = json.loads(preferences.read_text(encoding="utf-8"))
            self.assertEqual(original["session"]["restore_on_startup"], 5)

            for session in ({}, {"startup_urls": []}, None):
                with self.subTest(session=session):
                    edited = {"webrtc": original["webrtc"], "unrelated": {"keep": True}}
                    if session is not None:
                        edited["session"] = session.copy()
                    preferences.write_text(json.dumps(edited), encoding="utf-8")
                    configure(profile)
                    expected = {**edited, "session": {**(session or {}), "restore_on_startup": 5}}
                    self.assertEqual(json.loads(preferences.read_text(encoding="utf-8")), expected)
                    repaired = preferences.read_bytes()
                    configure(profile)
                    self.assertEqual(preferences.read_bytes(), repaired)

    @unittest.skipUnless(IS_WINDOWS, "Windows-only Chromium profile handling")
    def test_route_a1_refuses_unsafe_startup_or_webrtc_preferences(self):
        launcher = runpy.run_path(str(SCRIPTS / "route-a1-browser-launcher.py"))
        policy = {"ip_handling_policy": "disable_non_proxied_udp"}
        cases = (
            ({"restore_on_startup": 1}, policy, "startup preference"),
            ({"restore_on_startup": 4}, policy, "startup preference"),
            ({"restore_on_startup": None}, policy, "startup preference"),
            ({"startup_urls": ["https://example.invalid/"]}, policy, "startup preference"),
            ({}, {}, "WebRTC preference"),
            ({}, {**policy, "ip_handling_urls": ["https://example.invalid/"]}, "WebRTC preference"),
        )
        with tempfile.TemporaryDirectory(prefix="cf_test_a1_profile_") as td:
            profile = pathlib.Path(td)
            preferences = profile / "Default" / "Preferences"
            launcher["configure_preferences"](profile)
            for session, rtc, error in cases:
                with self.subTest(session=session, rtc=rtc):
                    raw = json.dumps({"session": session, "webrtc": rtc}).encode("utf-8")
                    preferences.write_bytes(raw)
                    with self.assertRaisesRegex(launcher["GateError"], error):
                        launcher["configure_preferences"](profile)
                    self.assertEqual(preferences.read_bytes(), raw)

    @unittest.skipUnless(IS_WINDOWS, "Windows-only GPO & collaboration script tests")
    def test_route_b_gpo_setup_rejects_placeholder_config(self):
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(SCRIPTS / "guest-gpo-setup.ps1"),
             "-ConfigPath", str(ASSETS / "route-b-config.example.json"), "-Mode", "DryRun"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(res.returncode, 0)

    @unittest.skipUnless(IS_WINDOWS, "Windows-only collaboration script tests")
    def test_scaffold_and_check_handoff_roundtrip(self):
        git_exe = shutil.which("git")
        self.assertIsNotNone(git_exe)
        with tempfile.TemporaryDirectory(prefix="cf_test_collab_") as td:
            share = pathlib.Path(td)
            job = share / "projects" / "20261128-测试作业"
            job.mkdir(parents=True)

            r_scaf = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(SCRIPTS / "scaffold-projects.ps1"),
                 "-ShareRoot", str(share), "-InitGit", "-GitExe", git_exe],
                capture_output=True, text=True,
            )
            self.assertEqual(r_scaf.returncode, 0, r_scaf.stderr)

            # Unfilled template must fail
            r_tpl = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(SCRIPTS / "check-handoff.ps1"), "-ShareRoot", str(share), "-Strict"],
                capture_output=True, text=True,
            )
            self.assertEqual(r_tpl.returncode, 1)

            # Valid 7-section handoff must pass
            valid = (
                "# 测试\n\n## 一句话\n测试。\n\n## 当前状态\n进行中。\n\n## 先读什么\n本文件。\n\n"
                "## 怎么运行 / 复现\n无。\n\n## 待办与未决\n无。\n\n## 注意事项\n无。\n\n## 变更记录\n2026-11-28。\n"
            )
            (job / "交接文档.md").write_text(valid, encoding="utf-8")
            r_ok = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(SCRIPTS / "check-handoff.ps1"), "-ShareRoot", str(share), "-Strict"],
                capture_output=True, text=True,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)


if __name__ == "__main__":
    unittest.main()


def _load_level_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("fortress_level", SCRIPTS / "fortress_level.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestFortressLevels(unittest.TestCase):
    """Fortress Level spec (assets/levels.json) and the host-side reference calculator."""

    @classmethod
    def setUpClass(cls):
        cls.levels = json.loads((ASSETS / "levels.json").read_text(encoding="utf-8"))
        cls.mod = _load_level_module()

    def _profile_checks(self, prof):
        out = {}
        for entries in prof["requires"].values():
            for entry in entries:
                if isinstance(entry, str):
                    out[entry] = None
                else:
                    out[entry["check"]] = entry["when"]
        return out

    def test_levels_json_is_self_consistent(self):
        lv = self.levels
        level_ids = [x["id"] for x in lv["levels"]]
        self.assertEqual(level_ids, ["L0", "L1", "L2", "L3"])
        for cid, c in lv["checks"].items():
            with self.subTest(check=cid):
                self.assertIn(c["tier"], {"A", "B", "C"})
                self.assertTrue((ROOT / c["ref"]).exists(), c["ref"])
        for name, prof in lv["profiles"].items():
            with self.subTest(profile=name):
                keys = list(prof["requires"])
                self.assertEqual(keys, level_ids[: len(keys)], "levels must be contiguous from L0")
                self.assertEqual(prof["max_level"], keys[-1])
                for cid, cond in self._profile_checks(prof).items():
                    self.assertIn(cid, lv["checks"])
                    if cond is not None:
                        self.assertIn(cond, lv["conditions"])

    def _matrix(self, path, header_marker):
        lines = path.read_text(encoding="utf-8").splitlines()
        start = next(i for i, l in enumerate(lines) if l.startswith("|") and header_marker in l)
        rows = []
        for line in lines[start + 2:]:
            if not line.startswith("|"):
                break
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")][1:])
        self.assertEqual(len(rows), 6, f"{path.name}: expected 6 matrix rows")
        return rows

    def test_levels_match_preflight_matrix(self):
        """levels.json must not drift from the S1→S2 applicability matrix in references/01 (ZH and EN)."""
        vocab = {
            "zh": (REFS / "01-route-selection-and-preflight.md", "A1（Web",
                   {"必测": "required", "`not_applicable`": "na", "推荐": "any", "按宿主": "any", "改为应用层": "app"}),
            "en": (REFS / "en" / "01-route-selection-and-preflight.md", "A1 (Web",
                   {"Required": "required", "`not_applicable`": "na", "Recommended": "any", "Per host": "any", "App-level equivalent": "app"}),
        }
        system_drills = {"cold_boot", "reload_failure", "entry_loss", "management_ssh"}
        for lang, (path, marker, words) in vocab.items():
            rows = self._matrix(path, marker)
            for name, prof in self.levels["profiles"].items():
                present = self._profile_checks(prof)
                col = prof["matrix_column"]
                for cid, c in self.levels["checks"].items():
                    if c["matrix_row"] is None:
                        continue
                    cell = rows[c["matrix_row"]][col]
                    kind = next((v for k, v in words.items() if cell.startswith(k)), None)
                    with self.subTest(lang=lang, profile=name, check=cid):
                        self.assertIsNotNone(kind, f"unrecognised matrix cell: {cell}")
                        if kind == "app":
                            expect = cid == "app_fail_closed"
                        elif c["matrix_row"] == 4 and kind == "required":
                            expect = cid in system_drills
                        elif kind == "required":
                            expect = True
                        elif kind == "na":
                            expect = False
                        else:
                            continue
                        self.assertEqual(cid in present, expect, f"matrix says {cell!r}")

    def test_shared_level_vectors(self):
        cases = json.loads((ROOT / "tests" / "fixtures" / "levels" / "cases.json").read_text(encoding="utf-8"))["cases"]
        self.assertGreaterEqual(len(cases), 12)
        for case in cases:
            with self.subTest(case=case["name"]):
                res = self.mod.evaluate(case["evidence"], self.levels, self.mod.parse_utc(case["now"]),
                                        case.get("current_config_sha256"))
                exp = case["expect"]
                self.assertEqual(res["valid"], exp["valid"], res["errors"])
                if not exp["valid"]:
                    self.assertTrue(any(exp["error_contains"] in e for e in res["errors"]), res["errors"])
                    continue
                self.assertEqual(res["level"], exp["level"])
                self.assertEqual(res["attested"], exp["attested"])
                self.assertEqual(res["expired"], exp["expired"])
                if "expires_utc" in exp:
                    self.assertEqual(res["expires_utc"], exp["expires_utc"])
                if "config_changed" in exp:
                    self.assertEqual(res["config_changed"], exp["config_changed"])
                nxt = res["missing_for_next"][0] if res["missing_for_next"] else None
                if exp["next"] is None:
                    self.assertIsNone(nxt)
                else:
                    self.assertEqual({"level": nxt["level"], "check": nxt["check"]}, exp["next"])

    def test_evidence_v3_example_and_cli(self):
        example = ASSETS / "evidence-v3.example.json"
        data = json.loads(example.read_text(encoding="utf-8"))
        self.assertEqual(set(data["checks"]), set(self.levels["checks"]), "example must list every check")
        res = self.mod.evaluate(data, self.levels)
        self.assertTrue(res["valid"], res["errors"])
        self.assertIsNone(res["level"], "the shipped example must not claim any level")
        cli = subprocess.run([sys.executable, str(SCRIPTS / "fortress_level.py"), str(example), "--json"],
                             capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertIsNone(json.loads(cli.stdout)["level"])
        with tempfile.TemporaryDirectory() as tmp:
            bad = pathlib.Path(tmp) / "bad.json"
            bad.write_text(json.dumps({**data, "schema_version": 2}), encoding="utf-8")
            cli = subprocess.run([sys.executable, str(SCRIPTS / "fortress_level.py"), str(bad)],
                                 capture_output=True, text=True)
            self.assertEqual(cli.returncode, 2)


class TestEvidenceReportPage(unittest.TestCase):
    """assets/evidence-report.html must embed the current levels.json and agree with fortress_level.py."""

    PAGE = ASSETS / "evidence-report.html"

    def _script(self, script_id):
        text = self.PAGE.read_text(encoding="utf-8")
        m = re.search(r'<script[^>]*id="%s"[^>]*>(.*?)</script>' % re.escape(script_id), text, re.S)
        self.assertIsNotNone(m, f"missing <script id={script_id}>")
        return m.group(1)

    def test_embedded_levels_match_assets(self):
        embedded = json.loads(self._script("levels-data"))
        self.assertEqual(embedded, json.loads((ASSETS / "levels.json").read_text(encoding="utf-8")),
                         "re-embed assets/levels.json into evidence-report.html")

    def test_page_is_offline(self):
        text = self.PAGE.read_text(encoding="utf-8")
        for needle in ("fetch(", "XMLHttpRequest", "WebSocket", "<script src", "<link rel=\"stylesheet\"", "import("):
            self.assertNotIn(needle, text, f"report page must stay offline: found {needle}")

    def test_js_engine_matches_python_on_shared_vectors(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        mod = _load_level_module()
        levels = json.loads((ASSETS / "levels.json").read_text(encoding="utf-8"))
        cases = json.loads((ROOT / "tests" / "fixtures" / "levels" / "cases.json").read_text(encoding="utf-8"))["cases"]
        with tempfile.TemporaryDirectory() as tmp:
            engine = pathlib.Path(tmp) / "engine.js"
            engine.write_text(self._script("fortress-level-engine"), encoding="utf-8")
            runner = pathlib.Path(tmp) / "run.js"
            runner.write_text(
                "const FL = require(process.argv[2]);\n"
                "const fs = require('fs');\n"
                "const levels = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));\n"
                "const cases = JSON.parse(fs.readFileSync(process.argv[4], 'utf8')).cases;\n"
                "const out = cases.map(c => FL.evaluate(c.evidence, levels, FL.parseUtc(c.now).ms,"
                " c.current_config_sha256 === undefined ? null : c.current_config_sha256));\n"
                "process.stdout.write(JSON.stringify(out));\n",
                encoding="utf-8")
            res = subprocess.run([node, str(runner), str(engine), str(ASSETS / "levels.json"),
                                  str(ROOT / "tests" / "fixtures" / "levels" / "cases.json")],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(res.returncode, 0, res.stderr)
            js_results = json.loads(res.stdout)
        keys = ("valid", "profile", "level", "max_level", "missing_for_next", "attested", "expires_utc", "expired", "config_changed")
        for case, js in zip(cases, js_results):
            py = mod.evaluate(case["evidence"], levels, mod.parse_utc(case["now"]), case.get("current_config_sha256"))
            with self.subTest(case=case["name"]):
                self.assertEqual({k: js[k] for k in keys}, {k: py[k] for k in keys})
                self.assertEqual(bool(js["errors"]), bool(py["errors"]))
                if not case["expect"]["valid"]:
                    self.assertTrue(any(case["expect"]["error_contains"] in e for e in js["errors"]), js["errors"])

    def test_shared_merge_vectors(self):
        mod = _load_level_module()
        levels = json.loads((ASSETS / "levels.json").read_text(encoding="utf-8"))
        vectors = json.loads((ROOT / "tests/fixtures/levels/merge_cases.json").read_text(encoding="utf-8"))
        documents = {name: {**vectors["defaults"], **ev} for name, ev in vectors["documents"].items()}
        now = mod.parse_utc(vectors["now"])
        py_results, inputs_for_js = [], []
        for case in vectors["cases"]:
            with self.subTest(case=case["name"]):
                inputs = [documents[name] for name in case["inputs"]]
                merged, errors = mod.merge_evidence(inputs)
                config, rating = None, None
                if "error" in case:
                    self.assertIsNone(merged)
                    self.assertEqual(errors, [case["error"]])
                else:
                    self.assertEqual(errors, [])
                    self.assertEqual(mod.merge_evidence(list(reversed(inputs))), (merged, []))
                    ordered = sorted(inputs, key=lambda ev: ev["request_id"])
                    self.assertEqual(merged["sources"], [
                        {key: ev[key] for key in ("request_id", "target_alias", "config_sha256", "captured_utc")}
                        for ev in ordered
                    ])
                    ids = "\n".join(ev["request_id"] for ev in ordered)
                    hashes = "\n".join(sorted(ev["config_sha256"] for ev in inputs))
                    self.assertEqual(merged["request_id"], hashlib.sha256(ids.encode("utf-8")).hexdigest()[:32])
                    self.assertEqual(merged["config_sha256"], hashlib.sha256(hashes.encode("utf-8")).hexdigest())
                    self.assertEqual(merged["target_alias"], "+".join(ev["target_alias"] for ev in ordered))
                    self.assertEqual(merged["captured_utc"], "2026-11-28T12:00:00.005Z")
                    self.assertEqual(merged["conditions"], {"browser_used": True, "remote_management": True})
                    self.assertIsNone(merged["level_claimed"])
                    self.assertEqual(merged["private_evidence_reference"], "<PRIVATE_EVIDENCE_PATH>")
                    for cid, source in case.get("checks_from", {}).items():
                        item = documents[source]["checks"][cid]
                        note = f"[from {documents[source]['target_alias']}] " + item.get("note", "")
                        self.assertEqual(merged["checks"][cid], {**item, "note": note})

                    config = case["current_config"]
                    if config == "merged":
                        config = merged["config_sha256"]
                    elif config in documents:
                        config = documents[config]["config_sha256"]
                    rating = mod.evaluate(merged, levels, now, config)
                    self.assertTrue(rating["valid"], rating["errors"])
                    self.assertEqual(rating["profile"], "B")
                    self.assertEqual(rating["level"], case["level"])
                    self.assertEqual(rating["config_changed"], case["config_changed"])
                inputs_for_js.append({"inputs": inputs, "config": config})
                py_results.append({"merged": merged, "errors": errors, "rating": rating})

        node = shutil.which("node")
        if node:
            with tempfile.TemporaryDirectory() as tmp:
                engine = pathlib.Path(tmp) / "engine.js"
                engine.write_text(self._script("fortress-level-engine"), encoding="utf-8")
                runner = """
                    const FL = require(process.argv[1]);
                    const fs = require('node:fs');
                    const {levels, now, cases} = JSON.parse(fs.readFileSync(0, 'utf8'));
                    const out = cases.map(({inputs, config}) => {
                        const {merged, errors} = FL.mergeEvidence(inputs);
                        const rating = merged ? FL.evaluate(merged, levels, FL.parseUtc(now).ms, config) : null;
                        return {merged, errors, rating};
                    });
                    process.stdout.write(JSON.stringify(out));
                """
                res = subprocess.run([node, "-e", runner, str(engine)],
                                     input=json.dumps({"levels": levels, "now": vectors["now"], "cases": inputs_for_js}),
                                     capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout), py_results)


class TestRouteBOfflineCollectors(unittest.TestCase):
    """Route B Tier-A offline collectors emit valid evidence v3 accepted by both Python and JS engines."""

    FX = ROOT / "tests" / "fixtures" / "verify_offline"
    SH = shutil.which("sh")

    def _openwrt(self, *args):
        # Git for Windows can check out shell scripts with CRLF.
        shell = [self.SH, "-o", "igncr"] if IS_WINDOWS else [self.SH]
        return subprocess.run([*shell, str(SCRIPTS / "verify-offline-openwrt.sh"), *args],
                              capture_output=True, text=True, encoding="utf-8")

    def _guest(self, fixture, *args):
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(SCRIPTS / "verify-offline-route-b-guest.ps1"),
                               "-FixturePath", str(fixture), *args],
                              capture_output=True, text=True, encoding="utf-8")

    def _assert_v3_and_report_agree(self, data):
        mod = _load_level_module()
        levels = json.loads((ASSETS / "levels.json").read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 3)
        self.assertEqual(data["route"], "B")
        self.assertEqual(data["component"], "system")
        self.assertEqual(set(data["checks"]), set(levels["checks"]))
        py_res = mod.evaluate(data, levels)
        self.assertTrue(py_res["valid"], py_res["errors"])
        self.assertEqual(py_res["profile"], "B")
        self.assertIsNone(py_res["level"], "offline collector alone must never claim a level")

        node = shutil.which("node")
        if node:
            page_text = (ASSETS / "evidence-report.html").read_text(encoding="utf-8")
            m = re.search(r'<script[^>]*id="fortress-level-engine"[^>]*>(.*?)</script>', page_text, re.S)
            self.assertIsNotNone(m)
            with tempfile.TemporaryDirectory() as tmp:
                engine = pathlib.Path(tmp) / "engine.js"
                engine.write_text(m.group(1), encoding="utf-8")
                ev_file = pathlib.Path(tmp) / "ev.json"
                ev_file.write_text(json.dumps(data), encoding="utf-8")
                runner = pathlib.Path(tmp) / "run.js"
                runner.write_text(
                    "const FL = require(process.argv[2]);\n"
                    "const fs = require('fs');\n"
                    "const levels = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));\n"
                    "const ev = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));\n"
                    "process.stdout.write(JSON.stringify(FL.evaluate(ev, levels, Date.now(), null)));\n",
                    encoding="utf-8",
                )
                r = subprocess.run([node, str(runner), str(engine), str(ASSETS / "levels.json"), str(ev_file)],
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(r.returncode, 0, r.stderr)
                js_res = json.loads(r.stdout)
                self.assertEqual(js_res["valid"], py_res["valid"])
                self.assertEqual(js_res["profile"], py_res["profile"])
                self.assertEqual(js_res["level"], py_res["level"])

    @unittest.skipUnless(IS_WINDOWS, "Windows guest collector runs on PowerShell")
    def test_windows_guest_collector_pass_and_fail_fixtures(self):
        r_pass = self._guest(self.FX / "guest_pass.json")
        self.assertEqual(r_pass.returncode, 0, r_pass.stderr)
        d_pass = json.loads(r_pass.stdout)
        self._assert_v3_and_report_agree(d_pass)
        self.assertEqual(d_pass["checks"]["guest_policy"]["status"], "pass")
        self.assertEqual(d_pass["checks"]["second_nic"]["status"], "pass")
        self.assertEqual(d_pass["checks"]["ipv6"]["status"], "unknown")
        self.assertEqual(d_pass["checks"]["app_fail_closed"]["status"], "not_applicable")

        r_fail = self._guest(self.FX / "guest_fail.json")
        self.assertEqual(r_fail.returncode, 0, r_fail.stderr)
        d_fail = json.loads(r_fail.stdout)
        self._assert_v3_and_report_agree(d_fail)
        self.assertEqual(d_fail["checks"]["guest_policy"]["status"], "fail")
        self.assertEqual(d_fail["checks"]["second_nic"]["status"], "fail")
        self.assertEqual(d_fail["checks"]["ipv6"]["status"], "fail")

    @unittest.skipUnless(SH, "OpenWrt fixtures require a POSIX shell")
    def test_openwrt_collector_pass_and_fail_fixtures(self):
        r_pass = self._openwrt("--fixture-dir", str(self.FX / "openwrt_pass"))
        self.assertEqual(r_pass.returncode, 0, r_pass.stderr)
        d_pass = json.loads(r_pass.stdout)
        self._assert_v3_and_report_agree(d_pass)
        self.assertEqual(d_pass["checks"]["ipv6"]["status"], "unknown")
        self.assertEqual(d_pass["checks"]["udp"]["status"], "unknown")
        self.assertEqual(d_pass["checks"]["wan_capture"]["status"], "not_run")
        self.assertEqual(d_pass["checks"]["app_fail_closed"]["status"], "not_applicable")

        r_fail = self._openwrt("--fixture-dir", str(self.FX / "openwrt_fail"))
        self.assertEqual(r_fail.returncode, 0, r_fail.stderr)
        d_fail = json.loads(r_fail.stdout)
        self._assert_v3_and_report_agree(d_fail)
        self.assertEqual(d_fail["checks"]["ipv6"]["status"], "fail")
        self.assertEqual(d_fail["checks"]["udp"]["status"], "fail")

    @unittest.skipUnless(SH, "OpenWrt fixtures require a POSIX shell")
    def test_openwrt_flags_protocol_agnostic_accept(self):
        result = self._openwrt("--fixture-dir", str(self.FX / "openwrt_fail_proto_any"))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self._assert_v3_and_report_agree(data)
        self.assertEqual(data["checks"]["ipv6"]["status"], "unknown")
        self.assertEqual(data["checks"]["udp"]["status"], "fail")
        self.assertIn("fwd_udp_allow=1", data["checks"]["udp"]["note"])

    @unittest.skipUnless(SH, "OpenWrt fixtures require a POSIX shell")
    def test_openwrt_flags_chain_transfers_and_ignores_quoted_verdicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = pathlib.Path(tmp) / "gateway"
            shutil.copytree(self.FX / "openwrt_pass", fixture)
            table = fixture / "nft_vm_gate"
            text = table.read_text(encoding="utf-8")
            offset = text.rfind("    }")
            rules = ('        ip protocol == tcp accept\n'
                     '        meta l4proto tcp accept comment "jump false_alarm"\n'
                     '        tcp sport 443 accept\n'
                     '        counter drop comment "accept"\n'
                     '        tcp dport 443 jump custom\n'
                     '        goto custom\n'
                     '        iifname "meta l4proto tcp" accept\n')
            table.write_text(text[:offset] + rules + text[offset:], encoding="utf-8")
            result = self._openwrt("--fixture-dir", str(fixture))
        self.assertEqual(result.returncode, 0, result.stderr)
        check = json.loads(result.stdout)["checks"]["udp"]
        self.assertEqual(check["status"], "fail")
        self.assertIn("fwd_udp_allow=3", check["note"])

    @unittest.skipUnless(SH, "OpenWrt fixtures require a POSIX shell")
    def test_openwrt_missing_rules_emits_no_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = pathlib.Path(tmp)
            for result in (self._openwrt("--fixture-dir", str(fixture)),
                           self._openwrt("--rules", str(fixture / "gateway.nft"))):
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                message, separator, path = result.stderr.strip().partition(": ")
                self.assertEqual(message + separator, "RULES_NOT_FOUND: ")
                self.assertEqual(pathlib.Path(path), fixture / "gateway.nft")

    @unittest.skipUnless(SH, "OpenWrt fixtures require a POSIX shell")
    def test_route_b_collector_evidence_merges_and_rates_below_l0(self):
        guest_sample = self.FX / "guest_pass_evidence.json"
        gateway = self._openwrt("--fixture-dir", str(self.FX / "openwrt_pass"),
                                "--request-id", "22222222222222222222222222222222")
        self.assertEqual(gateway.returncode, 0, gateway.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            gateway_path = pathlib.Path(tmp) / "gateway.json"
            gateway_path.write_text(gateway.stdout, encoding="utf-8")
            guest_path = guest_sample
            if IS_WINDOWS:
                guest = self._guest(self.FX / "guest_pass.json", "-RequestId", "11111111111111111111111111111111")
                self.assertEqual(guest.returncode, 0, guest.stderr)
                guest_path = pathlib.Path(tmp) / "guest.json"
                guest_path.write_text(guest.stdout, encoding="utf-8")
                sample = json.loads(guest_sample.read_text(encoding="utf-8"))
                fresh = json.loads(guest.stdout)
                parse_utc = _load_level_module().parse_utc
                parse_utc(fresh["captured_utc"])
                fresh["captured_utc"] = sample["captured_utc"]
                for cid, item in fresh["checks"].items():
                    if item["captured_utc"] is not None:
                        parse_utc(item["captured_utc"])
                        item["captured_utc"] = sample["checks"][cid]["captured_utc"]
                self.assertEqual(fresh, sample)
            cmd = [sys.executable, str(SCRIPTS / "fortress_level.py"), str(guest_path), str(gateway_path)]
            export = subprocess.run([*cmd, "--print-merged"], capture_output=True, text=True, encoding="utf-8")
            rating = subprocess.run([*cmd, "--json"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(export.returncode, 0, export.stderr)
        self.assertEqual(rating.returncode, 0, rating.stderr)
        merged = json.loads(export.stdout)
        self._assert_v3_and_report_agree(merged)
        self.assertEqual(len(merged["sources"]), 2)
        self.assertEqual(merged["checks"]["guest_policy"]["status"], "pass")
        self.assertEqual(merged["checks"]["ipv6"]["status"], "unknown")
        self.assertEqual(merged["checks"]["udp"]["status"], "unknown")
        result = json.loads(rating.stdout)
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["profile"], "B")
        self.assertIsNone(result["level"])
