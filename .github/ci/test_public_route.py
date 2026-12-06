"""Exercise public routing on actual TEST_ONLY Git history."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import public_route as route
from central_ci import Blocked, CONFIG


class PublicRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = Path.cwd()
        self.addCleanup(os.chdir, self.cwd)
        os.chdir(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "TEST_ONLY")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", "/dev/null")
        for path in route.ROUTING_INPUTS:
            self.write(path, "TEST_ONLY routing input\n")
        self.write("README.md", "baseline\n")
        self.write("english_action/content/ledger.py", "# baseline\n")
        self.baseline = self.commit()
        self.run = {
            "id": 1, "path": route.WORKFLOW, "head_branch": "main",
            "event": "push", "status": "completed", "conclusion": "success",
            "head_repository": {"full_name": f"{CONFIG['owner']}/english-action"},
            "head_sha": self.baseline, "run_attempt": 1,
        }
        self.job = {"name": "synthetic-quality-tests", "head_sha": self.baseline,
                    "status": "completed", "conclusion": "success",
                    "steps": [{"name": step, "conclusion": "success"}
                              for step in (route.FULL_STEP, route.SMOKE_STEP)]}
        self.api = Mock()
        self.api.request.side_effect = lambda path: (
            {"workflow_runs": [self.run]} if "/workflows/" in path else {"jobs": [self.job]})

    def git(self, *args):
        return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL,
                                       text=True).strip()

    def write(self, name, text):
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "TEST_ONLY")
        return self.git("rev-parse", "HEAD")

    def classify(self):
        return route.classify(self.api, self.git("rev-parse", "HEAD"), 2, "push")[0]

    def test_documentation_executes_documentation_route(self):
        self.write("README.md", "new documentation\n")
        self.commit()
        self.assertEqual(self.classify(), "documentation")

    def test_ci_only_and_proven_domain_routes(self):
        self.write(".github/ci/example.py", "# CI test\n")
        self.commit()
        self.assertEqual(self.classify(), "ci")
        self.git("reset", "--hard", self.baseline)
        self.write("english_action/english/spec_validate.py", "# spec domain\n")
        self.commit()
        self.assertEqual(self.classify(), "spec")

    def test_accumulated_commit_cannot_be_hidden_by_latest_documentation(self):
        self.write("english_action/content/ledger.py", "# changed\n")
        self.commit()
        self.write("README.md", "documentation after Engine change\n")
        self.commit()
        self.assertEqual(self.classify(), "full")

    def test_shared_code_deletion_and_unknown_paths_require_full(self):
        Path("english_action/content/ledger.py").unlink()
        self.commit()
        self.assertEqual(self.classify(), "full")
        self.git("reset", "--hard", self.baseline)
        self.write("new-authority.md", "unknown\n")
        self.commit()
        self.assertEqual(self.classify(), "full")

    def test_skipped_full_step_and_untrusted_provenance_cannot_be_baseline(self):
        self.write("README.md", "documentation\n")
        self.commit()
        self.job["steps"][0]["conclusion"] = "skipped"
        self.assertEqual(self.classify(), "full")
        self.job["steps"][0]["conclusion"] = "success"
        self.run["head_repository"]["full_name"] = "untrusted/fork"
        self.assertEqual(self.classify(), "full")

    def test_changed_verifier_or_missing_api_fails_closed_to_full(self):
        self.write(route.WORKFLOW, "name: changed\n")
        self.commit()
        self.assertEqual(self.classify(), "full")
        self.git("reset", "--hard", self.baseline)
        self.write(".github/ci/public_route.py", "# changed router\n")
        self.commit()
        self.assertEqual(self.classify(), "full")
        self.git("reset", "--hard", self.baseline)
        self.write("README.md", "documentation\n")
        self.commit()
        self.api.request.side_effect = Blocked("Unavailable")
        self.assertEqual(self.classify(), "full")
        self.assertEqual(route.classify(self.api, self.git("rev-parse", "HEAD"),
                                        2, "pull_request"), ("full", None))


if __name__ == "__main__":
    unittest.main()
