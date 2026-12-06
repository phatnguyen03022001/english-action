"""Scoped current-head obligations: deterministic inputs and direct hosted origins."""
from copy import deepcopy
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import central_ci as ci
from change_scope import digest
import private_evidence as pe
from test_central_ci import status

A, B, C = "a"*40, "b"*40, "c"*40
D, E = "d"*40, "e"*40
REGULAR = ("100644", "blob", A)


class PrivateEvidenceTests(unittest.TestCase):
    def module(self):
        try:
            import private_evidence
        except ImportError:
            self.fail("Private evidence routing is not implemented")
        return private_evidence

    def test_lexical_addition_and_documentation_keep_independent_regression_inputs(self):
        p = self.module()
        base = {"data/state/candidates-state.json": REGULAR,
                "docs/quality-stress-audit.md": REGULAR,
                "tests/integration/test_example.py": REGULAR,
                "schemas/v2/example.json": REGULAR}
        kwargs = dict(repo="english-content", suite="content-quality", target={"pin": A},
                      implementation="1"*64, environment="2"*64,
                      product_authority="3"*64, bootstrap=base, lexical_paths=[])
        initial = p.fingerprints(tree=base, **kwargs)
        added = {**base, "data/candidates/test-only.json": REGULAR}
        scoped = p.fingerprints(tree=added, **(kwargs | {"lexical_paths": ["data/candidates/test-only.json"]}))
        self.assertEqual(initial["engine"], scoped["engine"])
        self.assertEqual(initial["integration"], scoped["integration"])
        self.assertNotEqual(initial["content"], scoped["content"])
        docs = {**base, "docs/quality-stress-audit.md": ("100644","blob",B)}
        scoped = p.fingerprints(tree=docs, **kwargs)
        self.assertEqual(initial["integration"], scoped["integration"])
        self.assertEqual(initial["content"], scoped["content"])
        self.assertNotEqual(initial["documents"], scoped["documents"])

    def test_published_readme_revision_preserves_only_lexical_fast_path(self):
        # Synthetic reproduction of the bootstrap/published documentation
        # mismatch. The actual immutable trees are verified separately.
        base = {"README.md": REGULAR, "docs/foundation-text-catalog.md": REGULAR,
                pe.LEDGER: REGULAR, "schemas/example.json": REGULAR,
                "tools/example.py": REGULAR, "tests/integration/test_example.py": REGULAR}
        modified = ("100644", "blob", B)
        published = {**base, "README.md": modified,
                     "docs/foundation-text-catalog.md": modified}
        paths = ["data/candidates/test-only-a.json", "data/candidates/test-only-b.json"]
        def fps(tree, additions=(), suite="content-quality"):
            return pe.fingerprints(repo="english-content", suite=suite, target={"pin": A},
                tree=tree, implementation="1"*64, environment="2"*64,
                product_authority="3"*64, bootstrap=base, lexical_paths=additions)
        initial = fps(published)
        for additions in (paths[:1], paths):
            with self.subTest(additions=len(additions)):
                added = published | dict.fromkeys(additions, REGULAR)
                self.assertTrue(pe.bounded_delta("english-content", published, added, additions))
                self.assertEqual({g for g, v in fps(added, additions).items() if v != initial[g]},
                                 {"content", "documents"})
                self.assertEqual(fps(published, suite="spawn-draft"),
                                 fps(added, additions, suite="spawn-draft"))
        # README remains a real dependency, including its adopted pin.
        pin_change = published | {"README.md": ("100644", "blob", C)}
        self.assertFalse(pe.bounded_delta("english-content", published, pin_change, []))
        self.assertEqual({g for g, v in fps(pin_change).items() if v != initial[g]},
                         {"engine", "integration", "content", "documents"})
        self.assertNotEqual(fps(published, suite="spawn-draft"), fps(pin_change, suite="spawn-draft"))
        # Non-regular substitution or deletion must not qualify for the
        # equivalence exception or for a bounded mixed delta.
        variants = [{p: v for p, v in published.items() if p != "README.md"}]
        variants.extend(published | {"README.md": entry} for entry in (
            ("120000", "blob", B), ("100755", "blob", B), ("160000", "commit", B)))
        for tree in variants:
            with self.subTest(readme=tree.get("README.md")):
                added = tree | {paths[0]: REGULAR}
                self.assertFalse(pe.bounded_delta("english-content", published, added, paths[:1]))
                self.assertNotEqual(fps(tree)["integration"], fps(added, paths[:1])["integration"])
                self.assertNotEqual(initial["integration"], fps(tree)["integration"])
        # Executable changes continue to disable the lexical exclusion.
        for path in ("tools/example.py", "tests/integration/test_example.py", "schemas/example.json"):
            with self.subTest(path=path):
                tree = published | {path: modified}
                added = tree | {paths[0]: REGULAR}
                self.assertFalse(pe.bounded_delta("english-content", published, added, paths[:1]))
                self.assertNotEqual(initial["integration"], fps(tree)["integration"])
                self.assertNotEqual(fps(tree)["integration"], fps(added, paths[:1])["integration"])
        normative = published | {"docs/foundation-text-catalog.md": ("100644", "blob", C)}
        self.assertFalse(pe.bounded_delta("english-content", published, normative, []))
        self.assertNotEqual(initial["integration"], fps(normative)["integration"])

    def test_ledger_schema_authority_environment_and_code_mutations_invalidate_obligations(self):
        p = self.module()
        base = {"data/state/candidates-state.json": REGULAR,
                "schemas/v2/example.json": REGULAR, "tests/integration/test_example.py": REGULAR}
        kwargs = dict(repo="english-content", suite="content-quality", target={"pin": A},
                      implementation="1"*64, environment="2"*64,
                      product_authority="3"*64, bootstrap=base, lexical_paths=[])
        original = p.fingerprints(tree=base, **kwargs)
        ledger = p.fingerprints(tree={**base, "data/state/candidates-state.json": ("100644","blob",B)}, **kwargs)
        self.assertEqual(original["engine"], ledger["engine"])
        self.assertNotEqual(original["integration"], ledger["integration"])
        self.assertNotEqual(original["content"], ledger["content"])
        for change in ({"implementation":"4"*64}, {"environment":"5"*64},
                       {"product_authority":"6"*64}, {"target":{"pin": B}}):
            changed = p.fingerprints(tree=base, **(kwargs | change))
            self.assertTrue(all(original[g] != changed[g] for g in original))
        schema = p.fingerprints(tree={**base, "schemas/v2/example.json": ("100644","blob",B)}, **kwargs)
        self.assertNotEqual(original["schema"], schema["schema"])
        self.assertNotEqual(original["source-binding"], schema["source-binding"])

    def test_missing_groups_wrong_fingerprint_and_reuse_only_cannot_claim_full(self):
        p = self.module()
        fps = {"engine": "1"*64, "integration": "2"*64}
        direct = {"source_sha": A, "workflow_sha": B, "run_id":"123", "attempt":1}
        groups = {"engine":{"fingerprint":fps["engine"], "origin":direct},
                  "integration":{"fingerprint":fps["integration"], "origin":None}}
        self.assertEqual(p.disposition(fps, groups), "SCOPED_PASS")
        self.assertEqual(p.disposition(fps, {"engine":groups["engine"]}), "BLOCKED")
        self.assertEqual(p.disposition(fps, groups | {"integration":{"fingerprint":"3"*64,"origin":None}}), "BLOCKED")
        self.assertEqual(p.disposition(fps, {g:{"fingerprint":v,"origin":None} for g,v in fps.items()}), "FULL_PASS")
        self.assertEqual(p.disposition(fps, {g:{"fingerprint":v,"origin":direct} for g,v in fps.items()}), "REUSED_VERIFIED")

    def test_scope_requires_actual_safe_tree_delta(self):
        p = self.module()
        base = {"data/state/candidates-state.json": REGULAR, "schemas/a": REGULAR}
        lexical = {**base, "data/candidates/test-only.json": REGULAR}
        self.assertTrue(p.bounded_delta("english-content", base, lexical, ["data/candidates/test-only.json"]))
        self.assertFalse(p.bounded_delta("english-content", base,
                                         {**lexical, "schemas/a": ("100644","blob",B)},
                                         ["data/candidates/test-only.json"]))
        self.assertFalse(p.bounded_delta("english-content", base,
                                         {**base, "unknown.md": REGULAR}, []))


