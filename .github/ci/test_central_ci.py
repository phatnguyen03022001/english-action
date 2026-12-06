import contextlib
import io
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import central_ci as ci


def status(suite, state="success", pin="a" * 40, creator="ci[bot]",
           workflow="b" * 40, url=None, description=None):
    outcome = {"success": "PASS", "failure": "FAIL", "pending": "RUNNING",
               "error": "BLOCKED"}[state]
    return {"context": ci.CONTEXT + suite, "state": state,
            "description": description or f"{outcome} wf={workflow} pin={pin}",
            "target_url": url or "https://github.com/phatnguyen03022001/english-action/actions/runs/123",
            "creator": {"login": creator}}


class FakeAPI:
    token = "never-log-this"
    def __init__(self):
        self.results = []
        self.hist = ["a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40]
        self.status_map = {}
    def history(self, repo, target):
        return self.hist
    def statuses(self, repo, sha):
        return [{"url": f"https://api.github.com/repos/{ci.CONFIG['owner']}/{repo}/statuses/{sha}",
                 "created_at": "2026-01-01T00:00:00Z", **item}
                for item in self.status_map.get(sha, [])]
    def public_history(self, workflow_sha):
        return {digit * 40 for digit in "0123456789abcdef"}
    def workflow_config(self, workflow_sha):
        # Existing synthetic historical gate fixtures use these original pins.
        return {"targets": {repo: {"pin": "a" * 40, "e02_pin": "f" * 40, "suites": ["one", "two"]}
                            for repo in ("english", "english-content")}}
    def historical_run(self, run_id):
        # Supply the synthetic log records corresponding to the older gate fixtures.
        # HistoricalAttributionTests instead provide independently specified records.
        records = []
        for repo in ("english", "english-content"):
            for sha in self.status_map:
                for item in self.statuses(repo, sha):
                    outcome, workflow, pin = item["description"].split()
                    if outcome == "RUNNING":
                        continue
                    records.append({"repository": f"{ci.CONFIG['owner']}/{repo}",
                                    "source_sha": sha, "suite": item["context"].removeprefix(ci.CONTEXT),
                                    "workflow_sha": workflow[3:], "pin": pin[4:], "outcome": outcome,
                                    "timestamp": item["created_at"], "attempt": 1})
        return {"meta": {"id": int(run_id), "head_sha": "b" * 40, "head_branch": "main",
                         "path": ".github/workflows/central-private-ci.yml", "event": "schedule",
                         "status": "completed", "run_attempt": 1},
                "records": records, "unavailable_attempts": []}
    def status(self, repo, sha, suite, outcome, pin):
        self.results.append((repo, sha, suite, outcome, pin))
        state = {"PASS": "success", "FAIL": "failure",
                 "BLOCKED": "error", "RUNNING": "pending"}[outcome]
        self.status_map.setdefault(sha, []).insert(
            0, status(suite, state, pin, workflow=os.environ.get("GITHUB_SHA", "b" * 40)))


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.target = {"baseline": "a" * 40, "pin": "a" * 40,
                       "suites": ["one", "two"]}
        self.api = FakeAPI()

    def test_trusted_current_head_avoids_backlog_and_redundant_execution(self):
        self.api.status_map["e" * 40] = [status("one"), status("two")]
        with patch.object(self.api, "statuses", wraps=self.api.statuses) as statuses:
            self.assertEqual(ci.select_work(self.api, "english", self.target, "", "ci[bot]"), [])
        statuses.assert_called_once_with("english", self.api.hist[-1])
        self.assertEqual(set(self.api.status_map), {self.api.hist[-1]})
        self.assertEqual(self.api.results, [])

    def test_pending_blocked_wrong_pin_and_wrong_creator_are_not_completed(self):
        for bad in [status("one", "pending"), status("one", "error"),
                    status("one", pin="c" * 40), status("one", creator="other")]:
            self.assertEqual(ci.completed_suites([bad], self.target, "ci[bot]"), set())

    def test_latest_pending_rerun_supersedes_old_success(self):
        items = [status("one", "pending"), status("one"), status("two", "failure")]
        self.assertEqual(ci.completed_suites(items, self.target, "ci[bot]"), {"two"})

    def test_failed_revision_is_terminal_and_not_relabelled_pass(self):
        items = [status("one", "failure"), status("two")]
        self.api.status_map[self.api.hist[0]] = items
        work = ci.select_work(self.api, "english", self.target, "", "ci[bot]")
        self.assertEqual(work, [(self.api.hist[-1], ["one", "two"])])
        self.assertEqual(items[0]["state"], "failure")
        self.assertEqual(self.api.results, [])

    def test_latest_source_only_is_checked_and_old_status_cannot_replace_head(self):
        self.api.status_map[self.api.hist[-2]] = [status("one"), status("two")]
        work = ci.select_work(self.api, "english", self.target, "", "ci[bot]")
        self.assertEqual(work, [(self.api.hist[-1], ["one", "two"])])

    def test_approved_locks_apply_only_after_decision_adoption(self):
        self.target["lock_from"] = "c" * 40
        self.assertEqual(ci.lock_revisions(self.api, "english", self.target),
                         frozenset(self.api.hist[2:]))
        captured = []
        with patch.object(ci, "verify",
                          side_effect=lambda repo, sha, target, suite, token:
                              captured.append((sha, target["product_lock_active"])) or "PASS"), \
             patch.object(ci, "record"):
            self.assertFalse(ci.run(self.api, "english", self.target,
                                    [(self.api.hist[1], ["one"]),
                                     (self.api.hist[2], ["one"])]))
        self.assertEqual(captured, [(self.api.hist[1], False), (self.api.hist[2], True)])

    def test_missing_adoption_sha_blocks_instead_of_skipping_contracts(self):
        self.target["lock_from"] = "f" * 40
        with self.assertRaisesRegex(ci.Blocked, "adoption SHA absent"):
            ci.lock_revisions(self.api, "english", self.target)

    def test_f01_history_gate_only_enforces_after_actual_schema_adoption(self):
        self.target["suites"] = ["content-quality"]
        self.target["f01_from"] = "c" * 40
        observed = []
        with patch.object(ci, "verify", side_effect=lambda repo, sha, target, suite, token:
                          observed.append((sha, target["f01_active"])) or "PASS"), \
             patch.object(ci, "record"):
            self.assertFalse(ci.run(self.api, "english-content", self.target,
                                    [(sha, ["content-quality"]) for sha in self.api.hist]))
        self.assertEqual(observed, [(sha, index >= 2)
                                    for index, sha in enumerate(self.api.hist)])

    def test_f01_history_gate_blocks_unreachable_adoption_sha(self):
        self.target["f01_from"] = "f" * 40
        with patch.object(ci, "verify", return_value="PASS") as verify, \
                patch.object(ci, "record"):
            with self.assertRaisesRegex(ci.Blocked, "F01 adoption SHA absent"):
                ci.run(self.api, "english-content", self.target,
                       [(self.api.hist[0], ["content-quality"])])
            verify.assert_not_called()

    def test_e02_adoption_keeps_old_pin_statuses_and_new_pin_statuses_distinct(self):
        self.target.update(e02_from="d" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40])
        self.api.status_map = {
            sha: [status(suite, pin=("a" if n < 3 else "f") * 40)
                  for suite in self.target["suites"]]
            for n, sha in enumerate(self.api.hist)
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ci.historical_audit(self.api, "english-content", self.target,
                                                 self.api.hist, "ci[bot]", "b" * 40), "PASS")
        # An old-pin result cannot substitute for the current E02 result.
        self.api.status_map[self.api.hist[-1]] = [status("one"), status("two")]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target, "", "ci[bot]"),
                         [(self.api.hist[-1], ["one", "two"])])

    def test_e02_adoption_runs_and_attributes_exact_engine_by_revision(self):
        self.target.update(e02_from="d" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40])
        self.target["suites"] = ["content-quality"]
        observed = []
        def verify(repo, sha, target, suite, token):
            observed.append((sha, target["pin"], target.get("e02_active", False)))
            return "PASS"
        with patch.object(ci, "verify", side_effect=verify), patch.object(ci, "record"):
            self.assertFalse(ci.run(self.api, "english-content", self.target,
                                    [(sha, ["content-quality"]) for sha in self.api.hist]))
        self.assertEqual(observed, [(sha, ("a" if n < 3 else "f") * 40, n >= 3)
                                    for n, sha in enumerate(self.api.hist)])
        self.assertEqual([r[4] for r in self.api.results[1::2]],
                         [("a" if n < 3 else "f") * 40 for n in range(5)])

    def test_e03_adoption_preserves_f01_and_e02_immutable_pins(self):
        self.target.update(e02_from="c" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="e" * 40, e03_pin="9" * 40)
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         ["a" * 40, "a" * 40, "f" * 40, "f" * 40, "9" * 40])
        self.assertEqual([targets[sha].get("e03_active", False) for sha in self.api.hist],
                         [False, False, False, False, True])
        self.assertTrue(targets[self.api.hist[-1]]["e02_active"])
        self.api.status_map = {
            sha: [status(suite, pin=targets[sha]["pin"]) for suite in self.target["suites"]]
            for sha in self.api.hist
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        self.api.status_map[self.api.hist[-1]] = [status(suite, pin="f" * 40)
                                                for suite in self.target["suites"]]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target, "", "ci[bot]"),
                         [(self.api.hist[-1], self.target["suites"])])

    def test_e03_missing_or_out_of_order_adoption_fails_closed(self):
        self.target.update(e02_from="d" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40], e03_pin="9" * 40)
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(self.target, self.api.hist)
        for adoption in ("0" * 40, "c" * 40, "d" * 40):
            with self.subTest(adoption=adoption):
                self.target["e03_from"] = adoption
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(self.target, self.api.hist)

    def test_e04_adoption_preserves_all_historical_pins_and_current_gate(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="d" * 40, e03_pin="9" * 40,
                           e04_from="e" * 40, e04_pin="8" * 40)
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         [c * 40 for c in "aff98"])
        self.assertEqual([targets[sha].get("e04_active", False) for sha in self.api.hist],
                         [False, False, False, False, True])
        self.assertTrue(targets[self.api.hist[-1]]["e02_active"])
        self.assertTrue(targets[self.api.hist[-1]]["e03_active"])
        self.api.status_map = {
            sha: [status(suite, pin=targets[sha]["pin"]) for suite in self.target["suites"]]
            for sha in self.api.hist
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        self.api.status_map[self.api.hist[-1]] = [
            status(suite, pin="9" * 40) for suite in self.target["suites"]]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"),
                         [(self.api.hist[-1], self.target["suites"])])

    def test_e04_missing_or_out_of_order_adoption_fails_closed(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="d" * 40, e03_pin="9" * 40,
                           e04_pin="8" * 40)
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(self.target, self.api.hist)
        for adoption in ("0" * 40, "c" * 40, "d" * 40):
            with self.subTest(adoption=adoption):
                self.target["e04_from"] = adoption
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(self.target, self.api.hist)
        self.target["e04_from"] = "e" * 40
        del self.target["e03_from"]
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(self.target, self.api.hist)

    def test_e05_adoption_preserves_all_previous_pins(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40)
        self.api.hist.append("6" * 40)
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         [c * 40 for c in "af9877"])
        self.assertEqual([targets[sha].get("e05_active", False) for sha in self.api.hist],
                         [False, False, False, False, True, True])
        self.assertTrue(all(targets[self.api.hist[-1]][f"e0{n}_active"]
                            for n in (2, 3, 4)))
        self.api.status_map = {
            sha: [status(suite, pin=targets[sha]["pin"]) for suite in self.target["suites"]]
            for sha in self.api.hist
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        self.api.status_map[self.api.hist[-1]] = [
            status(suite, pin="8" * 40) for suite in self.target["suites"]]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"),
                         [(self.api.hist[-1], self.target["suites"])])

    def test_e05_missing_or_out_of_order_adoption_fails_closed(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40)
        for missing in ("e05_from", "e05_pin", "e04_from", "e04_pin"):
            with self.subTest(missing=missing):
                target = dict(self.target)
                del target[missing]
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(target, self.api.hist)
        for adoption in ("0" * 40, "c" * 40, "d" * 40):
            with self.subTest(adoption=adoption):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "e05_from": adoption}, self.api.hist)

    def test_int02_adoption_preserves_every_previous_pin(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40)
        self.api.hist.extend(("6" * 40, "4" * 40))
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         [c * 40 for c in "af98755"])
        self.assertEqual([targets[sha].get("int02_active", False) for sha in self.api.hist],
                         [False, False, False, False, False, True, True])
        self.assertTrue(all(targets[self.api.hist[-1]][f"e0{n}_active"]
                            for n in (2, 3, 4, 5)))
        self.api.status_map = {
            sha: [status(suite, pin=targets[sha]["pin"]) for suite in self.target["suites"]]
            for sha in self.api.hist
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        self.api.status_map[self.api.hist[-1]] = [
            status(suite, pin="7" * 40) for suite in self.target["suites"]]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"),
                         [(self.api.hist[-1], self.target["suites"])])

    def test_int02_missing_invalid_or_out_of_order_adoption_fails_closed(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40)
        self.api.hist.append("6" * 40)
        for missing in ("int02_from", "int02_pin", "e05_from", "e05_pin"):
            with self.subTest(missing=missing):
                target = dict(self.target)
                del target[missing]
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(target, self.api.hist)
        for adoption in ("0" * 40, "d" * 40, "e" * 40, "short", None, 1):
            with self.subTest(adoption=adoption):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "int02_from": adoption}, self.api.hist)
        for pin in ("short", None, 1, "G" * 40):
            with self.subTest(pin=pin):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "int02_pin": pin}, self.api.hist)

    def test_current_consumer_config_without_int02_pair_cannot_run(self):
        config = {"owner": "phatnguyen03022001", "batch_size": 3,
                  "targets": {"english-content": self.target}}
        with patch.object(ci, "CONFIG", config), \
                patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "private",
                                        "GITHUB_SHA": "b" * 40,
                                        "SOURCE_REPOSITORY": "english-content", "SOURCE_SHA": ""}), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True,
                             return_value={"login": "ci[bot]"}), \
                patch.object(ci, "select_work") as select, \
                contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(ci.main(), 1)
        select.assert_not_called()
        self.assertIn("Incomplete INT-02 adoption configuration", logs.getvalue())

    def test_int01_adoption_preserves_every_previous_pin(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40,
                           int01_from="3" * 40, int01_pin="1" * 40)
        self.api.hist.extend(("6" * 40, "4" * 40, "3" * 40, "2" * 40))
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         [c * 40 for c in "af9875511"])
        self.assertEqual([targets[sha].get("int02_active", False) for sha in self.api.hist],
                         [False] * 5 + [True] * 4)
        self.assertEqual([targets[sha].get("int01_active", False) for sha in self.api.hist],
                         [False] * 7 + [True] * 2)
        self.assertTrue(all(targets[self.api.hist[-1]][f"e0{n}_active"]
                            for n in (2, 3, 4, 5)))
        self.api.status_map = {
            sha: [status(suite, pin=targets[sha]["pin"]) for suite in self.target["suites"]]
            for sha in self.api.hist
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        self.api.status_map[self.api.hist[-1]] = [
            status(suite, pin="5" * 40) for suite in self.target["suites"]]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"),
                         [(self.api.hist[-1], self.target["suites"])])

    def test_int01_missing_invalid_or_out_of_order_adoption_fails_closed(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40,
                           int01_from="3" * 40, int01_pin="1" * 40)
        self.api.hist.extend(("6" * 40, "4" * 40, "3" * 40))
        for missing in ("int01_from", "int01_pin", "int02_from", "int02_pin", "e05_from", "e05_pin"):
            with self.subTest(missing=missing):
                target = dict(self.target)
                del target[missing]
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(target, self.api.hist)
        for adoption in ("0" * 40, "6" * 40, "e" * 40, "short", None, 1):
            with self.subTest(adoption=adoption):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "int01_from": adoption}, self.api.hist)
        for pin in ("short", None, 1, "G" * 40):
            with self.subTest(pin=pin):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "int01_pin": pin}, self.api.hist)

    def test_current_consumer_config_without_int01_pair_cannot_run(self):
        self.target.update(int02_from="6" * 40, int02_pin="5" * 40)
        config = {"owner": "phatnguyen03022001", "batch_size": 3,
                  "targets": {"english-content": self.target}}
        with patch.object(ci, "CONFIG", config), \
                patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "private",
                                        "GITHUB_SHA": "b" * 40,
                                        "SOURCE_REPOSITORY": "english-content", "SOURCE_SHA": ""}), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True,
                             return_value={"login": "ci[bot]"}), \
                patch.object(ci, "select_work") as select, \
                contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(ci.main(), 1)
        select.assert_not_called()
        self.assertIn("Incomplete INT-01 adoption configuration", logs.getvalue())

    def test_int03_adoption_preserves_every_previous_pin(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40,
                           int01_from="3" * 40, int01_pin="1" * 40,
                           int03_from="2" * 40, int03_pin="0" * 40)
        self.api.hist.extend(("6" * 40, "4" * 40, "3" * 40, "2" * 40, "0" * 40))
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         [c * 40 for c in "af98755100"])
        self.assertEqual([targets[sha].get("int02_active", False) for sha in self.api.hist],
                         [False] * 5 + [True] * 5)
        self.assertEqual([targets[sha].get("int01_active", False) for sha in self.api.hist],
                         [False] * 7 + [True] * 3)
        self.assertEqual([targets[sha].get("int03_active", False) for sha in self.api.hist],
                         [False] * 8 + [True] * 2)
        self.assertTrue(all(targets[self.api.hist[-1]][f"e0{n}_active"]
                            for n in (2, 3, 4, 5)))
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[self.api.hist[0], self.target["pin"]]]},
            self.api.hist, {entry["pin"] for entry in targets.values()})
        self.assertEqual(declared, {sha: entry["pin"] for sha, entry in targets.items()})
        self.api.status_map = {
            sha: [status(suite, pin=targets[sha]["pin"]) for suite in self.target["suites"]]
            for sha in self.api.hist
        }
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"), [])
        self.api.status_map[self.api.hist[-1]] = [
            status(suite, pin="1" * 40) for suite in self.target["suites"]]
        self.assertEqual(ci.select_work(self.api, "english-content", self.target,
                                        "", "ci[bot]"),
                         [(self.api.hist[-1], self.target["suites"])])

    def test_int03_missing_invalid_or_out_of_order_adoption_fails_closed(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40,
                           int01_from="3" * 40, int01_pin="1" * 40,
                           int03_from="2" * 40, int03_pin="0" * 40)
        self.api.hist.extend(("6" * 40, "4" * 40, "3" * 40, "2" * 40))
        for missing in ("int03_from", "int03_pin", "int01_from", "int01_pin"):
            with self.subTest(missing=missing):
                target = dict(self.target)
                del target[missing]
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(target, self.api.hist)
        for adoption in ("9" * 40, "3" * 40, "6" * 40, "short", None, 1):
            with self.subTest(adoption=adoption):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "int03_from": adoption}, self.api.hist)
        for pin in ("short", None, 1, "G" * 40):
            with self.subTest(pin=pin):
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, "int03_pin": pin}, self.api.hist)

    def test_current_consumer_config_without_int03_pair_cannot_run(self):
        self.target.update(int02_from="6" * 40, int02_pin="5" * 40,
                           int01_from="3" * 40, int01_pin="1" * 40)
        config = {"owner": "phatnguyen03022001", "batch_size": 3,
                  "targets": {"english-content": self.target}}
        with patch.object(ci, "CONFIG", config), \
                patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "private",
                                        "GITHUB_SHA": "b" * 40,
                                        "SOURCE_REPOSITORY": "english-content", "SOURCE_SHA": ""}), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True,
                             return_value={"login": "ci[bot]"}), \
                patch.object(ci, "select_work") as select, \
                contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(ci.main(), 1)
        select.assert_not_called()
        self.assertIn("Incomplete INT-03 adoption configuration", logs.getvalue())

    def contract_gap_target(self):
        self.target.update(e02_from="b" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40],
                           e03_from="c" * 40, e03_pin="9" * 40,
                           e04_from="d" * 40, e04_pin="8" * 40,
                           e05_from="e" * 40, e05_pin="7" * 40,
                           int02_from="6" * 40, int02_pin="5" * 40,
                           int01_from="3" * 40, int01_pin="1" * 40,
                           int03_from="2" * 40, int03_pin="0" * 40,
                           contract_gap_from="1" * 40, contract_gap_pin="4" * 40,
                           contract_gap_product_revision="c" * 40)
        self.api.hist.extend(("6" * 40, "3" * 40, "2" * 40, "0" * 40,
                              "1" * 40, "f" * 40))

    def test_contract_gap_adoption_preserves_historical_pins_and_product_roots(self):
        self.contract_gap_target()
        targets = ci.revision_targets(self.target, self.api.hist)
        self.assertEqual([targets[sha]["pin"] for sha in self.api.hist],
                         [c * 40 for c in "af987510044"])
        for sha in self.api.hist[:-2]:
            self.assertEqual(targets[sha]["e02_product_revisions"], ["b" * 40])
            self.assertFalse(targets[sha].get("contract_gap_active", False))
        for sha in self.api.hist[-2:]:
            self.assertEqual(targets[sha]["e02_product_revisions"], ["b" * 40, "c" * 40])
            self.assertTrue(targets[sha]["contract_gap_active"])
            self.assertTrue(targets[sha]["int03_active"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[self.api.hist[0], self.target["pin"]]]},
            self.api.hist, {entry["pin"] for entry in targets.values()})
        self.assertEqual(declared, {sha: entry["pin"] for sha, entry in targets.items()})

    def test_factory_eligibility_pin_preserves_all_historical_authorities(self):
        self.contract_gap_target()
        before = ci.revision_targets(self.target, self.api.hist)
        adoption = self.api.hist[-1]
        self.target.update(eligibility_from=adoption, eligibility_pin="d" * 40,
                           eligibility_product_revision="e" * 40)
        targets = ci.revision_targets(self.target, self.api.hist)
        for sha in self.api.hist[:-1]:
            self.assertEqual(targets[sha]["pin"], before[sha]["pin"])
            self.assertEqual(targets[sha].get("e02_product_revisions"), before[sha].get("e02_product_revisions"))
            self.assertFalse(targets[sha].get("eligibility_active", False))
        self.assertEqual(targets[adoption]["pin"], "d" * 40)
        self.assertTrue(targets[adoption]["eligibility_active"])
        self.assertEqual(targets[adoption]["e02_product_revisions"],
                         [*before[adoption]["e02_product_revisions"], "e" * 40])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[self.api.hist[0], self.target["pin"]]]},
            self.api.hist, {entry["pin"] for entry in targets.values()})
        self.assertEqual(declared, {sha: entry["pin"] for sha, entry in targets.items()})
        for change in ({"eligibility_from": "1" * 40}, {"eligibility_from": "9" * 40},
                       {"eligibility_pin": "invalid"}, {"eligibility_pin": self.target["contract_gap_pin"]},
                       {"eligibility_product_revision": "short"}, {"eligibility_product_revision": "c" * 40}):
            with self.subTest(change=change), self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, self.api.hist)
        for field in ("eligibility_from", "eligibility_pin", "eligibility_product_revision", "contract_gap_from"):
            invalid = dict(self.target)
            del invalid[field]
            with self.subTest(field=field), self.assertRaises(ci.Blocked):
                ci.revision_targets(invalid, self.api.hist)

    def test_text_foundation_adoption_preserves_all_prior_intervals(self):
        self.contract_gap_target()
        adoption = self.api.hist[-1]
        self.target.update(eligibility_from=adoption, eligibility_pin="d" * 40,
                           eligibility_product_revision="e" * 40)
        before = ci.revision_targets(self.target, self.api.hist)
        final = "1234567890" * 4
        history = [*self.api.hist, final]
        self.target.update(text_foundation_from=final, text_foundation_pin="a" * 40)
        after = ci.revision_targets(self.target, history)
        for sha in self.api.hist:
            self.assertEqual({k:v for k,v in after[sha].items() if k not in ("text_foundation_from","text_foundation_pin")}, {k:v for k,v in before[sha].items() if k not in ("text_foundation_from","text_foundation_pin")})
        self.assertEqual(after[final]["pin"], "a" * 40)
        self.assertTrue(after[final]["text_foundation_active"])
        self.assertEqual(after[final]["e02_product_revisions"], before[adoption]["e02_product_revisions"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {entry["pin"] for entry in after.values()})
        self.assertEqual(declared, {sha:entry["pin"] for sha,entry in after.items()})
        for change in ({"text_foundation_from":adoption}, {"text_foundation_pin":"d" * 40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target,**change},history)
        invalid = dict(self.target)
        del invalid["text_foundation_pin"]
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

    def test_text_audit_adopts_only_new_factory_revisions(self):
        self.contract_gap_target()
        adoption=self.api.hist[-1]
        self.target.update(eligibility_from=adoption,eligibility_pin="d"*40,
                           eligibility_product_revision="e"*40)
        first="1234567890"*4
        final="2345678901"*4
        history=[*self.api.hist,first,final]
        self.target.update(text_foundation_from=first,text_foundation_pin="a"*40)
        before=ci.revision_targets(self.target,history)
        self.target.update(text_foundation_audit_from=final,text_foundation_audit_pin="2"*40)
        after=ci.revision_targets(self.target,history)
        self.assertEqual([after[k]["pin"] for k in history[:-1]],
                         [before[k]["pin"] for k in history[:-1]])
        self.assertEqual(after[final]["pin"],"2"*40)
        self.assertTrue(after[final]["text_foundation_audit_active"])
        self.assertEqual(after[final]["e02_product_revisions"],before[final]["e02_product_revisions"])
        declared=ci.historical_declared_pins(
            {**self.target,"historical_pins":[[history[0],self.target["pin"]]]},
            history,{v["pin"] for v in after.values()})
        self.assertEqual(declared,{k:v["pin"] for k,v in after.items()})
        for change in ({"text_foundation_audit_from":first},{"text_foundation_audit_pin":"a"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target,**change},history)

    def test_shared_quality_adoption_preserves_previous_pin_intervals(self):
        self.contract_gap_target()
        self.target.update(eligibility_from=self.api.hist[-1], eligibility_pin="d"*40,
                           eligibility_product_revision="e"*40)
        first, audit, shared = ("1234567890"*4, "2345678901"*4, "3456789012"*4)
        history = [*self.api.hist, first, audit, shared]
        self.target.update(text_foundation_from=first, text_foundation_pin="a"*40,
                           text_foundation_audit_from=audit, text_foundation_audit_pin="2"*40)
        before = ci.revision_targets(self.target, history)
        self.target.update(shared_quality_from=shared, shared_quality_pin="3"*40)
        after = ci.revision_targets(self.target, history)
        self.assertEqual([after[k]["pin"] for k in history[:-1]],
                         [before[k]["pin"] for k in history[:-1]])
        self.assertEqual(after[shared]["pin"], "3"*40)
        self.assertTrue(after[shared]["shared_quality_active"])
        self.assertEqual(after[shared]["e02_product_revisions"], before[shared]["e02_product_revisions"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in after.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in after.items()})
        for change in ({"shared_quality_from":audit}, {"shared_quality_pin":"2"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("shared_quality_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

    def test_full_catalog_adoption_preserves_previous_pin_intervals(self):
        self.contract_gap_target()
        self.target.update(eligibility_from=self.api.hist[-1], eligibility_pin="d"*40,
                           eligibility_product_revision="e"*40)
        first, audit, shared, catalog = ("1234567890"*4, "2345678901"*4, "3456789012"*4, "4567890123"*4)
        history = [*self.api.hist, first, audit, shared, catalog]
        self.target.update(text_foundation_from=first, text_foundation_pin="a"*40,
                           text_foundation_audit_from=audit, text_foundation_audit_pin="2"*40,
                           shared_quality_from=shared, shared_quality_pin="3"*40)
        before = ci.revision_targets(self.target, history)
        self.target.update(full_catalog_from=catalog, full_catalog_pin="4"*40)
        after = ci.revision_targets(self.target, history)
        self.assertEqual([after[k]["pin"] for k in history[:-1]],
                         [before[k]["pin"] for k in history[:-1]])
        self.assertEqual(after[catalog]["pin"], "4"*40)
        self.assertTrue(after[catalog]["full_catalog_active"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in after.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in after.items()})
        for change in ({"full_catalog_from":shared}, {"full_catalog_pin":"3"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("full_catalog_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

    def test_multimodal_adoption_preserves_previous_pin_intervals(self):
        self.contract_gap_target()
        self.target.update(eligibility_from=self.api.hist[-1], eligibility_pin="d"*40,
                           eligibility_product_revision="e"*40)
        first, audit, shared, catalog, multimodal = (
            "1234567890"*4, "2345678901"*4, "3456789012"*4, "4567890123"*4, "5678901234"*4)
        history = [*self.api.hist, first, audit, shared, catalog, multimodal]
        self.target.update(text_foundation_from=first, text_foundation_pin="a"*40,
                           text_foundation_audit_from=audit, text_foundation_audit_pin="2"*40,
                           shared_quality_from=shared, shared_quality_pin="3"*40,
                           full_catalog_from=catalog, full_catalog_pin="4"*40)
        before = ci.revision_targets(self.target, history)
        self.target.update(multimodal_from=multimodal, multimodal_pin="5"*40)
        after = ci.revision_targets(self.target, history)
        self.assertEqual([after[k]["pin"] for k in history[:-1]],
                         [before[k]["pin"] for k in history[:-1]])
        self.assertTrue(after[multimodal]["multimodal_active"])
        self.assertEqual(after[multimodal]["pin"], "5"*40)
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in after.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in after.items()})
        for change in ({"multimodal_from":catalog}, {"multimodal_pin":"4"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("multimodal_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

    def test_production_target_adoption_preserves_previous_pin_intervals(self):
        self.contract_gap_target()
        self.target.update(eligibility_from=self.api.hist[-1], eligibility_pin="d"*40,
                           eligibility_product_revision="e"*40)
        first, audit, shared, catalog, multimodal, targets = (
            "1234567890"*4, "2345678901"*4, "3456789012"*4,
            "4567890123"*4, "5678901234"*4, "6789012345"*4)
        history = [*self.api.hist, first, audit, shared, catalog, multimodal, targets]
        self.target.update(text_foundation_from=first, text_foundation_pin="a"*40,
                           text_foundation_audit_from=audit, text_foundation_audit_pin="2"*40,
                           shared_quality_from=shared, shared_quality_pin="3"*40,
                           full_catalog_from=catalog, full_catalog_pin="4"*40,
                           multimodal_from=multimodal, multimodal_pin="5"*40)
        before = ci.revision_targets(self.target, history)
        self.target.update(production_target_from=targets, production_target_pin="6"*40)
        after = ci.revision_targets(self.target, history)
        self.assertEqual([after[k]["pin"] for k in history[:-1]],
                         [before[k]["pin"] for k in history[:-1]])
        self.assertEqual(after[targets]["pin"], "6"*40)
        self.assertTrue(after[targets]["multimodal_active"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in after.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in after.items()})
        for change in ({"production_target_from":multimodal}, {"production_target_pin":"5"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("production_target_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)
        enforcement = "7890123456"*4
        r02_product = "9"*40
        history.append(enforcement)
        self.target.update(curriculum_enforcement_from=enforcement, curriculum_enforcement_pin="7"*40,
                           curriculum_enforcement_product_revision=r02_product)
        enforced = ci.revision_targets(self.target, history)
        for k in history[:-1]:
            self.assertEqual(enforced[k]["pin"], after[k]["pin"])
            self.assertEqual(enforced[k].get("e02_product_revisions"), after[k].get("e02_product_revisions"))
            self.assertFalse(enforced[k].get("curriculum_enforcement_active", False))
        self.assertEqual(enforced[enforcement]["pin"], "7"*40)
        self.assertTrue(enforced[enforcement]["curriculum_enforcement_active"])
        self.assertEqual(enforced[enforcement]["e02_product_revisions"],
                         [*after[targets]["e02_product_revisions"], r02_product])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in enforced.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in enforced.items()})
        for change in ({"curriculum_enforcement_from": targets}, {"curriculum_enforcement_pin": "6"*40},
                       {"curriculum_enforcement_product_revision": "e"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("curriculum_enforcement_product_revision")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)
        correction = "8901234567"*4
        history.append(correction)
        self.target.update(curriculum_media_fix_from=correction, curriculum_media_fix_pin="8"*40)
        corrected = ci.revision_targets(self.target, history)
        self.assertEqual([corrected[k]["pin"] for k in history[:-1]],
                         [enforced[k]["pin"] for k in history[:-1]])
        self.assertEqual(corrected[correction]["pin"], "8"*40)
        self.assertTrue(corrected[correction]["curriculum_media_fix_active"])
        self.assertEqual(corrected[correction]["e02_product_revisions"], enforced[enforcement]["e02_product_revisions"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in corrected.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in corrected.items()})
        for change in ({"curriculum_media_fix_from": enforcement}, {"curriculum_media_fix_pin": "7"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)

        successor = "9012345678"*4
        history.append(successor)
        self.target.update(curriculum_contract_fix_from=successor, curriculum_contract_fix_pin="9"*40)
        final = ci.revision_targets(self.target, history)
        self.assertEqual([final[k]["pin"] for k in history[:-1]], [corrected[k]["pin"] for k in history[:-1]])
        self.assertEqual(final[successor]["pin"], "9"*40)
        self.assertTrue(final[successor]["curriculum_contract_fix_active"])
        self.assertFalse(final[correction].get("curriculum_contract_fix_active",False))
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in final.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in final.items()})
        for change in ({"curriculum_contract_fix_from":correction}, {"curriculum_contract_fix_pin":"8"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid=dict(self.target); invalid.pop("curriculum_contract_fix_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

        image_revision = "0123456789"*4
        history.append(image_revision)
        self.target.update(curriculum_image_semantic_from=image_revision,
                           curriculum_image_semantic_pin="a"*40)
        image = ci.revision_targets(self.target, history)
        self.assertEqual([image[k]["pin"] for k in history[:-1]],
                         [final[k]["pin"] for k in history[:-1]])
        self.assertTrue(all(not image[k].get("curriculum_image_semantic_active", False)
                            for k in history[:-1]))
        self.assertEqual(image[image_revision]["pin"], "a"*40)
        self.assertTrue(image[image_revision]["curriculum_image_semantic_active"])
        self.assertFalse(image[successor].get("curriculum_image_semantic_active", False))
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in image.values()})
        self.assertEqual(declared, {k:v["pin"] for k,v in image.items()})
        for change in ({"curriculum_image_semantic_from": successor},
                       {"curriculum_image_semantic_pin": "9"*40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("curriculum_image_semantic_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

        reconcile_revision = "fedcba9876" * 4
        reconcile_product = "1234567890" * 4
        history.append(reconcile_revision)
        self.target.update(curriculum_demand_reconciliation_from=reconcile_revision,
                           curriculum_demand_reconciliation_pin="b" * 40,
                           curriculum_demand_reconciliation_product_revision=reconcile_product)
        reconciled = ci.revision_targets(self.target, history)
        self.assertEqual([reconciled[k]["pin"] for k in history[:-1]],
                         [image[k]["pin"] for k in history[:-1]])
        self.assertTrue(all(not reconciled[k].get("curriculum_demand_reconciliation_active", False)
                            for k in history[:-1]))
        self.assertEqual(reconciled[reconcile_revision]["pin"], "b" * 40)
        self.assertTrue(reconciled[reconcile_revision]["curriculum_demand_reconciliation_active"])
        self.assertIn(reconcile_product, reconciled[reconcile_revision]["e02_product_revisions"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in reconciled.values()})
        self.assertEqual(declared, {k: v["pin"] for k, v in reconciled.items()})
        for change in ({"curriculum_demand_reconciliation_from": image_revision},
                       {"curriculum_demand_reconciliation_pin": "a" * 40},
                       {"curriculum_demand_reconciliation_product_revision": self.target["curriculum_enforcement_product_revision"]}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("curriculum_demand_reconciliation_product_revision")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

        acct_fix_revision = "abcdef9876" * 4
        history.append(acct_fix_revision)
        self.target.update(curriculum_demand_accounting_fix_from=acct_fix_revision,
                           curriculum_demand_accounting_fix_pin="c" * 40)
        fixed = ci.revision_targets(self.target, history)
        self.assertEqual([fixed[k]["pin"] for k in history[:-1]],
                         [reconciled[k]["pin"] for k in history[:-1]])
        self.assertTrue(all(not fixed[k].get("curriculum_demand_accounting_fix_active", False)
                            for k in history[:-1]))
        self.assertEqual(fixed[acct_fix_revision]["pin"], "c" * 40)
        self.assertTrue(fixed[acct_fix_revision]["curriculum_demand_accounting_fix_active"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in fixed.values()})
        self.assertEqual(declared, {k: v["pin"] for k, v in fixed.items()})
        for change in ({"curriculum_demand_accounting_fix_from": reconcile_revision},
                       {"curriculum_demand_accounting_fix_pin": "b" * 40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("curriculum_demand_accounting_fix_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

        sem_fix_revision = "fedcba4321" * 4
        history.append(sem_fix_revision)
        self.target.update(curriculum_semantic_evidence_fix_from=sem_fix_revision,
                           curriculum_semantic_evidence_fix_pin="d" * 40)
        sem_fixed = ci.revision_targets(self.target, history)
        self.assertEqual([sem_fixed[k]["pin"] for k in history[:-1]],
                         [fixed[k]["pin"] for k in history[:-1]])
        self.assertTrue(all(not sem_fixed[k].get("curriculum_semantic_evidence_fix_active", False)
                            for k in history[:-1]))
        self.assertEqual(sem_fixed[sem_fix_revision]["pin"], "d" * 40)
        self.assertTrue(sem_fixed[sem_fix_revision]["curriculum_semantic_evidence_fix_active"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in sem_fixed.values()})
        self.assertEqual(declared, {k: v["pin"] for k, v in sem_fixed.items()})
        for change in ({"curriculum_semantic_evidence_fix_from": acct_fix_revision},
                       {"curriculum_semantic_evidence_fix_pin": "c" * 40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("curriculum_semantic_evidence_fix_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

        horizon_revision = "fedcba1234" * 4
        history.append(horizon_revision)
        self.target.update(curriculum_transfer_horizon_fix_from=horizon_revision,
                           curriculum_transfer_horizon_fix_pin="f" * 40)
        horizon_fixed = ci.revision_targets(self.target, history)
        self.assertEqual([horizon_fixed[k]["pin"] for k in history[:-1]],
                         [sem_fixed[k]["pin"] for k in history[:-1]])
        self.assertTrue(all(not horizon_fixed[k].get("curriculum_transfer_horizon_fix_active", False)
                            for k in history[:-1]))
        self.assertEqual(horizon_fixed[horizon_revision]["pin"], "f" * 40)
        self.assertTrue(horizon_fixed[horizon_revision]["curriculum_transfer_horizon_fix_active"])
        self.assertEqual(horizon_fixed[horizon_revision]["e02_product_revisions"],
                         sem_fixed[sem_fix_revision]["e02_product_revisions"])
        declared = ci.historical_declared_pins(
            {**self.target, "historical_pins": [[history[0], self.target["pin"]]]},
            history, {v["pin"] for v in horizon_fixed.values()})
        self.assertEqual(declared, {k: v["pin"] for k, v in horizon_fixed.items()})
        for change in ({"curriculum_transfer_horizon_fix_from": sem_fix_revision},
                       {"curriculum_transfer_horizon_fix_pin": "d" * 40}):
            with self.assertRaises(ci.Blocked):
                ci.revision_targets({**self.target, **change}, history)
        invalid = dict(self.target)
        invalid.pop("curriculum_transfer_horizon_fix_pin")
        with self.assertRaises(ci.Blocked):
            ci.revision_targets(invalid, history)

    def test_contract_gap_unverified_new_product_revision_blocks_execution(self):
        self.contract_gap_target()
        for product_history, expected in ((["b" * 40], "BLOCKED"),
                                          (["b" * 40, "c" * 40], "PASS")):
            with self.subTest(expected=expected), \
                    patch.object(self.api, "history", side_effect=lambda repo, target:
                                 product_history if repo == "english" else self.api.hist), \
                    patch.object(ci, "verify", return_value="PASS") as verify, patch.object(ci, "record"):
                bad = ci.run(self.api, "english-content", self.target,
                             [(self.api.hist[-1], ["content-quality"])])
                self.assertEqual(bad, expected == "BLOCKED")
                if expected == "BLOCKED":
                    verify.assert_not_called()
                else:
                    self.assertEqual(verify.call_args.args[2]["e02_product_revisions"], product_history)
                self.assertEqual(self.api.results[-1][3], expected)

    def test_contract_gap_missing_invalid_or_out_of_order_adoption_fails_closed(self):
        self.contract_gap_target()
        for missing in ("contract_gap_from", "contract_gap_pin",
                        "contract_gap_product_revision", "int03_from", "int03_pin"):
            with self.subTest(missing=missing):
                target = dict(self.target)
                del target[missing]
                with self.assertRaises(ci.Blocked):
                    ci.revision_targets(target, self.api.hist)
        for field, values in (
                ("contract_gap_from", ("9" * 40, "2" * 40, "3" * 40, "short", None)),
                ("contract_gap_pin", ("short", None, "G" * 40)),
                ("contract_gap_product_revision", ("short", None, "b" * 40))):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ci.Blocked):
                    ci.revision_targets({**self.target, field: value}, self.api.hist)

    def test_e02_e03_unverified_product_revision_blocks_before_private_execution(self):
        self.target.update(e02_from="d" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["0" * 40])
        for stage in ("e02", "e03"):
            with self.subTest(stage=stage):
                if stage == "e03":
                    self.target.update(e03_from="e" * 40, e03_pin="9" * 40)
                with patch.object(ci, "verify") as verify, patch.object(ci, "record"):
                    self.assertTrue(ci.run(self.api, "english-content", self.target,
                                           [(self.api.hist[-1], ["content-quality"])]))
                    verify.assert_not_called()
                self.assertEqual(self.api.results[-1][3], "BLOCKED")

    def test_e02_missing_adoption_sha_is_not_silently_exempt(self):
        self.target.update(e02_from="0" * 40, e02_pin="f" * 40,
                           e02_product_revisions=["b" * 40])
        with self.assertRaises(ci.Blocked):
            ci.select_work(self.api, "english-content", self.target, "", "ci[bot]")

    def test_manual_reruns_full_sha_even_when_it_passed(self):
        sha = self.api.hist[0]
        self.api.status_map[sha] = [status("one"), status("two")]
        self.assertEqual(ci.select_work(self.api, "english", self.target, sha, "ci[bot]"),
                         [(sha, ["one", "two"])])

    def test_invalid_unreachable_or_short_sha_is_rejected(self):
        for sha in ["main", "a" * 7, "A" * 40, "f" * 40, "../main"]:
            with self.assertRaises(ci.Blocked):
                ci.select_work(self.api, "english", self.target, sha, "ci[bot]")

    def test_failure_is_attributed_to_exact_repo_sha_and_pin(self):
        work = [(self.api.hist[0], ["one"]), (self.api.hist[1], ["two"])]
        with patch.object(ci, "verify", side_effect=["FAIL", "PASS"]), patch.object(ci, "record"):
            self.assertFalse(ci.run(self.api, "english", self.target, work))
        self.assertEqual(self.api.results,
                         [("english", self.api.hist[0], "one", "RUNNING", "a" * 40),
                          ("english", self.api.hist[0], "one", "FAIL", "a" * 40),
                          ("english", self.api.hist[1], "two", "RUNNING", "a" * 40),
                          ("english", self.api.hist[1], "two", "PASS", "a" * 40)])

    def test_setup_failure_does_not_advance_past_missing_result(self):
        with patch.object(ci, "verify", side_effect=ci.Blocked("denied")) as verify, patch.object(ci, "record"):
            self.assertTrue(ci.run(self.api, "english", self.target,
                                   [(self.api.hist[0], ["one"]), (self.api.hist[1], ["one"])]))
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(self.api.results[-1][3], "BLOCKED")

    def test_historical_test_failure_does_not_fail_current_head(self):
        work = [(self.api.hist[-1], ["one"]), (self.api.hist[0], ["one"])]
        with patch.object(ci, "verify", side_effect=["PASS", "FAIL"]), patch.object(ci, "record"):
            self.assertFalse(ci.run(self.api, "english", self.target, work))
        self.assertEqual(self.api.results[-1][3], "FAIL")

    def test_previously_failed_head_blocks_even_when_no_new_work(self):
        head = self.api.hist[-1]
        self.api.status_map[head] = [status("one", "failure"), status("two")]
        with patch.object(ci, "CONFIG", {**ci.CONFIG, "verification_evidence_version": 0}), \
                patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "private",
                                     "GITHUB_SHA": "b" * 40, "GITHUB_RUN_ID": "123",
                                     "SOURCE_REPOSITORY": "english", "SOURCE_SHA": ""}), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True, return_value={"login": "ci[bot]"}), \
                patch.object(ci, "select_work", return_value=[]), \
                patch.object(ci, "run", return_value=False):
            self.assertEqual(ci.main(), 1)

    def test_pat_identity_is_used_without_app_bot_suffix(self):
        def request(path):
            return ({"login": "token-owner"} if path == "/user" else
                    {"sha": self.api.hist[-1]})
        with patch.object(ci, "CONFIG", {**ci.CONFIG, "verification_evidence_version": 0}), \
                patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "private",
                                     "GITHUB_SHA": "b" * 40,
                                     "SOURCE_REPOSITORY": "english", "SOURCE_SHA": ""}), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True,
                             side_effect=request) as requests, \
                patch.object(ci, "select_work", return_value=[]) as select, \
                patch.object(ci, "run", return_value=False), \
                patch.object(ci, "current_head_gate", return_value="PASS"), \
                patch.object(ci, "historical_audit", return_value="PASS"):
            self.assertEqual(ci.main(), 0)
        requests.assert_any_call("/user")
        self.assertEqual(select.call_args.args[4], "token-owner")

    def test_invalid_token_identity_is_blocked_before_source_access(self):
        with patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "invalid",
                                     "SOURCE_REPOSITORY": "all", "SOURCE_SHA": ""}), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True,
                             side_effect=ci.Blocked("denied")), \
                patch.object(ci, "select_work") as select:
            with self.assertRaises(ci.Blocked):
                ci.main()
        select.assert_not_called()

    def test_status_write_failure_never_runs_tests_or_reports_pass(self):
        with patch.object(self.api, "status", side_effect=ci.Blocked("denied")), \
                patch.object(ci, "verify") as verify, patch.object(ci, "record") as record:
            self.assertTrue(ci.run(self.api, "english", self.target,
                                   [(self.api.hist[0], ["one"])]))
        verify.assert_not_called()
        self.assertEqual(record.call_args.args[3], "BLOCKED")


class PolicyGateTests(unittest.TestCase):
    def setUp(self):
        self.head = "e" * 40
        self.workflow = "b" * 40
        self.target = {"baseline": "a" * 40, "pin": "a" * 40,
                       "suites": ["one", "two"]}
        self.api = FakeAPI()
        self.api.status_map = {
            sha: [status("one"), status("two")] for sha in self.api.hist
        }
        self.env = {"CENTRAL_CI_TOKEN": "private", "GITHUB_SHA": self.workflow,
                    "GITHUB_RUN_ID": "123", "SOURCE_REPOSITORY": "english",
                    "SOURCE_SHA": ""}
        self.config = {"owner": "phatnguyen03022001", "batch_size": 3,
                       "targets": {"english": self.target}}

    def execute(self, *, no_work=True):
        with patch.object(ci, "CONFIG", self.config), \
                patch.dict(os.environ, self.env), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True,
                             side_effect=self.request):
            if no_work:
                with patch.object(ci, "select_work", return_value=[]):
                    return ci.main()
            return ci.main()

    def request(self, path, payload=None):
        if path == "/user":
            return {"login": "ci[bot]"}
        if path.endswith("/commits/main"):
            return {"sha": getattr(self.api, "current_head", self.head)}
        raise AssertionError("Unexpected API request: " + path)

    def test_head_pass_does_not_claim_historical_pass(self):
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(), 0)
        self.assertIn("CURRENT_HEAD_PASS", logs.getvalue())
        self.assertIn("HISTORICAL_NOT_RUN", logs.getvalue())
        self.assertNotIn("HISTORICAL_PASS", logs.getvalue())
        self.env["CI_MODE"] = "historical"
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 0)
        self.assertIn("HISTORICAL_PASS", logs.getvalue())
        self.assertNotIn("CURRENT_HEAD_PASS", logs.getvalue())

    def test_head_pass_with_previously_recorded_historical_failure(self):
        old_sha = self.api.hist[0]
        self.api.status_map[old_sha][0] = status("one", "failure")
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(), 0)
        self.assertIn("CURRENT_HEAD_PASS", logs.getvalue())
        self.assertIn("HISTORICAL_NOT_RUN", logs.getvalue())
        self.env["CI_MODE"] = "historical"
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 1)
        self.assertIn(old_sha, logs.getvalue())
        self.assertIn("HISTORICAL_FAIL", logs.getvalue())
        self.assertEqual(self.api.status_map[old_sha][0]["state"], "failure")
        self.assertEqual(self.api.results, [])

    def test_head_fail_with_all_history_passing(self):
        self.api.status_map[self.head][0] = status("one", "failure")
        self.assertEqual(self.execute(), 1)

    def test_head_fail_with_history_fail(self):
        self.api.status_map[self.head][0] = status("one", "failure")
        self.api.status_map[self.api.hist[0]][0] = status("one", "failure")
        self.assertEqual(self.execute(), 1)

    def test_missing_or_untrusted_head_status_is_blocked(self):
        defects = [
            [status("one")],
            [status("one", creator="other"), status("two")],
            [status("one", pin="c" * 40), status("two")],
            [status("one", workflow="c" * 40), status("two")],
            [status("one", state="pending"), status("two")],
            [status("one", state="error"), status("two")],
            [status("one", url="https://example.org/other"), status("two")],
            [status("one", description="PASS wf=broken pin=" + "a" * 40), status("two")],
        ]
        for latest in defects:
            with self.subTest(statuses=latest):
                self.api.status_map[self.head] = latest
                self.assertEqual(self.execute(), 1)

    def test_latest_pending_or_foreign_context_cannot_reuse_older_pass(self):
        self.api.status_map[self.head] = [status("one", "pending"), status("one"),
                                           status("two")]
        self.assertEqual(self.execute(), 1)
        self.api.status_map[self.head] = [status("one", creator="other"),
                                           status("one"), status("two")]
        self.assertEqual(self.execute(), 1)

    def test_history_infrastructure_error_and_incomplete_history_block(self):
        self.env["CI_MODE"] = "historical"
        self.api.status_map[self.api.hist[0]][0] = status("one", "error")
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 1)
        self.assertIn("HISTORICAL_BLOCKED", logs.getvalue())
        self.api.status_map[self.api.hist[0]] = [status("one")]
        with contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 1)
        self.assertIn("HISTORICAL_INCOMPLETE", logs.getvalue())
        self.assertEqual(self.api.results, [])

    def test_default_current_mode_does_not_select_or_audit_history(self):
        self.api.status_map[self.api.hist[0]] = []
        with patch.object(self.api, "statuses", wraps=self.api.statuses) as statuses, \
                patch.object(ci, "verify", return_value="PASS") as verify, \
                patch.object(ci, "historical_audit", wraps=ci.historical_audit) as audit, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.execute(no_work=False), 0)
        audit.assert_not_called()
        verify.assert_not_called()
        self.assertTrue(all(call.args[1] == self.head for call in statuses.call_args_list))
        self.assertIn("HISTORICAL_NOT_RUN", output.getvalue())

    def test_explicit_historical_mode_is_read_only_and_reports_incomplete(self):
        self.env["CI_MODE"] = "historical"
        self.api.status_map[self.api.hist[0]][0] = status("one", "failure")
        self.api.status_map[self.api.hist[1]] = []
        with patch.object(ci, "verify", return_value="PASS") as verify, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.execute(no_work=False), 1)
        verify.assert_not_called()
        self.assertEqual(self.api.results, [])
        self.assertIn("HISTORICAL_INCOMPLETE", output.getvalue())
        self.assertIn('"failed_suites": 1', output.getvalue())
        self.assertNotIn("CURRENT_HEAD_PASS", output.getvalue())

    def test_historical_main_advancement_blocks_without_writes_or_regressions(self):
        self.env["CI_MODE"] = "historical"
        original = self.api.statuses
        def advancing(repo, sha):
            self.api.current_head = "f" * 40
            return original(repo, sha)
        with patch.object(self.api, "statuses", side_effect=advancing), \
                patch.object(ci, "verify") as verify, contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 1)
        verify.assert_not_called()
        self.assertEqual(self.api.results, [])
        self.assertIn("main advanced during verification", logs.getvalue())
        self.assertIn("HISTORICAL_BLOCKED", logs.getvalue())

    def test_explicit_full_mode_cannot_reuse_passing_statuses(self):
        self.api.status_map[self.head] = [status("one"), status("two")]
        with patch.object(ci, "CONFIG", self.config), \
                patch.object(ci, "GitHub", return_value=self.api), \
                patch.object(self.api, "request", create=True, side_effect=self.request), \
                patch.dict(os.environ, self.env | {"CI_MODE": "full", "SOURCE_REPOSITORY": "all"}, clear=True), \
                patch.object(ci, "verify", return_value="PASS") as verify, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ci.main(), 0)
        self.assertEqual([call.args[3] for call in verify.call_args_list], ["one", "two"])

    def test_full_mode_cannot_select_only_one_repo_or_historical_revision(self):
        for repository, sha in (("english", ""), ("all", self.api.hist[0])):
            with self.subTest(repository=repository, sha=sha):
                self.env.update(CI_MODE="full", SOURCE_REPOSITORY=repository, SOURCE_SHA=sha)
                with self.assertRaisesRegex(ci.Blocked, "Full verification requires all current"):
                    self.execute(no_work=False)

    def test_current_missing_or_untrusted_evidence_executes_only_missing_suites(self):
        for evidence in ([], [status("one", pin="f" * 40)],
                         [status("one", workflow="f" * 40)],
                         [status("one", creator="foreign")],
                         [status("one", url="https://example.org/untrusted")]):
            with self.subTest(evidence=evidence):
                self.api.results.clear()
                self.api.status_map[self.head] = evidence + [status("two")]
                with patch.object(ci, "verify", return_value="PASS") as verify, \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.execute(no_work=False), 0)
                verify.assert_called_once()
                self.assertEqual(verify.call_args.args[1], self.head)
                self.assertEqual(verify.call_args.args[3], "one")
                self.assertEqual([r[3] for r in self.api.results], ["RUNNING", "PASS"])

    def test_trusted_current_failure_cannot_be_relabelled_pass(self):
        self.api.status_map[self.head] = [status("one", "failure"), status("two")]
        with patch.object(ci, "verify") as verify, contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 1)
        verify.assert_not_called()
        self.assertIn("CURRENT_HEAD_FAIL", logs.getvalue())
        self.assertEqual(self.api.results, [])

    def test_historical_mode_rejects_exact_sha_and_unknown_mode(self):
        self.env.update(CI_MODE="historical", SOURCE_SHA=self.api.hist[0])
        with self.assertRaisesRegex(ci.Blocked, "does not accept an exact SHA"):
            self.execute(no_work=False)
        self.env.update(CI_MODE="unknown", SOURCE_SHA="")
        with self.assertRaisesRegex(ci.Blocked, "Unsupported CI mode"):
            self.execute(no_work=False)
        self.assertEqual(self.api.results, [])

    def test_head_moves_while_reading_final_statuses(self):
        def statuses(repo, sha):
            self.api.current_head = "f" * 40
            return self.api.status_map.get(sha, [])
        with patch.object(self.api, "statuses", side_effect=statuses), \
                contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(), 1)
        self.assertIn("CURRENT_HEAD_BLOCKED", logs.getvalue())
        self.assertNotIn("CURRENT_HEAD_PASS", logs.getvalue())

    def test_invalid_engine_pin_blocks_before_work(self):
        self.target["pin"] = "main"
        self.assertEqual(self.execute(), 1)

    def test_head_moves_during_verification(self):
        self.api.current_head = self.head
        def move_head(api, repo, target, work, **kwargs):
            self.api.current_head = "f" * 40
            return False
        with patch.object(ci, "run", side_effect=move_head), \
                contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(), 1)
        self.assertIn("CURRENT_HEAD_BLOCKED", logs.getvalue())
        self.assertNotIn("CURRENT_HEAD_PASS", logs.getvalue())

    def test_manual_historical_test_fail_does_not_fail_passing_head(self):
        self.env["SOURCE_SHA"] = self.api.hist[0]
        with patch.object(ci, "verify", return_value="FAIL"), \
                contextlib.redirect_stdout(io.StringIO()) as logs:
            self.assertEqual(self.execute(no_work=False), 0)
        self.assertIn('"outcome": "FAIL"', logs.getvalue())
        self.assertIn("HISTORICAL_NOT_RUN", logs.getvalue())
        self.assertIn("CURRENT_HEAD_PASS", logs.getvalue())
        self.assertEqual([result[1] for result in self.api.results],
                         [self.api.hist[0]] * 4)

    def test_manual_historical_rerun_cannot_skip_failing_head(self):
        self.env["SOURCE_SHA"] = self.api.hist[0]
        self.api.status_map[self.head][0] = status("one", "failure")
        with patch.object(ci, "verify", return_value="PASS"), \
                patch.object(ci, "record"):
            self.assertEqual(self.execute(no_work=False), 1)

    def test_historical_failure_rerun_keeps_old_evidence_and_actual_new_result(self):
        old_sha = self.api.hist[0]
        old = status("one", "failure")
        self.api.status_map[old_sha] = [old, status("two")]
        with patch.object(ci, "verify", return_value="PASS"), \
                patch.object(ci, "record"), \
                patch.dict(os.environ, self.env):
            ci.run(self.api, "english", self.target, [(old_sha, ["one"])])
        self.assertEqual(self.api.results[-1][3], "PASS")
        self.assertIs(old, self.api.status_map[old_sha][-2])
        self.assertEqual(old["state"], "failure")

    def test_history_selection_uses_current_workflow_identity_only_for_head(self):
        self.api.status_map[self.head] = [
            status("one", workflow="c" * 40), status("two", workflow="c" * 40)
        ]
        work = ci.select_work(self.api, "english", self.target, "", "ci[bot]",
                              workflow_sha=self.workflow)
        self.assertEqual(work, [(self.head, ["one", "two"])])

    def test_authentication_and_status_publication_fail_closed(self):
        self.env["CENTRAL_CI_TOKEN"] = ""
        with patch.object(ci, "CONFIG", self.config), patch.dict(os.environ, self.env):
            with self.assertRaises(ci.Blocked):
                ci.main()
        self.env["CENTRAL_CI_TOKEN"] = "private"
        self.api.status_map[self.head] = []
        with patch.object(ci, "verify", return_value="PASS"), \
                patch.object(self.api, "status", side_effect=ci.Blocked("denied")):
            self.assertEqual(self.execute(no_work=False), 1)


