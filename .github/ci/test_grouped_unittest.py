"""Behavioral tests for single-pass, group-accounted unittest execution."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import central_ci as ci


class GroupedUnittestTests(unittest.TestCase):
    def execute(self, mandatory, other="", expected=2):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_mandatory.py").write_text(
                "import unittest\nfrom pathlib import Path\n"
                "class Mandatory(unittest.TestCase):\n"
                "    def test_a(self):\n"
                "        with Path('executed').open('a') as out: out.write('a')\n"
                + mandatory
            )
            (tests / "test_other.py").write_text(
                "import unittest\nfrom pathlib import Path\n"
                "class Other(unittest.TestCase):\n"
                "    def test_other(self):\n"
                "        with Path('executed').open('a') as out: out.write('o')\n"
                + other
            )
            self.assertTrue(callable(getattr(ci, "grouped_command", None)), "Single-pass group execution is missing")
            ok, counts = ci.grouped_command(sys.executable, root, ci.clean_env(),
                                            "tests", [("test_mandatory.py", expected)])
            executed = (root / "executed").read_text() if (root / "executed").exists() else ""
            return ok, counts, executed

    def test_real_discovery_executes_each_test_once_and_accounts_exact_groups(self):
        ok, counts, executed = self.execute(
            "    def test_b(self):\n"
            "        with Path('executed').open('a') as out: out.write('b')\n")
        self.assertTrue(ok)
        self.assertCountEqual(executed, "abo")
        self.assertEqual(counts["integration"]["discovered"], 3)
        self.assertEqual(counts["integration"]["executed"], 3)
        self.assertEqual(counts["mandatory"], [{
            "discovered": 2, "executed": 2, "passed": 2, "failed": 0,
            "skipped": 0, "errored": 0, "expected_failures": 0,
            "unexpected_successes": 0,
        }])

    def test_mandatory_skip_failure_and_subtest_failure_cannot_pass(self):
        for body in ("self.skipTest('private')", "self.fail('private')",
                     "with self.subTest(x=1): self.fail('private')"):
            with self.subTest(body=body):
                ok, counts, executed = self.execute("    def test_b(self):\n        " + body + "\n")
                self.assertFalse(ok)
                self.assertCountEqual(executed, "ao")
                self.assertEqual(counts["mandatory"][0]["executed"], 2)
                self.assertEqual(counts["mandatory"][0]["passed"], 1)

    def test_missing_test_or_discovery_failure_is_blocked(self):
        for mandatory, other in (("", ""), ("    def test_b(self): pass\n", "invalid python syntax\n")):
            with self.subTest(other=other), self.assertRaises(ci.Blocked):
                self.execute(mandatory, other)

    def test_nonmandatory_skip_does_not_erase_complete_mandatory_evidence(self):
        ok, counts, executed = self.execute(
            "    def test_b(self): pass\n",
            "    @unittest.skip('private')\n    def test_skip(self): pass\n")
        self.assertTrue(ok)
        self.assertEqual(counts["integration"]["skipped"], 1)
        self.assertEqual(counts["mandatory"][0]["skipped"], 0)

    def test_unexecuted_mandatory_fixture_is_blocked(self):
        with self.assertRaises(ci.Blocked):
            self.execute("    def test_b(self): pass\n"
                         "    @classmethod\n"
                         "    def setUpClass(cls): raise unittest.SkipTest('private')\n")

    def test_current_content_quality_uses_one_grouped_execution_and_keeps_f01_separate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                "CENTRAL_CI_TOKEN": "never-pass"}):
            def checkout(repo, sha, path, token=None):
                path.mkdir()
                if repo == "english-content":
                    (path / "schemas").mkdir()
                    integration = path / "tests/integration"
                    integration.mkdir(parents=True)
                    (integration / "foundation_authority.py").touch()
                    (integration / "test_foundation_recipe_authority.py").write_text(
                        "import unittest\nclass Authority(unittest.TestCase):\n" +
                        "".join(f"    def test_{n}(self): pass\n" for n in range(8)))
                    (integration / "test_other.py").write_text(
                        "import unittest\nclass Other(unittest.TestCase):\n"
                        "    def test_env(self):\n"
                        "        import os\n"
                        "        self.assertNotIn('CENTRAL_CI_TOKEN', os.environ)\n"
                        "        self.assertIn('ENGLISH_PRODUCT_AUTHORITY_ROOTS', os.environ)\n")
                elif repo == "english-action":
                    regression = path / "tests/english-content/test_source_bindings.py"
                    regression.parent.mkdir(parents=True)
                    regression.touch()
            def command(args, cwd, **kwargs):
                if args[1:3] == ["-m", "venv"]:
                    python = Path(args[-1]) / "bin/python"
                    python.parent.mkdir(parents=True)
                    python.symlink_to(sys.executable)
                counts = kwargs.get("test_counts")
                if counts is not None:
                    counts.append({"tests": kwargs.get("expected_tests") or 1,
                                   "skipped": 0, "failures": 0, "errors": 0})
                return True
            target = {"pin": "b" * 40, "f01_active": True, "e02_active": True,
                      "e02_product_revisions": ["d" * 40], "group_private": True}
            with patch.object(ci, "checkout", side_effect=checkout), \
                    patch.object(ci, "command", side_effect=command) as execute, \
                    patch.object(ci, "grouped_command", wraps=ci.grouped_command) as grouped, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ci.verify("english-content", "a" * 40, target,
                                           "content-quality", "secret"), "PASS")
            grouped.assert_called_once()
            self.assertEqual(grouped.call_args.args[4], [
                ("test_foundation_recipe_authority.py", 8)])
            self.assertFalse(any("tests/integration" in call.args[0]
                                 for call in execute.call_args_list))
            self.assertEqual(sum("test_source_bindings.py" in call.args[0]
                                 for call in execute.call_args_list), 1)
            import json
            evidence = json.loads(output.getvalue())
            self.assertEqual(evidence["mandatory_group_ids"], ["E02"])
            self.assertEqual(evidence["grouped_test_counts"]["integration"]["executed"], 9)
            self.assertEqual(evidence["grouped_test_counts"]["mandatory"][0]["passed"], 8)