class HostedEvidenceTests(unittest.TestCase):
    def fixture(self):
        repo, suite = "english", "spec-validation"
        target = {"baseline": A, "verification_baseline": A, "pin": C, "suites": [suite]}
        api = Mock()
        ctx = object.__new__(pe.EvidenceContext)
        ctx.api, ctx.creator, ctx.workflow = api, "ci[bot]", D
        ctx.histories, ctx.public = {repo: [A, B]}, {C, D, E}
        ctx.target_at = lambda *_: target
        ctx.bootstrap = lambda *_: A
        item = status(suite, pin=C, workflow=E, description=f"FULL_PASS wf={E} pin={C}")
        item.update(id=10, url=f"https://api.github.com/repos/{ci.CONFIG['owner']}/{repo}/statuses/{A}",
                    created_at="2026-01-01T00:00:00Z")
        manifest = {"version": 1, "attempt": 1, "product_sha": A, "baseline_sha": A,
                    "groups": {"spec": {"fingerprint": "1"*64, "origin": None, "details": {"checks": 1}}},
                    "seconds": 1.0}
        record = {"repository": f"{ci.CONFIG['owner']}/{repo}", "source_sha": A, "workflow_sha": E,
                  "pin": C, "suite": suite, "outcome": "FULL_PASS", "verification": manifest,
                  "timestamp": item["created_at"], "attempt": 1}
        meta = {"id": 123, "head_sha": E, "head_branch": "main",
                "head_repository": {"full_name": f"{ci.CONFIG['owner']}/english-action"},
                "path": ".github/workflows/central-private-ci.yml", "event": "workflow_dispatch",
                "status": "completed", "conclusion": "success", "run_attempt": 1}
        statuses = {A: [item], B: []}
        api.statuses.side_effect = lambda repo, sha: statuses[sha]
        api.workflow_config.return_value = {"verification_evidence_version": 1, "targets": {repo: target}}
        api.historical_run.return_value = {"meta": meta, "records": [record], "unavailable_attempts": []}
        api.request.return_value = meta
        return ctx, repo, suite, statuses, manifest, record, meta

    def test_direct_hosted_origin_cross_revision_and_changed_workflow(self):
        ctx, repo, suite, *_ = self.fixture()
        prior = ctx.prior(repo, suite)
        self.assertIsNotNone(prior)
        self.assertEqual(ctx.direct_origin(repo, suite, prior, "spec"),
                         {"source_sha": A, "workflow_sha": E, "run_id": "123", "attempt": 1})
        self.assertNotEqual(ctx.workflow, prior["workflow_sha"])

    def test_forged_incomplete_failed_superseded_or_wrong_binding_is_not_reused(self):
        def missing(m, r, meta, st):
            m["groups"].clear()
        def wrong_source(m, r, meta, st):
            r["source_sha"] = B
        def bad_attempt(m, r, meta, st):
            meta["run_attempt"] = 2
        def failed(m, r, meta, st):
            meta["conclusion"] = "failure"
        def forged(m, r, meta, st):
            st[A][0]["creator"]["login"] = "other"
        def wrong_fp(m, r, meta, st):
            m["groups"]["spec"]["fingerprint"] = "untrusted"
        def extra_payload(m, r, meta, st):
            m["groups"]["spec"]["details"]["unexpected"] = "must not be emitted"
        def latest_failure(m, r, meta, st):
            st[B] = [status("spec-validation", state="failure", pin=C, workflow=D)]
        for mutate in (missing, wrong_source, bad_attempt, failed, forged, wrong_fp, extra_payload, latest_failure):
            with self.subTest(mutation=mutate.__name__):
                ctx, repo, suite, statuses, manifest, record, meta = self.fixture()
                mutate(manifest, record, meta, statuses)
                self.assertIsNone(ctx.prior(repo, suite))

    def test_reuse_receipt_does_not_become_direct_execution(self):
        ctx, repo, suite, statuses, manifest, record, meta = self.fixture()
        manifest["groups"]["spec"] = {"fingerprint": "1"*64, "origin":
            {"source_sha": A, "workflow_sha": E, "run_id": "123", "attempt": 1}}
        statuses[A][0]["description"] = f"REUSED_VERIFIED wf={E} pin={C}"
        record["outcome"] = "REUSED_VERIFIED"
        prior = ctx.prior(repo, suite)
        self.assertIsNotNone(prior)
        self.assertIsNone(ctx.direct_origin(repo, suite, prior, "spec"))

    def test_gate_rechecks_latest_origin_and_run_attempt(self):
        ctx, repo, suite, statuses, manifest, record, meta = self.fixture()
        proof = ctx.prior(repo, suite)
        plan = pe.SuitePlan(ctx, repo, B, ctx.target_at(repo, B), suite)
        plan.fps = {"spec": "1"*64}
        plan.receipts = {"spec": {"fingerprint": "1"*64, "origin": ctx.identity(proof)}}
        terminal = status(suite, pin=C, workflow=D, description=f"REUSED_VERIFIED wf={D} pin={C}")
        terminal.update(id=11, url=f"https://api.github.com/repos/{ci.CONFIG['owner']}/{repo}/statuses/{B}")
        statuses[B] = [terminal]
        plan.terminal, plan.terminal_outcome = terminal, "REUSED_VERIFIED"
        self.assertEqual(plan.gate(), "REUSED_VERIFIED")
        meta["run_attempt"] = 2
        self.assertEqual(plan.gate(), "BLOCKED")
        meta["run_attempt"] = 1
        statuses[A] = [status(suite, state="failure"), statuses[A][0]]
        self.assertEqual(plan.gate(), "BLOCKED")