class HistoricalAttributionTests(unittest.TestCase):
    def setUp(self):
        self.repo = "english-content"
        self.source = "1" * 40
        self.head = "2" * 40
        self.old_pin = "a" * 40
        self.required_pin = "b" * 40
        self.workflow = "c" * 40
        self.history = [self.source, self.head]
        self.target = {"baseline": self.source, "pin": self.required_pin,
                       "suites": ["one"]}
        self.api = FakeAPI()
        self.api.hist = self.history
        self.runs = {}
        self.api.historical_run = self.runs.get
        self.api.public_history = lambda sha: {self.old_pin, self.required_pin, self.workflow}
        self.api.workflow_config = lambda sha: {"targets": {self.repo: {
            "pin": self.old_pin, "e02_pin": self.required_pin, "suites": ["one"]}}}

    def item(self, run, pin, state="success", **overrides):
        item = status("one", state, pin, workflow=self.workflow,
                      url=f"https://github.com/{ci.CONFIG['owner']}/english-action/actions/runs/{run}")
        item.update(url=f"https://api.github.com/repos/{ci.CONFIG['owner']}/{self.repo}/statuses/{self.source}",
                    created_at="2026-01-01T00:00:00Z")
        item.update(overrides)
        return item

    def evidence(self, run, pin, outcome="PASS", **overrides):
        record = {"repository": f"{ci.CONFIG['owner']}/{self.repo}",
                  "source_sha": self.source, "workflow_sha": self.workflow,
                  "pin": pin, "suite": "one", "outcome": outcome,
                  "timestamp": "2026-01-01T00:00:01.000Z", "attempt": 1}
        record.update(overrides)
        self.runs[str(run)] = {"meta": {"id": int(run), "head_sha": self.workflow,
            "path": ".github/workflows/central-private-ci.yml", "head_branch": "main",
            "event": "workflow_dispatch", "status": "completed", "run_attempt": 1,
            "repository": {"full_name": f"{ci.CONFIG['owner']}/english-action"},
            "head_repository": {"full_name": f"{ci.CONFIG['owner']}/english-action"}},
            "records": [record], "unavailable_attempts": []}

    def audit(self, items):
        self.api.status_map[self.source] = items
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = ci.historical_audit(self.api, self.repo, self.target,
                                         self.history, "ci[bot]", self.workflow)
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        return result, records[-1], records[:-1]

    def test_old_pass_is_history_not_newer_compatibility(self):
        self.evidence(101, self.old_pin)
        result, summary, details = self.audit([self.item(101, self.old_pin)])
        self.assertEqual(result, "INCOMPLETE")
        self.assertEqual(summary.get("trusted_pass_suites"), 1)
        self.assertEqual(summary.get("compatibility_not_verified"), 1)
        self.assertEqual(summary.get("missing_evidence_suites"), 0)
        self.assertEqual(summary.get("invalid_attribution_suites"), 0)
        self.assertTrue(any(row.get("pin") == self.old_pin and row.get("outcome") == "PASS"
                            for row in details))

    def test_newer_pass_does_not_erase_older_confirmed_fail(self):
        self.evidence(101, self.old_pin, "FAIL")
        self.evidence(102, self.required_pin)
        result, summary, details = self.audit([self.item(102, self.required_pin),
                                              self.item(101, self.old_pin, "failure")])
        self.assertEqual(result, "FAIL")
        self.assertEqual(summary.get("failed_suites"), 1)
        self.assertEqual(summary.get("compatibility_passed_suites"), 1)
        self.assertTrue(any(row.get("pin") == self.old_pin and row.get("outcome") == "FAIL"
                            for row in details))

    def test_plausible_description_without_matching_execution_never_passes(self):
        self.evidence(101, self.required_pin, source_sha=self.head)
        result, summary, _ = self.audit([self.item(101, self.required_pin)])
        self.assertNotEqual(result, "PASS")
        self.assertEqual(summary.get("invalid_attribution_suites"), 1)

    def test_wrong_pin_and_missing_status_are_distinct(self):
        self.evidence(101, self.old_pin)
        _, wrong, _ = self.audit([self.item(101, self.old_pin)])
        _, missing, _ = self.audit([])
        self.assertEqual(wrong.get("other_pin_evidence_suites"), 1)
        self.assertEqual(missing.get("missing_evidence_suites"), 1)
        self.assertEqual(missing.get("other_pin_evidence_suites"), 0)

    def test_verified_original_pin_pass_and_fail_remain_distinct(self):
        self.evidence(101, self.required_pin)
        result, summary, _ = self.audit([self.item(101, self.required_pin)])
        self.assertEqual(result, "PASS")
        self.assertEqual(summary["trusted_pass_suites"], 1)
        self.evidence(102, self.required_pin, "FAIL")
        result, summary, _ = self.audit([self.item(102, self.required_pin, "failure")])
        self.assertEqual(result, "FAIL")
        self.assertEqual(summary["failed_suites"], 1)

    def test_adjacent_declared_pin_boundaries_are_independent_of_compatibility(self):
        adjacent = "3" * 40
        self.history.insert(1, adjacent)
        self.target["historical_pins"] = [[self.source, self.old_pin], [adjacent, self.required_pin]]
        mapping = ci.historical_declared_pins(self.target, self.history,
                                               self.api.public_history(self.workflow))
        self.assertEqual(mapping, {self.source: self.old_pin, adjacent: self.required_pin,
                                   self.head: self.required_pin})
        self.assertEqual(ci.revision_targets(self.target, self.history)[self.source]["pin"],
                         self.required_pin)
        self.evidence(101, self.old_pin)
        _, _, details = self.audit([self.item(101, self.old_pin)])
        evidence = next(row for row in details if row.get("kind") == "HISTORICAL_EXECUTION")
        self.assertEqual(evidence["declared_pin"], self.old_pin)
        self.assertEqual(evidence["required_pin"], self.required_pin)

    def test_missing_out_of_order_or_unknown_declared_pin_fails_closed(self):
        for pairs in ([[self.source, self.old_pin], ["4" * 40, self.required_pin]],
                      [[self.head, self.old_pin], [self.source, self.required_pin]],
                      [[self.source, "4" * 40], [self.head, self.required_pin]],
                      [[self.source, self.old_pin], [self.source, self.required_pin]]):
            with self.subTest(pairs=pairs):
                self.target["historical_pins"] = pairs
                with self.assertRaises(ci.Blocked):
                    self.audit([])

    def test_f01_schema_boundary_must_precede_or_equal_declared_adoption(self):
        self.target["historical_pins"] = [[self.source, self.required_pin]]
        for f01_from in ("4" * 40, self.head):
            with self.subTest(f01_from=f01_from):
                self.target["f01_from"] = f01_from
                with self.assertRaises(ci.Blocked):
                    self.audit([])

    def test_status_integrity_and_source_attribution_are_fail_closed(self):
        self.evidence(101, self.required_pin)
        defects = ({"url": "https://api.github.com/repos/other/repo/statuses/" + self.source},
                   {"creator": {"login": "foreign"}},
                   {"description": "private-text-do-not-print"},
                   {"state": "failure"}, {"target_url": "https://example.org/run/101"},
                   {"created_at": "2026-01-01T01:00:00Z"},
                   {"description": 42})
        for defect in defects:
            with self.subTest(defect=defect):
                result, summary, details = self.audit([self.item(101, self.required_pin, **defect)])
                self.assertNotEqual(result, "PASS")
                self.assertEqual(summary["invalid_attribution_suites"], 1)
                self.assertEqual(summary["trusted_pass_suites"], 0)
                self.assertNotIn("private-text-do-not-print", json.dumps(details))

    def test_run_identity_and_original_config_are_verified(self):
        self.evidence(101, self.required_pin)
        item = self.item(101, self.required_pin)
        for field, wrong in (("head_sha", "d" * 40), ("head_branch", "other"),
                             ("path", ".github/workflows/untrusted.yml"),
                             ("event", "pull_request"), ("id", 102)):
            with self.subTest(field=field):
                with patch.dict(self.runs["101"]["meta"], {field: wrong}):
                    result, summary, _ = self.audit([item])
                self.assertNotEqual(result, "PASS")
                self.assertEqual(summary["invalid_attribution_suites"], 1)
        for config in ({"targets": {self.repo: {"pin": self.old_pin, "suites": ["one"]}}},
                       {"targets": {self.repo: {"pin": self.required_pin, "suites": ["other"]}}}):
            with self.subTest(config=config), patch.object(self.api, "workflow_config", return_value=config):
                result, summary, _ = self.audit([item])
                self.assertNotEqual(result, "PASS")
                self.assertEqual(summary["invalid_attribution_suites"], 1)

    def test_unverified_run_and_unknown_engine_are_not_missing_status(self):
        item = self.item(101, self.required_pin)
        result, summary, details = self.audit([item])
        self.assertEqual(result, "INCOMPLETE")
        self.assertEqual(summary["unverified_suites"], 1)
        self.assertEqual(summary["missing_evidence_suites"], 0)
        self.evidence(102, "4" * 40)
        _, summary, _ = self.audit([self.item(102, "4" * 40)])
        self.assertEqual(summary["invalid_attribution_suites"], 1)
        self.assertEqual(summary["trusted_pass_suites"], 0)
        self.evidence(103, self.required_pin, source_sha=self.head)
        self.runs["103"]["unavailable_attempts"] = [1]
        _, summary, _ = self.audit([self.item(103, self.required_pin)])
        self.assertEqual(summary["unverified_suites"], 1)

    def test_wrong_pin_execution_does_not_supersede_required_pin_pass(self):
        self.evidence(101, self.required_pin)
        self.evidence(102, self.old_pin)
        result, summary, _ = self.audit([self.item(102, self.old_pin), self.item(101, self.required_pin)])
        self.assertEqual(result, "PASS")
        self.assertEqual(summary["trusted_pass_statuses"], 2)
        self.assertEqual(summary["compatibility_passed_suites"], 1)
        self.assertEqual(summary["wrong_pin_only_suites"], 0)

    def test_invalid_or_pending_newer_status_preserves_history_but_not_readiness(self):
        self.evidence(101, self.required_pin)
        self.evidence(102, self.required_pin, source_sha=self.head)
        for newer in (self.item(102, self.required_pin), self.item(102, self.required_pin, "pending")):
            with self.subTest(state=newer["state"]):
                result, summary, _ = self.audit([newer, self.item(101, self.required_pin)])
                self.assertNotEqual(result, "PASS")
                self.assertEqual(summary["trusted_pass_suites"], 1)
                self.assertEqual(summary["compatibility_not_verified"], 1)

    def test_missing_status_and_pending_are_reported_separately(self):
        _, missing, _ = self.audit([])
        self.assertEqual(missing.get("missing_status_suites"), 1)
        self.evidence(101, self.required_pin)
        _, pending, _ = self.audit([self.item(101, self.required_pin, "pending")])
        self.assertEqual(pending.get("missing_status_suites"), 0)
        self.assertEqual(pending["missing_evidence_suites"], 1)

    def test_invalid_attribution_reports_redacted_reason(self):
        self.evidence(101, self.required_pin, source_sha=self.head)
        _, _, details = self.audit([self.item(101, self.required_pin)])
        self.assertTrue(any(row.get("kind") == "HISTORICAL_EVIDENCE_GAP" and
                            row.get("reason") == "EXECUTION_RECORD_MISMATCH" for row in details))

    def test_log_parser_ignores_other_jobs_and_private_output(self):
        self.evidence(101, self.required_pin)
        record = self.runs["101"]["records"][0]
        line = record["timestamp"] + " " + json.dumps({**record, "private": "never-print"})
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("0_verify-private-revisions.txt", line + "\nprivate-text-do-not-print")
            archive.writestr("1_untrusted-job.txt", line)
            archive.writestr("verify-private-revisions/system.txt", line)
        records = ci.historical_log_records(data.getvalue(), 2)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["attempt"], 2)
        self.assertNotIn("never-print", json.dumps(records))
        with self.assertRaises(ci.Blocked):
            ci.historical_log_records(b"not a zip", 1)

    def test_missing_central_job_log_is_unavailable_not_false_execution_proof(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("0_untrusted-verify-private-revisions.txt", "untrusted")
        with self.assertRaises(ci.Blocked):
            ci.historical_log_records(data.getvalue(), 1)

    def test_signed_log_redirect_never_forwards_token(self):
        original = ci.urllib.request.Request("https://api.github.com/logs",
                                             headers={"Authorization": "Bearer private"})
        redirected = ci.LogRedirect().redirect_request(original, None, 302, "", {},
                                                        "https://example.org/signed-log")
        self.assertFalse(redirected.has_header("Authorization"))
        with self.assertRaises(ci.Blocked):
            ci.LogRedirect().redirect_request(original, None, 302, "", {}, "http://example.org/log")

    def test_run_evidence_is_cached_across_suites_and_retains_attempts(self):
        api = ci.GitHub("redacted")
        with patch.object(api, "request", return_value={"run_attempt": 2}) as request, \
                patch.object(api, "run_logs", side_effect=[b"log1", b"log2"]) as logs, \
                patch.object(ci, "historical_log_records", side_effect=[[{"attempt": 1}], [{"attempt": 2}]]):
            self.assertEqual(api.historical_run("101")["records"], [{"attempt": 1}, {"attempt": 2}])
            self.assertEqual(api.historical_run("101")["records"], [{"attempt": 1}, {"attempt": 2}])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(logs.call_count, 2)


class HistoryTests(unittest.TestCase):
    def test_compare_paginates_more_than_one_page_against_immutable_head(self):
        baseline, head = "0" * 40, f"{150:040x}"
        requests = []
        api = ci.GitHub("redacted")
        def request(path, payload=None):
            requests.append(path)
            if path.endswith("/commits/main"):
                return {"sha": head}
            page = 1 if "&page=1" in path else 2
            numbers = range(1, 101) if page == 1 else range(101, 151)
            return {"status": "ahead", "commits": [{"sha": f"{n:040x}"} for n in numbers]}
        with patch.object(api, "request", side_effect=request):
            history = api.history("english", {"baseline": baseline})
        self.assertEqual(len(history), 151)
        self.assertEqual(history[0], baseline)
        self.assertEqual(history[-1], head)
        self.assertTrue(all(baseline + "..." + head in p for p in requests[1:]))
        self.assertIn("page=2", requests[-1])

    def test_divergence_or_truncated_history_blocks_instead_of_advancing(self):
        for comparison in [{"status": "diverged", "commits": []},
                           {"status": "ahead", "commits": []}]:
            api = ci.GitHub("redacted")
            with patch.object(api, "request", side_effect=[{"sha": "b" * 40}, comparison]):
                with self.assertRaises(ci.Blocked):
                    api.history("english", {"baseline": "a" * 40})

    def test_status_ledger_is_paginated(self):
        api = ci.GitHub("redacted")
        with patch.object(api, "request", side_effect=[[status("one")] * 100, [status("two")]]) as request:
            self.assertEqual(len(api.statuses("english", "a" * 40)), 101)
        self.assertIn("page=2", request.call_args.args[0])

    def test_status_payload_preserves_outcome_and_workflow_attribution(self):
        api = ci.GitHub("redacted")
        with patch.dict(os.environ, {"GITHUB_SHA": "b" * 40, "GITHUB_RUN_ID": "123"}), \
                patch.object(api, "request") as request:
            api.status("english-content", "a" * 40, "spawn-draft", "BLOCKED", "c" * 40)
        path, payload = request.call_args.args
        self.assertEqual(path, "/repos/phatnguyen03022001/english-content/statuses/" + "a" * 40)
        self.assertEqual(payload["state"], "error")
        self.assertIn("wf=" + "b" * 40, payload["description"])
        self.assertIn("pin=" + "c" * 40, payload["description"])
        self.assertTrue(payload["target_url"].endswith("/123"))

    def test_http_denial_reports_endpoint_and_code_without_response_or_token(self):
        api = ci.GitHub("credential-not-for-logs")
        denied = urllib.error.HTTPError("https://api.github.com/private",
                                       403, "private response text", {}, None)
        with patch.object(ci.urllib.request, "urlopen", side_effect=denied):
            with self.assertRaises(ci.Blocked) as raised:
                api.request("/repos/owner/repository/commits/main")
        message = str(raised.exception)
        self.assertIn("GET /repos/owner/repository/commits/main: HTTP 403", message)
        self.assertNotIn("private response text", message)
        self.assertNotIn("credential-not-for-logs", message)

    def test_auth_missing_is_blocked(self):
        with patch.dict(os.environ, {"CENTRAL_CI_TOKEN": ""}):
            with self.assertRaises(ci.Blocked):
                ci.main()


class IsolationTests(unittest.TestCase):
    @staticmethod
    def synthetic_content_checkout(repo, sha, path, token=None):
        if repo == "english-content":
            (path / "schemas").mkdir(parents=True)
        elif repo == "english-action":
            regression = path / "tests" / "english-content" / "test_source_bindings.py"
            regression.parent.mkdir(parents=True)
            regression.touch()
        else:
            raise AssertionError("Unexpected synthetic repository")

    def test_transfer_horizon_adoption_requires_exact_curriculum_regression_count(self):
        for active, count in ((False, 84), (True, 86)):
            with self.subTest(active=active), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                target = {"pin": "b" * 40, "f01_active": False, "e02_active": True,
                          "e02_product_revisions": ["d" * 40],
                          "curriculum_enforcement_active": True,
                          "curriculum_semantic_evidence_fix_active": True,
                          "curriculum_transfer_horizon_fix_active": active}

                def checkout(repo, sha, path, token=None):
                    if repo == "english":
                        path.mkdir()
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-content":
                        integration = path / "tests/integration"
                        integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py",
                                     "test_curriculum_contract.py"):
                            (integration / name).touch()
                        (path / "tools").mkdir()
                        (path / "tools/foundation_authority.py").touch()
                    else:
                        (path / "english_action/content").mkdir(parents=True)
                        (path / "english_action/content/foundation_authority.py").touch()

                with patch.object(ci, "checkout", side_effect=checkout), \
                        patch.object(ci, "command", return_value=True) as command, \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ci.verify("english-content", "a" * 40, target,
                                               "content-quality", "secret"), "PASS")
                calls = [call for call in command.call_args_list
                         if "test_curriculum_contract.py" in call.args[0]]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].kwargs["expected_tests"], count)
                self.assertNotIn("CENTRAL_CI_TOKEN", calls[0].kwargs["env"])

    def test_child_commands_have_no_credentials_or_public_workflow_output_files(self):
        with patch.dict(os.environ, {"CENTRAL_CI_TOKEN": "do-not-pass", "GITHUB_TOKEN": "hidden",
                                     "GIT_CONFIG_COUNT": "1", "GITHUB_STEP_SUMMARY": "private"}):
            env = ci.clean_env()
        self.assertNotIn("CENTRAL_CI_TOKEN", env)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertNotIn("GITHUB_STEP_SUMMARY", env)

    def test_test_stdout_stderr_are_redacted_and_nonzero_is_failure(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(ci.command([sys.executable, "-c",
                "import sys; print('private'); print('private', file=sys.stderr); sys.exit(1)"], Path(tmp)))
        self.assertEqual(output.getvalue(), "")


    def test_unittest_counts_are_numeric_only_and_raw_diagnostics_stay_private(self):
        script = ("import sys; print('private stdout'); "
                  "print('private fixture and secret', file=sys.stderr); "
                  "print('Ran 7 tests in 0.01s', file=sys.stderr); "
                  "print('OK (skipped=2)', file=sys.stderr)")
        counts = []
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertTrue(ci.command([sys.executable, "-c", script], Path(tmp),
                                       test_counts=counts))
        self.assertEqual(counts, [{"tests": 7, "skipped": 2, "failures": 0,
                                  "errors": 0}])
        self.assertEqual(output.getvalue(), "")
        # Zero-exit private commands without discovery evidence cannot claim tests.
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ci.Blocked, "summary unavailable"):
                ci.command([sys.executable, "-c", "print('not tests')"], Path(tmp),
                           test_counts=[])

    def test_failure_diagnostics_expose_only_numeric_counts(self):
        script = ("import sys; "
                  "print('test_hidden (private.Case.test_hidden) ... ok', file=sys.stderr); "
                  "print('test_secret (private.Case.test_secret) ... FAIL', file=sys.stderr); "
                  "print('FAIL: test_secret (private.Case.test_secret)', file=sys.stderr); "
                  "print('AssertionError: private fixture value', file=sys.stderr); "
                  "print('Ran 2 tests in 0.01s', file=sys.stderr); "
                  "print('FAILED (failures=1)', file=sys.stderr); sys.exit(1)")
        counts = []
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                        test_counts=counts))
        self.assertEqual(counts, [{"tests": 2, "skipped": 0, "failures": 1,
                                  "errors": 0}])
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("private", repr(counts))
        self.assertNotIn("secret", repr(counts))

    def test_phase_outcomes_keep_schema_engine_and_private_failures_distinct(self):
        for failed in range(4):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40}), \
                    patch.object(ci, "checkout", side_effect=self.synthetic_content_checkout), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                checks = [i != failed for i in range(4)]
                results = iter([True, True] + checks)
                def run_command(args, cwd, **kwargs):
                    if kwargs.get("test_counts") is not None:
                        kwargs["test_counts"].append({
                            "tests": 9 if kwargs.get("expected_tests") == 9 else 1,
                            "skipped": 0, "failures": 0, "errors": 0,
                        })
                    return next(results)
                with patch.object(ci, "command", side_effect=run_command) as run:
                    self.assertEqual(ci.verify("english-content", "a" * 40,
                                               {"pin": "b" * 40}, "content-quality", "secret"), "FAIL")
                self.assertEqual(run.call_count, 6)
            evidence = json.loads(output.getvalue())
            self.assertEqual(evidence["check_outcomes"],
                             ["FAIL" if i == failed else "PASS" for i in range(4)])

    def test_suite_failure_cannot_be_masked_by_later_success(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"RUNNER_TEMP": tmp}), \
                patch.object(ci, "checkout", side_effect=self.synthetic_content_checkout), \
                patch.object(ci, "command", side_effect=[True, True, True, True, False, True]):
            outcome = ci.verify("english-content", "a" * 40,
                                {"pin": "b" * 40}, "content-quality", "not-in-child")
        self.assertEqual(outcome, "FAIL")

    def test_pre_f01_history_keeps_existing_checks_without_requiring_regression(self):
        def legacy_checkout(repo, sha, path, token=None):
            path.mkdir()
            if repo == "english-content":
                (path / "schemas").mkdir()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40}), \
                patch.object(ci, "checkout", side_effect=legacy_checkout), \
                patch.object(ci, "command") as execute, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            def run_command(args, cwd, **kwargs):
                if kwargs.get("test_counts") is not None:
                    kwargs["test_counts"].append({"tests": 7, "skipped": 0,
                                                   "failures": 0, "errors": 0})
                return True
            execute.side_effect = run_command
            self.assertEqual(ci.verify("english-content", "a" * 40,
                                       {"pin": "b" * 40, "f01_active": False},
                                       "content-quality", "secret"), "PASS")
            self.assertEqual(execute.call_count, 5)
            self.assertTrue(all(call.kwargs.get("expected_tests") is None
                                for call in execute.call_args_list))
            self.assertFalse(any("ENGLISH_CONTENT_SCHEMA_ROOT" in call.kwargs["env"]
                                 for call in execute.call_args_list[2:]))
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["check_outcomes"], ["PASS"] * 3)
        self.assertEqual([count["tests"] for count in evidence["test_counts"]], [7, 7])

    def test_f01_invocation_uses_pinned_engine_and_scoped_real_schema_root(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                        "CENTRAL_CI_TOKEN": "never-pass",
                                        "ENGLISH_CONTENT_SCHEMA_ROOT": "/untrusted"}), \
                patch.object(ci, "checkout", side_effect=self.synthetic_content_checkout) as checkout, \
                patch.object(ci, "command") as execute, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            def run_command(args, cwd, **kwargs):
                if kwargs.get("expected_tests") == 9:
                    self.assertTrue(Path(kwargs["env"]["ENGLISH_CONTENT_SCHEMA_ROOT"]).is_dir())
                if kwargs.get("test_counts") is not None:
                    kwargs["test_counts"].append({
                        "tests": 9 if kwargs.get("expected_tests") == 9 else 7,
                        "skipped": 0, "failures": 0, "errors": 0,
                    })
                return True
            execute.side_effect = run_command
            self.assertEqual(ci.verify("english-content", "a" * 40,
                                       {"pin": "b" * 40}, "content-quality", "secret"), "PASS")
            self.assertEqual(checkout.call_args_list[1].args[:2],
                             ("english-action", "b" * 40))
            self.assertEqual(execute.call_count, 6)
            regression_calls = [
                call for call in execute.call_args_list
                if "test_source_bindings.py" in call.args[0]
            ]
            self.assertEqual(len(regression_calls), 1)
            regression = regression_calls[0]
            self.assertEqual(regression.args[0][1:4], ["-m", "unittest", "discover"])
            self.assertEqual(regression.args[0][6:8],
                             ["-p", "test_source_bindings.py"])
            self.assertEqual(Path(regression.args[0][5]),
                             checkout.call_args_list[1].args[2] / "tests" /
                             "english-content")
            self.assertEqual(regression.kwargs["env"]["ENGLISH_CONTENT_SCHEMA_ROOT"],
                             str(regression.args[1] / "schemas"))
            self.assertEqual(regression.kwargs["expected_tests"], 9)
            for call in execute.call_args_list[2:]:
                self.assertNotIn("CENTRAL_CI_TOKEN", call.kwargs["env"])
                if call != regression:
                    self.assertNotIn("ENGLISH_CONTENT_SCHEMA_ROOT", call.kwargs["env"])
                    self.assertIsNone(call.kwargs["expected_tests"])
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["check_outcomes"], ["PASS"] * 4)
        self.assertEqual([count["tests"] for count in evidence["test_counts"]],
                         [7, 9, 7])

    def test_e02_exact_product_checkouts_are_scoped_to_private_tests(self):
        revisions = ["d" * 40, "e" * 40]
        def checkout(repo, sha, path, token=None):
            if repo == "english":
                path.mkdir()
            else:
                self.synthetic_content_checkout(repo, sha, path, token)
                if repo == "english-content":
                    regression = path / "tests" / "integration" / "test_foundation_recipe_authority.py"
                    regression.parent.mkdir(parents=True)
                    regression.touch()
                    (regression.parent / "foundation_authority.py").touch()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                        "CENTRAL_CI_TOKEN": "never-pass",
                                        "ENGLISH_PRODUCT_AUTHORITY_ROOTS": "untrusted"}), \
                patch.object(ci, "checkout", side_effect=checkout) as checked, \
                patch.object(ci, "command", return_value=True) as execute:
            self.assertEqual(ci.verify("english-content", "a" * 40,
                {"pin": "b" * 40, "e02_active": True, "e02_product_revisions": revisions},
                "content-quality", "secret"), "PASS")
            product_checkouts = [call for call in checked.call_args_list
                                 if call.args[0] == "english"]
            self.assertEqual([call.args[1] for call in product_checkouts], revisions)
            self.assertTrue(all(call.args[3] == "secret" for call in product_checkouts))
            roots = {call.args[1]: str(call.args[2]) for call in product_checkouts}
            for call in execute.call_args_list[2:]:
                env = call.kwargs["env"]
                self.assertNotIn("CENTRAL_CI_TOKEN", env)
                if "tests/integration" in call.args[0]:
                    self.assertEqual(json.loads(env["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                else:
                    self.assertNotIn("ENGLISH_PRODUCT_AUTHORITY_ROOTS", env)

    def test_mandatory_count_cannot_bypass_summary_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ci.Blocked):
                ci.command([sys.executable, "-c", "pass"], Path(tmp), expected_tests=8)

    def test_e02_e03_mandatory_regressions_execute_with_exact_counts(self):
        real_command = ci.command
        revisions = ["d" * 40, "e" * 40]
        for stage, filename, count in (
                ("e02", "test_foundation_recipe_authority.py", 8),
                ("e03", "test_exam_composition.py", 21),
                ("contract_gap", "test_foundation_recipe_authority.py", 11)):
            for mode in ("pass", "missing", "symlink", "parent-symlink",
                         "tests-symlink", "zero", "few", "many", "skip",
                         "failure", "error", "missing-summary", "incomplete-summary",
                         "inactive"):
                with self.subTest(stage=stage, mode=mode), tempfile.TemporaryDirectory() as tmp, \
                        patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                                "CENTRAL_CI_TOKEN": "never-pass",
                                                "ENGLISH_PRODUCT_AUTHORITY_ROOTS": "untrusted"}):
                    target = {"pin": "b" * 40, "e02_active": stage == "e03" or mode != "inactive",
                              "e03_active": stage == "e03" and mode != "inactive",
                              "contract_gap_active": stage == "contract_gap",
                              "e02_product_revisions": revisions}
                    roots = {}
                    def checkout(repo, sha, path, token=None):
                        if repo == "english":
                            path.mkdir()
                            roots[sha] = str(path)
                            return
                        self.synthetic_content_checkout(repo, sha, path, token)
                        if repo != "english-content":
                            return
                        integration = path / "tests" / "integration"
                        if mode == "tests-symlink":
                            alternate = path / "alternate-tests"
                            alternate.mkdir()
                            integration.parent.symlink_to(alternate, target_is_directory=True)
                        elif mode == "parent-symlink":
                            alternate = path / "alternate-integration"
                            alternate.mkdir()
                            integration.parent.mkdir()
                            integration.symlink_to(alternate, target_is_directory=True)
                        integration.mkdir(parents=True, exist_ok=True)
                        for name in ("foundation_authority.py", "exam_authority.py"):
                            (integration / name).touch()
                        for name, expected in (("test_foundation_recipe_authority.py", 11 if stage == "contract_gap" else 8),
                                               ("test_exam_composition.py", 21)):
                            selected = name == filename
                            test_file = integration / name
                            if selected and mode in ("missing", "inactive"):
                                continue
                            if selected and mode == "symlink":
                                test_file.symlink_to(integration / "foundation_authority.py")
                                continue
                            total = ({"zero": 0, "few": expected - 1, "many": expected + 1}
                                     .get(mode, expected) if selected else expected)
                            source = "import unittest\nclass Cases(unittest.TestCase):\n"
                            if not total:
                                source += "    pass\n"
                            for n in range(total):
                                body = ({"skip": "self.skipTest('private')",
                                         "failure": "self.fail('private')",
                                         "error": "raise RuntimeError('private')"}
                                        .get(mode, "pass") if selected and n == 0 else "pass")
                                source += f"    def test_{n:02d}(self): {body}\n"
                            test_file.write_text(source)
                    observed = []
                    def execute(args, cwd, **kwargs):
                        if filename not in args:
                            return True
                        observed.append(kwargs["expected_tests"])
                        self.assertEqual(json.loads(kwargs["env"]["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                        self.assertNotIn("CENTRAL_CI_TOKEN", kwargs["env"])
                        if mode == "missing-summary":
                            args = [sys.executable, "-c", "pass"]
                        elif mode == "incomplete-summary":
                            args = [sys.executable, "-c",
                                    f"import sys; print('Ran {count} tests in 0.01s', file=sys.stderr)"]
                        else:
                            args = [sys.executable, *args[1:]]
                        return real_command(args, cwd, **kwargs)
                    with patch.object(ci, "checkout", side_effect=checkout) as checked, \
                            patch.object(ci, "command", side_effect=execute), \
                            contextlib.redirect_stdout(io.StringIO()) as output:
                        if mode in ("missing", "symlink", "parent-symlink", "tests-symlink",
                                    "zero", "few", "many", "missing-summary", "incomplete-summary"):
                            with self.assertRaises(ci.Blocked):
                                ci.verify("english-content", "a" * 40, target, "content-quality", "secret")
                        else:
                            outcome = ci.verify("english-content", "a" * 40, target, "content-quality", "secret")
                            self.assertEqual(outcome, "FAIL" if mode in ("skip", "failure", "error") else "PASS")
                    if mode in ("missing", "symlink", "parent-symlink", "tests-symlink", "inactive"):
                        self.assertEqual(observed, [])
                    else:
                        self.assertEqual(observed, [count])
                    self.assertNotIn("private", output.getvalue())
                    self.assertIn(("english-action", target["pin"]),
                                  [call.args[:2] for call in checked.call_args_list])

    def test_eligibility_adoption_requires_private_adapter_and_exact_regression(self):
        target = {"pin": "b" * 40, "e02_active": True, "contract_gap_active": True,
                  "eligibility_active": True, "e02_product_revisions": ["d" * 40]}
        for mode in ("pass", "missing-adapter", "missing-public-test", "missing-private-test", "denied"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                roots = {}
                def checkout(repo, sha, path, token=None, *, history=False):
                    self.assertEqual(history, repo == "english-content")
                    if repo == "english":
                        path.mkdir()
                        roots[sha] = str(path)
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-action":
                        if mode != "missing-public-test":
                            (path / "tests/test_factory_n2_eligibility.py").touch()
                    else:
                        integration = path / "tests/integration"
                        integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py"):
                            (integration / name).touch()
                        if mode != "missing-private-test":
                            (integration / "test_factory_n2_eligibility.py").touch()
                        if mode != "missing-adapter":
                            (path / "tools").mkdir()
                            (path / "tools/factory_n2_eligibility.py").touch()
                calls = []
                def execute(args, cwd, **kw):
                    if "test_factory_n2_eligibility.py" in args:
                        calls.append(kw["expected_tests"])
                        self.assertEqual(json.loads(kw["env"]["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                        self.assertNotIn("CENTRAL_CI_TOKEN", kw["env"])
                        return mode != "denied"
                    return True
                with patch.object(ci, "checkout", side_effect=checkout), \
                        patch.object(ci, "command", side_effect=execute), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if mode.startswith("missing"):
                        with self.assertRaises(ci.Blocked):
                            ci.verify("english-content", "a" * 40, target, "content-quality", "secret")
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(ci.verify("english-content", "a" * 40, target, "content-quality", "secret"),
                                         "FAIL" if mode == "denied" else "PASS")
                        self.assertEqual(calls, [6])

    def test_e04_explicit_actual_schema_regression_is_required_and_isolated(self):
        target = {"pin": "8" * 40, "e02_active": True, "e03_active": True,
                  "e04_active": True, "e02_product_revisions": ["d" * 40]}
        for mode in ("pass", "fail", "missing", "symlink", "inactive"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                def checkout(repo, sha, path, token=None):
                    if repo == "english":
                        path.mkdir()
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-content":
                        integration = path / "tests" / "integration"
                        integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py",
                                     "exam_authority.py", "test_exam_composition.py"):
                            (integration / name).touch()
                        e04 = integration / "test_audio_alignment.py"
                        if mode == "symlink":
                            e04.symlink_to(integration / "test_exam_composition.py")
                        elif mode not in ("missing", "inactive"):
                            e04.touch()
                def execute(args, *unused, **kwargs):
                    return not (mode == "fail" and "test_audio_alignment.py" in args)
                with patch.object(ci, "checkout", side_effect=checkout) as checked, \
                        patch.object(ci, "command", side_effect=execute) as command:
                    selected = {**target, "e04_active": mode != "inactive"}
                    if mode in ("missing", "symlink"):
                        with self.assertRaises(ci.Blocked):
                            ci.verify("english-content", "a" * 40, selected,
                                      "content-quality", "secret")
                        command.assert_not_called()
                        continue
                    self.assertEqual(ci.verify("english-content", "a" * 40, selected,
                                              "content-quality", "secret"),
                                     "FAIL" if mode == "fail" else "PASS")
                    self.assertIn(("english-action", "8" * 40),
                                  [call.args[:2] for call in checked.call_args_list])
                    calls = [call for call in command.call_args_list
                             if "test_audio_alignment.py" in call.args[0]]
                    if mode == "inactive":
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].kwargs["expected_tests"], 21)
                        self.assertNotIn("CENTRAL_CI_TOKEN", calls[0].kwargs["env"])
                    self.assertTrue(any("tests/integration" in call.args[0]
                                        and "test_*.py" in call.args[0]
                                        for call in command.call_args_list))

    def test_e05_explicit_actual_schema_regression_is_required_and_isolated(self):
        target = {"pin": "7" * 40, "e02_active": True, "e03_active": True,
                  "e04_active": True, "e05_active": True, "e02_product_revisions": ["d" * 40]}
        for mode in ("pass", "fail", "missing", "symlink", "inactive"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                def checkout(repo, sha, path, token=None):
                    if repo == "english":
                        path.mkdir()
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-content":
                        integration = path / "tests" / "integration"
                        integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py",
                                     "exam_authority.py", "test_exam_composition.py",
                                     "test_audio_alignment.py"):
                            (integration / name).touch()
                        e05 = integration / "test_structured_facts.py"
                        if mode == "symlink":
                            e05.symlink_to(integration / "test_exam_composition.py")
                        elif mode not in ("missing", "inactive"):
                            e05.touch()
                def execute(args, *unused, **kwargs):
                    return not (mode == "fail" and "test_structured_facts.py" in args)
                with patch.object(ci, "checkout", side_effect=checkout) as checked, \
                        patch.object(ci, "command", side_effect=execute) as command:
                    selected = {**target, "e05_active": mode != "inactive"}
                    if mode in ("missing", "symlink"):
                        with self.assertRaises(ci.Blocked):
                            ci.verify("english-content", "a" * 40, selected,
                                      "content-quality", "secret")
                        command.assert_not_called()
                        continue
                    self.assertEqual(ci.verify("english-content", "a" * 40, selected,
                                              "content-quality", "secret"),
                                     "FAIL" if mode == "fail" else "PASS")
                    self.assertIn(("english-action", "7" * 40),
                                  [call.args[:2] for call in checked.call_args_list])
                    calls = [call for call in command.call_args_list
                             if "test_structured_facts.py" in call.args[0]]
                    if mode == "inactive":
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].kwargs["expected_tests"], 23)
                        self.assertNotIn("CENTRAL_CI_TOKEN", calls[0].kwargs["env"])
                        roots = {call.args[1]: str(call.args[2]) for call in checked.call_args_list
                                 if call.args[0] == "english"}
                        self.assertEqual(json.loads(calls[0].kwargs["env"]["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                        self.assertTrue(any("test_audio_alignment.py" in call.args[0]
                                            for call in command.call_args_list))
                    self.assertTrue(any("tests/integration" in call.args[0]
                                        and "test_*.py" in call.args[0]
                                        for call in command.call_args_list))

    def test_int02_explicit_actual_schema_regression_is_required_and_isolated(self):
        target = {"pin": "5" * 40, "e02_active": True, "e03_active": True,
                  "e04_active": True, "e05_active": True, "int02_active": True,
                  "e02_product_revisions": ["d" * 40]}
        for mode in ("pass", "fail", "missing", "symlink", "inactive"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                def checkout(repo, sha, path, token=None):
                    if repo == "english":
                        path.mkdir()
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-content":
                        integration = path / "tests" / "integration"
                        integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py",
                                     "exam_authority.py", "test_exam_composition.py",
                                     "test_audio_alignment.py", "test_structured_facts.py"):
                            (integration / name).touch()
                        int02 = integration / "test_diagnostic_limits.py"
                        if mode == "symlink":
                            int02.symlink_to(integration / "test_structured_facts.py")
                        elif mode not in ("missing", "inactive"):
                            int02.touch()
                def execute(args, *unused, **kwargs):
                    return not (mode == "fail" and "test_diagnostic_limits.py" in args)
                with patch.object(ci, "checkout", side_effect=checkout) as checked, \
                        patch.object(ci, "command", side_effect=execute) as command:
                    selected = {**target, "int02_active": mode != "inactive"}
                    if mode in ("missing", "symlink"):
                        with self.assertRaises(ci.Blocked):
                            ci.verify("english-content", "a" * 40, selected,
                                      "content-quality", "secret")
                        command.assert_not_called()
                        continue
                    self.assertEqual(ci.verify("english-content", "a" * 40, selected,
                                              "content-quality", "secret"),
                                     "FAIL" if mode == "fail" else "PASS")
                    self.assertIn(("english-action", "5" * 40),
                                  [call.args[:2] for call in checked.call_args_list])
                    calls = [call for call in command.call_args_list
                             if "test_diagnostic_limits.py" in call.args[0]]
                    if mode == "inactive":
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].kwargs["expected_tests"], 6)
                        self.assertNotIn("CENTRAL_CI_TOKEN", calls[0].kwargs["env"])
                        roots = {call.args[1]: str(call.args[2]) for call in checked.call_args_list
                                 if call.args[0] == "english"}
                        self.assertEqual(json.loads(calls[0].kwargs["env"]["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                    self.assertTrue(any("test_structured_facts.py" in call.args[0]
                                        for call in command.call_args_list))
                    self.assertTrue(any("tests/integration" in call.args[0]
                                        and "test_*.py" in call.args[0]
                                        for call in command.call_args_list))

    def test_int02_discovery_and_skips_cannot_manufacture_success(self):
        for total in (0, 5, 7):
            script = ("import sys; print('private output'); "
                      f"print('Ran {total} tests in 0.01s', file=sys.stderr); "
                      "print('OK', file=sys.stderr)")
            counts = []
            with self.subTest(total=total), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(ci.Blocked, "Unexpected unittest discovery count"):
                    ci.command([sys.executable, "-c", script], Path(tmp),
                               test_counts=counts, expected_tests=6)
            self.assertEqual(counts, [])
            self.assertEqual(output.getvalue(), "")
        for summary, key in (("OK (skipped=1)", "skipped"),
                             ("FAILED (failures=1)", "failures"),
                             ("FAILED (errors=1)", "errors")):
            script = ("import sys; print('private output'); "
                      "print('Ran 6 tests in 0.01s', file=sys.stderr); "
                      f"print({summary!r}, file=sys.stderr)")
            counts = []
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                            test_counts=counts, expected_tests=6))
            self.assertEqual(counts[0]["tests"], 6)
            self.assertEqual(counts[0][key], 1)
            self.assertEqual(output.getvalue(), "")

    def test_int01_explicit_actual_schema_regression_is_required_and_isolated(self):
        target = {"pin": "1" * 40, "e02_active": True, "e03_active": True,
                  "e04_active": True, "e05_active": True, "int02_active": True,
                  "int01_active": True,
                  "e02_product_revisions": ["d" * 40]}
        for mode in ("pass", "fail", "missing", "symlink", "wrong-name", "parent-symlink", "inactive"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                def checkout(repo, sha, path, token=None):
                    if repo == "english":
                        path.mkdir()
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-content":
                        integration = path / "tests" / "integration"
                        if mode == "parent-symlink":
                            integration.parent.mkdir()
                            alternate = path / "alternate-integration"
                            alternate.mkdir()
                            integration.symlink_to(alternate, target_is_directory=True)
                        else:
                            integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py",
                                     "exam_authority.py", "test_exam_composition.py",
                                     "test_audio_alignment.py", "test_structured_facts.py",
                                     "test_diagnostic_limits.py"):
                            (integration / name).touch()
                        int01 = integration / "test_answer_ownership.py"
                        if mode == "symlink":
                            int01.symlink_to(integration / "test_structured_facts.py")
                        elif mode == "wrong-name":
                            (integration / "test_answer_owner.py").touch()
                        elif mode not in ("missing", "inactive"):
                            int01.touch()
                def execute(args, *unused, **kwargs):
                    return not (mode == "fail" and "test_answer_ownership.py" in args)
                with patch.object(ci, "checkout", side_effect=checkout) as checked, \
                        patch.object(ci, "command", side_effect=execute) as command:
                    selected = {**target, "int01_active": mode != "inactive",
                                "pin": "5" * 40 if mode == "inactive" else "1" * 40}
                    if mode in ("missing", "symlink", "wrong-name", "parent-symlink"):
                        with self.assertRaises(ci.Blocked):
                            ci.verify("english-content", "a" * 40, selected,
                                      "content-quality", "secret")
                        command.assert_not_called()
                        continue
                    self.assertEqual(ci.verify("english-content", "a" * 40, selected,
                                              "content-quality", "secret"),
                                     "FAIL" if mode == "fail" else "PASS")
                    self.assertIn(("english-action", selected["pin"]),
                                  [call.args[:2] for call in checked.call_args_list])
                    calls = [call for call in command.call_args_list
                             if "test_answer_ownership.py" in call.args[0]]
                    if mode == "inactive":
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].kwargs["expected_tests"], 12)
                        self.assertEqual(calls[0].args[0][1:],
                                         ["-m", "unittest", "discover", "-s", "tests/integration",
                                          "-p", "test_answer_ownership.py", "-v"])
                        self.assertNotIn("CENTRAL_CI_TOKEN", calls[0].kwargs["env"])
                        roots = {call.args[1]: str(call.args[2]) for call in checked.call_args_list
                                 if call.args[0] == "english"}
                        self.assertEqual(json.loads(calls[0].kwargs["env"]["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                    self.assertTrue(any("test_structured_facts.py" in call.args[0]
                                        for call in command.call_args_list))
                    previous = [call for call in command.call_args_list
                                if "test_diagnostic_limits.py" in call.args[0]]
                    self.assertEqual(len(previous), 1)
                    self.assertEqual(previous[0].kwargs["expected_tests"], 6)
                    self.assertTrue(any("tests/integration" in call.args[0]
                                        and "test_*.py" in call.args[0]
                                        for call in command.call_args_list))

    def test_int01_discovery_and_skips_cannot_manufacture_success(self):
        for total in (0, 11, 13):
            script = ("import sys; print('private output'); "
                      f"print('Ran {total} tests in 0.01s', file=sys.stderr); "
                      "print('OK', file=sys.stderr)")
            counts = []
            with self.subTest(total=total), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(ci.Blocked, "Unexpected unittest discovery count"):
                    ci.command([sys.executable, "-c", script], Path(tmp),
                               test_counts=counts, expected_tests=12)
            self.assertEqual(counts, [])
            self.assertEqual(output.getvalue(), "")
        for summary, key in (("OK (skipped=1)", "skipped"),
                             ("FAILED (failures=1)", "failures"),
                             ("FAILED (errors=1)", "errors")):
            script = ("import sys; print('private output'); "
                      "print('Ran 12 tests in 0.01s', file=sys.stderr); "
                      f"print({summary!r}, file=sys.stderr)")
            counts = []
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                            test_counts=counts, expected_tests=12))
            self.assertEqual(counts[0]["tests"], 12)
            self.assertEqual(counts[0][key], 1)
            self.assertEqual(output.getvalue(), "")

    def test_int03_explicit_actual_schema_regression_is_required_and_isolated(self):
        target = {"pin": "0" * 40, "e02_active": True, "e03_active": True,
                  "e04_active": True, "e05_active": True, "int02_active": True,
                  "int01_active": True, "int03_active": True,
                  "e02_product_revisions": ["d" * 40]}
        for mode in ("pass", "fail", "missing", "symlink", "wrong-name", "parent-symlink", "inactive"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp, "GITHUB_SHA": "c" * 40,
                                            "CENTRAL_CI_TOKEN": "never-pass"}):
                def checkout(repo, sha, path, token=None):
                    if repo == "english":
                        path.mkdir()
                        return
                    self.synthetic_content_checkout(repo, sha, path, token)
                    if repo == "english-content":
                        integration = path / "tests" / "integration"
                        if mode == "parent-symlink":
                            integration.parent.mkdir()
                            alternate = path / "alternate-integration"
                            alternate.mkdir()
                            integration.symlink_to(alternate, target_is_directory=True)
                        else:
                            integration.mkdir(parents=True)
                        for name in ("foundation_authority.py", "test_foundation_recipe_authority.py",
                                     "exam_authority.py", "test_exam_composition.py",
                                     "test_audio_alignment.py", "test_structured_facts.py",
                                     "test_diagnostic_limits.py", "test_answer_ownership.py"):
                            (integration / name).touch()
                        int03 = integration / "test_canonical_answer_compatibility.py"
                        if mode == "symlink":
                            int03.symlink_to(integration / "test_structured_facts.py")
                        elif mode == "wrong-name":
                            (integration / "test_canonical_answer_compat.py").touch()
                        elif mode not in ("missing", "inactive"):
                            int03.touch()
                def execute(args, *unused, **kwargs):
                    return not (mode == "fail" and "test_canonical_answer_compatibility.py" in args)
                with patch.object(ci, "checkout", side_effect=checkout) as checked, \
                        patch.object(ci, "command", side_effect=execute) as command:
                    selected = {**target, "int03_active": mode != "inactive",
                                "pin": "1" * 40 if mode == "inactive" else "0" * 40}
                    if mode in ("missing", "symlink", "wrong-name", "parent-symlink"):
                        with self.assertRaises(ci.Blocked):
                            ci.verify("english-content", "a" * 40, selected,
                                      "content-quality", "secret")
                        command.assert_not_called()
                        continue
                    self.assertEqual(ci.verify("english-content", "a" * 40, selected,
                                              "content-quality", "secret"),
                                     "FAIL" if mode == "fail" else "PASS")
                    self.assertIn(("english-action", selected["pin"]),
                                  [call.args[:2] for call in checked.call_args_list])
                    calls = [call for call in command.call_args_list
                             if "test_canonical_answer_compatibility.py" in call.args[0]]
                    if mode == "inactive":
                        self.assertEqual(calls, [])
                    else:
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].kwargs["expected_tests"], 18)
                        self.assertEqual(calls[0].args[0][1:],
                                         ["-m", "unittest", "discover", "-s", "tests/integration",
                                          "-p", "test_canonical_answer_compatibility.py", "-v"])
                        self.assertNotIn("CENTRAL_CI_TOKEN", calls[0].kwargs["env"])
                        roots = {call.args[1]: str(call.args[2]) for call in checked.call_args_list
                                 if call.args[0] == "english"}
                        self.assertEqual(json.loads(calls[0].kwargs["env"]["ENGLISH_PRODUCT_AUTHORITY_ROOTS"]), roots)
                    self.assertIn(("english-content", "a" * 40),
                                  [call.args[:2] for call in checked.call_args_list])
                    self.assertEqual([call.kwargs["expected_tests"] for call in command.call_args_list
                                      if call.kwargs.get("expected_tests") is not None],
                                     [9, 8, 21, 21, 23, 6, 12] + ([] if mode == "inactive" else [18]))
                    self.assertTrue(any("test_structured_facts.py" in call.args[0]
                                        for call in command.call_args_list))
                    previous = [call for call in command.call_args_list
                                if "test_diagnostic_limits.py" in call.args[0]]
                    self.assertEqual(len(previous), 1)
                    self.assertEqual(previous[0].kwargs["expected_tests"], 6)
                    self.assertTrue(any("tests/integration" in call.args[0]
                                        and "test_*.py" in call.args[0]
                                        for call in command.call_args_list))

    def test_int03_discovery_and_skips_cannot_manufacture_success(self):
        for total in (0, 17, 19):
            script = ("import sys; print('private output'); "
                      f"print('Ran {total} tests in 0.01s', file=sys.stderr); "
                      "print('OK', file=sys.stderr)")
            counts = []
            with self.subTest(total=total), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(ci.Blocked, "Unexpected unittest discovery count"):
                    ci.command([sys.executable, "-c", script], Path(tmp),
                               test_counts=counts, expected_tests=18)
            self.assertEqual(counts, [])
            self.assertEqual(output.getvalue(), "")
        for summary, key in (("OK (skipped=1)", "skipped"),
                             ("FAILED (failures=1)", "failures"),
                             ("FAILED (errors=1)", "errors")):
            script = ("import sys; print('private output'); "
                      "print('Ran 18 tests in 0.01s', file=sys.stderr); "
                      f"print({summary!r}, file=sys.stderr)")
            counts = []
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                            test_counts=counts, expected_tests=18))
            self.assertEqual(counts[0]["tests"], 18)
            self.assertEqual(counts[0][key], 1)
            self.assertEqual(output.getvalue(), "")

    def test_int03_requires_a_complete_terminal_summary_and_success_exit(self):
        for summary in ("Ran 18 tests in 0.01s",
                        "Ran 18 tests in 0.01s\nOK\ntrailing output",
                        "Ran 18 tests in 0.01s\nRan 18 tests in 0.01s\nOK",
                        "Ran 18 tests in 0.01s\nOK (invalid=0)"):
            counts = []
            script = f"import sys; print({summary!r}, file=sys.stderr)"
            with self.subTest(summary=summary), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ci.Blocked):
                    ci.command([sys.executable, "-c", script], Path(tmp),
                               test_counts=counts, expected_tests=18)
            self.assertEqual(counts, [])
        for rc in (0, 1):
            counts = []
            script = ("import sys; print('Ran 18 tests in 0.01s', file=sys.stderr); "
                      f"print('OK', file=sys.stderr); sys.exit({rc})")
            with self.subTest(rc=rc), tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(ci.command([sys.executable, "-c", script], Path(tmp),
                                            test_counts=counts, expected_tests=18), rc == 0)
            self.assertEqual(counts, [{"tests": 18, "skipped": 0, "failures": 0, "errors": 0}])

    def test_missing_invalid_or_symlinked_consumer_schema_root_blocks(self):
        for kind in ("missing", "file", "symlink"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                def checkout(repo, sha, path, token=None):
                    if repo == "english-action":
                        self.synthetic_content_checkout(repo, sha, path, token)
                    else:
                        path.mkdir()
                        if kind == "file":
                            (path / "schemas").write_text("not a directory")
                        elif kind == "symlink":
                            (path / "schemas").symlink_to(tmp, target_is_directory=True)
                with patch.object(ci, "checkout", side_effect=checkout), \
                        patch.object(ci, "command") as command:
                    with self.assertRaisesRegex(ci.Blocked, "consumer schemas unavailable"):
                        ci.verify("english-content", "a" * 40, {"pin": "b" * 40},
                                  "content-quality", "secret")
                    command.assert_not_called()

    def test_missing_pinned_f01_regression_blocks_before_test_execution(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            def checkout(repo, sha, path, token=None):
                if repo == "english-content":
                    (path / "schemas").mkdir(parents=True)
                else:
                    path.mkdir()
            with patch.object(ci, "checkout", side_effect=checkout), \
                    patch.object(ci, "command") as command:
                with self.assertRaisesRegex(ci.Blocked, "Pinned Engine F01 regression unavailable"):
                    ci.verify("english-content", "a" * 40,
                              {"pin": "b" * 40}, "content-quality", "secret")
                command.assert_not_called()

    def test_zero_or_unexpected_f01_discovery_is_blocked(self):
        for total in (0, 8, 10):
            script = ("import sys; print('private output'); "
                      f"print('Ran {total} tests in 0.01s', file=sys.stderr); "
                      "print('OK', file=sys.stderr)")
            counts = []
            with self.subTest(total=total), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(ci.Blocked, "Unexpected unittest discovery count"):
                    ci.command([sys.executable, "-c", script], Path(tmp),
                               test_counts=counts, expected_tests=9)
            self.assertEqual(counts, [])
            self.assertEqual(output.getvalue(), "")

    def test_f01_assertion_failure_preserves_numeric_counts_without_private_output(self):
        script = ("import sys; print('private stdout'); "
                  "print('private stderr', file=sys.stderr); "
                  "print('Ran 9 tests in 0.01s', file=sys.stderr); "
                  "print('FAILED (failures=1)', file=sys.stderr); sys.exit(1)")
        counts = []
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                        test_counts=counts, expected_tests=9))
        self.assertEqual(counts, [{"tests": 9, "skipped": 0,
                                   "failures": 1, "errors": 0}])
        self.assertEqual(output.getvalue(), "")

    def test_f01_skips_and_reported_failures_block_success(self):
        for summary, key in (("OK (skipped=1)", "skipped"),
                             ("FAILED (failures=1)", "failures"),
                             ("FAILED (errors=1)", "errors")):
            script = ("import sys; print('private output'); "
                      "print('Ran 9 tests in 0.01s', file=sys.stderr); "
                      f"print({summary!r}, file=sys.stderr)")
            counts = []
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                            test_counts=counts, expected_tests=9))
            self.assertEqual(counts[0]["tests"], 9)
            self.assertEqual(counts[0][key], 1)
            self.assertEqual(output.getvalue(), "")

    def test_zero_or_unexpected_e05_discovery_is_blocked(self):
        for total in (0, 22, 24):
            script = ("import sys; print('private output'); "
                      f"print('Ran {total} tests in 0.01s', file=sys.stderr); "
                      "print('OK', file=sys.stderr)")
            counts = []
            with self.subTest(total=total), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(ci.Blocked, "Unexpected unittest discovery count"):
                    ci.command([sys.executable, "-c", script], Path(tmp),
                               test_counts=counts, expected_tests=23)
            self.assertEqual(counts, [])
            self.assertEqual(output.getvalue(), "")

    def test_e05_assertion_failure_preserves_numeric_counts_without_private_output(self):
        script = ("import sys; print('private stdout'); "
                  "print('private stderr', file=sys.stderr); "
                  "print('Ran 23 tests in 0.01s', file=sys.stderr); "
                  "print('FAILED (failures=1)', file=sys.stderr); sys.exit(1)")
        counts = []
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                        test_counts=counts, expected_tests=23))
        self.assertEqual(counts, [{"tests": 23, "skipped": 0,
                                   "failures": 1, "errors": 0}])
        self.assertEqual(output.getvalue(), "")

    def test_e05_skips_and_reported_failures_block_success(self):
        for summary, key in (("OK (skipped=1)", "skipped"),
                             ("FAILED (failures=1)", "failures"),
                             ("FAILED (errors=1)", "errors")):
            script = ("import sys; print('private output'); "
                      "print('Ran 23 tests in 0.01s', file=sys.stderr); "
                      f"print({summary!r}, file=sys.stderr)")
            counts = []
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertFalse(ci.command([sys.executable, "-c", script], Path(tmp),
                                            test_counts=counts, expected_tests=23))
            self.assertEqual(counts[0]["tests"], 23)
            self.assertEqual(counts[0][key], 1)
            self.assertEqual(output.getvalue(), "")

    def test_checkout_checks_exact_sha_and_never_persists_credentials(self):
        for history in (False, True):
            with self.subTest(history=history), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(ci, "command", return_value=True) as command, \
                    patch.object(ci.subprocess, "check_output", return_value="b" * 40 + "\n"):
                with self.assertRaises(ci.Blocked):
                    ci.checkout("english", "a" * 40, Path(tmp) / "source", "credential", history=history)
                fetch = command.call_args_list[2]
                self.assertIn("a" * 40, fetch.args[0])
                self.assertEqual("--depth=1" in fetch.args[0], not history)
                self.assertNotIn("credential", " ".join(fetch.args[0]))
                self.assertEqual(fetch.kwargs["env"]["GIT_CONFIG_COUNT"], "1")