class CurrentGateTests(unittest.TestCase):
    def test_current_head_movement_blocks_even_completed_groups(self):
        config = deepcopy(ci.CONFIG)
        api = Mock()
        api.history.side_effect = lambda repo, target: [A] if repo == "english" else [B]
        heads = {"english": A, "english-content": B, "english-action": D}
        api.request.side_effect = lambda path: {"sha": heads[path.split("/")[3]]}
        context = Mock()
        context.public = {C}
        context.product_sha = A
        plans = []
        def plan_factory(ctx, repo, sha, target, suite, full=False):
            plan = Mock()
            plan.full = full
            plan.fps = {"group": "1"*64}
            plan.receipts = {"group": {"origin": None}}
            plan.outcome.return_value = "FULL_PASS"
            plan.gate.return_value = "FULL_PASS"
            plans.append(plan)
            return plan
        def verify(repo, sha, target, suite, token):
            heads["english-content"] = E
            return "FULL_PASS"
        with patch.object(ci, "CONFIG", config), patch.object(pe, "EvidenceContext", return_value=context), \
             patch.object(ci, "revision_targets", side_effect=lambda target, hist: {
                 hist[-1]: {"pin": C, "suites": target["suites"]}}), \
             patch.object(ci, "lock_revisions", return_value=set()), \
             patch.object(pe, "SuitePlan", side_effect=plan_factory), \
             patch.object(ci, "verify", side_effect=verify), \
             patch("builtins.print") as output:
            # F01 ancestry was already validated in the legacy contract tests.
            for target in config["targets"].values():
                target.pop("f01_from", None)
            self.assertEqual(pe.run_current(api, "ci[bot]", D, "all", None, "full"), 1)
        self.assertTrue(plans and all(p.full for p in plans))
        gates = [json.loads(c.args[0]) for c in output.call_args_list
                 if c.args and '"kind": "CURRENT_HEAD_GATE"' in c.args[0]]
        self.assertEqual(len(gates), 2)
        self.assertTrue(all(g["outcome"] == "BLOCKED" for g in gates))


class ExecutionTests(unittest.TestCase):
    def test_scoped_real_commands_and_unchanged_head(self):
        from test_content_transition import synth_schemas, candidate, blank_state
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=source, stderr=subprocess.DEVNULL,
                                               text=True).strip()
            git("init", "-q")
            git("config", "user.name", "TEST_ONLY")
            git("config", "user.email", "test-only@example.invalid")
            git("config", "commit.gpgsign", "false")
            synth_schemas(source / "schemas")
            for path, data in ((pe.LEDGER, json.dumps(blank_state())),
                               ("README.md", "# TEST_ONLY bootstrap\n"),
                               ("docs/foundation-text-catalog.md", "# TEST_ONLY catalog\n"),
                               ("docs/quality-stress-audit.md", "# Test\n")):
                dest = source / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(data)
            def commit(message):
                git("add", ".")
                git("commit", "-qm", message)
                return git("rev-parse", "HEAD")
            base = commit("TEST_ONLY baseline")
            def tree(repo, sha):
                result = {}
                for line in git("ls-tree", "-r", sha).splitlines():
                    entry, path = line.split("\t", 1)
                    result[path] = tuple(entry.split())
                return result
            target = {"pin": A}
            context = Mock()
            context.bootstrap.return_value = base
            context.bootstrap_verified.return_value = True
            context.tree.side_effect = tree
            context.implementation, context.product_authority = "1"*64, "2"*64
            context.direct_origin.side_effect = lambda r,s,prior,g: {
                "source_sha": prior["source_sha"], "workflow_sha": D, "run_id": "123", "attempt": 1}
            env = {**ci.clean_env(), "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
            environment = pe.environment_signature(sys.executable, source, env)
            suite = "content-quality"
            def baseline(sha, lexical_paths):
                fps = pe.fingerprints(repo="english-content", suite=suite, target=target,
                    tree=tree("", sha), implementation=context.implementation, environment=environment,
                    product_authority=context.product_authority, bootstrap=tree("", base), lexical_paths=lexical_paths)
                context.prior.return_value = {"source_sha": sha, "item": {"id": 1},
                    "verification": {"groups": {g: {"fingerprint": fp} for g, fp in fps.items()}}}
            def execute(sha, expected, groups):
                plan = pe.SuitePlan(context, "english-content", sha, target, suite)
                # Any unintended regression execution fails instead of becoming a mock PASS.
                bad = [sys.executable, "-c", "raise SystemExit(99)"]
                before = time.monotonic()
                with patch.object(ci, "grouped_command", side_effect=AssertionError("unnecessary integration")):
                    result = ci.verify_planned(plan, sys.executable, source, env, env,
                                               [bad, bad, bad], bad, ["unused"] * 6,
                                               [("E02", ["unused"] * 8, 1)])
                self.assertEqual(result, expected)
                self.assertEqual({g for g, r in plan.receipts.items() if r["origin"] is None}, groups)
                print("TEST_ONLY scope", result, "executed", len(groups), "reused",
                      sum(r["origin"] is not None for r in plan.receipts.values()),
                      "seconds", round(time.monotonic()-before, 3))
            (source / "README.md").write_text("# TEST_ONLY published routing\n")
            (source / "docs/foundation-text-catalog.md").write_text("# TEST_ONLY corrected test count\n")
            published = commit("TEST_ONLY published baseline")
            baseline(published, [])
            batch_path = "data/candidates/test-only.json"
            dest = source / batch_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            batch = candidate("synthetic-test-only", batch="test-only-new")
            batch["records"][0]["sourceItemKey"] = "TEST_ONLY:1"
            dest.write_text(json.dumps(batch))
            head = commit("TEST_ONLY lexical addition")
            execute(head, "SCOPED_PASS", {"content", "documents"})
            # A full request and missing trusted evidence must not reuse
            # even an otherwise safely scoped lexical delta.
            prior = context.prior.return_value
            for full in (True, False):
                with self.subTest(full=full):
                    context.prior.return_value = prior if full else None
                    plan = pe.SuitePlan(context, "english-content", head, target, suite, full=full)
                    plan.prepare(sys.executable, source, env)
                    self.assertTrue(all(plan.needs(g) for g in pe.group_names(suite)))
            context.prior.return_value = prior
            baseline(head, [batch_path])
            # Verify multiple distinct unapplied batches in one delta.
            second_path = "data/candidates/test-only-b.json"
            second = candidate("synthetic-test-only-second", batch="test-only-second")
            second["records"][0]["sourceItemKey"] = "TEST_ONLY:2"
            (source / second_path).write_text(json.dumps(second))
            third_path = "data/candidates/test-only-c.json"
            third = candidate("synthetic-test-only-third", batch="test-only-third")
            third["records"][0]["sourceItemKey"] = "TEST_ONLY:3"
            (source / third_path).write_text(json.dumps(third))
            multi_head = commit("TEST_ONLY multiple lexical additions")
            execute(multi_head, "SCOPED_PASS", {"content", "documents"})
            all_paths = [batch_path, second_path, third_path]
            baseline(multi_head, all_paths)
            (source / "docs/quality-stress-audit.md").write_text("# Test updated\n")
            doc_head = commit("TEST_ONLY documentation")
            execute(doc_head, "SCOPED_PASS", {"documents"})
            baseline(doc_head, all_paths)
            context.api.status.reset_mock()
            execute(doc_head, "REUSED_VERIFIED", set())
            context.api.status.assert_not_called()
            # A second unverified batch sharing an immutable source identity fails.
            second = deepcopy(batch)
            second["batchId"] = "test-only-next"
            second["records"][0]["entity"]["lemma"] = "different"
            (source / "data/candidates/second.json").write_text(json.dumps(second))
            bad_head = commit("TEST_ONLY duplicate source")
            execute(bad_head, "FAIL", {"documents"})


if __name__ == "__main__":
    unittest.main()