class WorkflowBoundaryTests(unittest.TestCase):
    def test_central_runner_has_readonly_local_permissions_and_explicit_secret(self):
        workflow = (ci.ROOT.parent / "workflows/central-private-ci.yml").read_text()
        self.assertRegex(workflow, r"permissions:\s*\n\s*contents: read")
        self.assertIn("CENTRAL_CI_TOKEN: " + "$" + "{{ secrets.english }}", workflow)
        self.assertNotRegex(workflow, r"contents:\s*write|secrets:\s*inherit|(?i:mongodb(?:\+srv)?:|git push|git commit|npm publish)")

    def test_current_default_and_explicit_historical_dispatch(self):
        workflow = (ci.ROOT.parent / "workflows/central-private-ci.yml").read_text()
        caller = (ci.ROOT.parent / "workflows/python-quality.yml").read_text()
        self.assertIn("cron: '17 3 * * *'", workflow)
        self.assertEqual(workflow.count("cron:"), 1)
        self.assertIn("options: [current, full, historical]", workflow)
        self.assertIn("default: current", workflow)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.mode || 'current'", workflow)
        self.assertIn("workflow_call:", workflow)
        self.assertIn("source_sha:", workflow)
        self.assertNotIn("uses: ./.github/workflows/central-private-ci.yml", caller)
        self.assertNotIn("secrets.english", caller)

    def test_central_concurrency_serializes_only_the_shared_job_without_replacement(self):
        workflows = ci.ROOT.parent / "workflows"
        central = (workflows / "central-private-ci.yml").read_text()
        self.assertIn(
            "  verify-private-revisions:\n"
            "    if: github.ref == 'refs/heads/main'\n"
            "    concurrency:\n"
            "      group: central-private-ci-" + "$" + "{{ github.repository }}-" + "$" + "{{ github.ref }}\n"
            "      cancel-in-progress: false\n"
            "      queue: max\n",
            central,
        )
        for path in workflows.glob("*.yml"):
            with self.subTest(workflow=path.name):
                workflow = path.read_text()
                expected = 1 if path.name == "central-private-ci.yml" else 0
                self.assertEqual(len(re.findall(r"(?m)^\s*concurrency:", workflow)), expected)
                self.assertEqual(len(re.findall(r"(?m)^\s*queue:", workflow)), expected)

    def test_central_discovery_only_targets_the_two_authorized_repositories(self):
        self.assertEqual(set(ci.CONFIG["targets"]), {"english", "english-content"})


if __name__ == "__main__":
    unittest.main()
