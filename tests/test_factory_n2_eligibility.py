"""Synthetic trust-boundary controls; no production attestations."""
from copy import deepcopy
from datetime import datetime
import unittest

from english_action.content import eligibility
from english_action.content.spawn import _hash


class FactoryN2EligibilityTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "candidateId": "synthetic-family", "candidateRevision": 2,
            "recipe": "N2-06", "responseBranch": "type_in",
            "snapshotDigest": "a" * 64, "factoryCommit": "b" * 40,
            "artifactDigest": "c" * 64, "ledgerDigest": "d" * 64,
            "sourceRef": "synthetic-artifact#synthetic-family",
            "productAuthority": {"commit": "e" * 40, "recipeBlob": "f" * 40,
                                 "objectiveBlob": "1" * 40},
            "role": "practice", "correctionRoundsUsed": 1,
            "policyAuthority": {"commit": "e" * 40, "editorialBlob": "4" * 40, "decisionsBlob": "5" * 40},
            "content": {"context": "Use a possessive pronoun.", "prompt": "It is ___.",
                        "key": "mine", "alternatives": [], "rationale": "Possessive pronoun."},
            "provenance": {"firstAuthor": {"method": "SYNTHETIC_TEST_ONLY"},
                           "currentAuthoring": {"method": "SYNTHETIC_TEST_ONLY"},
                           "lineage": [{"revision": 1, "digest": "2" * 64},
                                       {"revision": 2, "previousDigest": "2" * 64, "digest": "a" * 64}]},
            "objective": "A1/N2", "construct": "possessive pronoun",
            "responseConstraints": ["Use a possessive pronoun."],
            "difficulty": {"intended": "A1"},
            "dependencies": [{"id": "synthetic-dependency", "revision": 1,
                              "recordDigest": "3" * 64, "role": "Required"}],
        }
        self.trusted = deepcopy(self.snapshot)

    def verify_snapshot(self, *, snapshot):
        return snapshot == self.trusted

    def assess(self, snapshot=None, **kwargs):
        api = getattr(eligibility, "assess_factory_n2_cloze", None)
        self.assertTrue(callable(api), "Factory snapshot eligibility path is missing")
        return api(self.snapshot if snapshot is None else snapshot,
                   **{"verify_snapshot": self.verify_snapshot, **kwargs})

    def evidence(self):
        packet = eligibility.prepare_factory_n2_review(
            self.snapshot, verify_snapshot=self.verify_snapshot)["blindPacket"]
        d = _hash(self.snapshot)
        content_hash = _hash(self.snapshot["content"])
        identity = {"candidateId": "synthetic-family", "candidateRevision": 2,
                    "sourceRevision": 2, "contentHash": content_hash,
                    "factoryBindingDigest": d}
        policy = {"version": "synthetic-policy", "recipe": "N2-06",
                  "objective": "A1/N2", "useScope": "foundation_p0a_text", "status": "active",
                  "authority": deepcopy(self.snapshot["policyAuthority"])}
        qa = {**identity, "runId": "synthetic-qa", "actorId": "synthetic-only",
              "actorKind": "ai", "independence": "separate_run", "procedureVersion": "test",
              "blindPacketDigest": _hash(packet),
              "evaluation": {"status": "supported", "uncertain": False, "answers": ["mine"],
                             "reasoning": "SYNTHETIC_ONLY", "checks": {k: "SYNTHETIC_ONLY" for k in
                             ("linguisticCorrectness", "answerCompleteness", "vietnameseExplanation", "suitability")}}}
        expected = {"/content/" + k: _hash(v) for k, v in self.snapshot["content"].items()}
        expected.update({"/objective": _hash(packet["objective"]),
                         "/construct": _hash(packet["construct"]),
                         "/responseConditions": _hash([packet["responseBranch"], packet["responseConstraints"]])})
        common = {**identity, "policyVersion": policy["version"], "verifiedAt": "2025-01-01T00:00:00Z"}
        claims = [{**common, "evidenceId": f"synthetic-{n}", "fieldPath": p, "valueDigest": v,
                   "sourceId": "synthetic", "sourceVersion": "fixture", "locator": "fixture",
                   "claim": "SYNTHETIC_ONLY", "limitations": "not real evidence"}
                  for n, (p, v) in enumerate(expected.items())]
        rights = {**common, "status": "redistributable", "useScope": "foundation_p0a_text",
                  "evidenceId": "synthetic-rights", "origin": "synthetic", "rightsHolder": "synthetic",
                  "rightsBasis": "synthetic-only", "territory": "synthetic"}
        return {"qa_run": qa, "claims": claims, "rights": rights, "policy": policy,
                **{k: lambda **kw: True for k in ("verify_qa", "verify_generation", "verify_closure",
                   "verify_claim", "verify_rights", "verify_policy", "verify_dependency")}}

    def test_verified_factory_snapshot_reaches_evidence_gates_without_spawn_history(self):
        result = self.assess()
        self.assertEqual(result["outcome"], "HOLD")
        self.assertNotIn("SNAPSHOT_INVALID", result["reasons"])
        self.assertEqual(result["binding"]["correctionRoundsUsed"], 1)
        self.assertEqual(result["binding"]["snapshotDigest"], self.snapshot["snapshotDigest"])
        self.assertIn("GENERATOR_PROVENANCE_UNVERIFIED", result["reasons"])
        self.assertIsNone(result["consumerSnapshot"])

    def test_synthetic_complete_evidence_uses_same_eligibility_and_decision_semantics(self):
        self.assess()
        evidence = self.evidence()
        result = self.assess(**evidence)
        self.assertEqual(result["outcome"], "ELIGIBLE")
        self.assertEqual(result["consumerSnapshot"]["dependencies"], self.snapshot["dependencies"])
        self.assertEqual(result["consumerSnapshot"]["content"], self.snapshot["content"])
        self.assertEqual(result["binding"]["factoryBindingDigest"], _hash(self.snapshot))
        initial = {}
        state, recorded = eligibility.record_factory_n2_decision(initial, "test", self.snapshot,
                         verify_snapshot=self.verify_snapshot, **evidence)
        self.assertEqual(recorded["status"], "recorded")
        self.assertEqual(initial, {})
        self.assertNotIn("candidates", state)
        recorded_at = state["qualityDecisionHistory"][0].get("recordedAt")
        self.assertIsInstance(recorded_at, str, "Factory decision must record its actual timestamp")
        self.assertIsNotNone(datetime.fromisoformat(recorded_at).tzinfo)
        replayed_state, replay = eligibility.record_factory_n2_decision(state, "test", self.snapshot,
                         verify_snapshot=self.verify_snapshot, **evidence)
        self.assertEqual(replay["status"], "replayed")
        self.assertEqual(replayed_state, state)
        self.assertEqual(eligibility.record_factory_n2_decision(state, "test", self.snapshot,
                         verify_snapshot=self.verify_snapshot)[1]["code"], "DECISION_ID_CONFLICT")

    def test_tampering_stale_revision_and_missing_dependencies_are_not_authenticated(self):
        self.assess()
        for change in ({"candidateRevision": 1}, {"snapshotDigest": "0" * 64},
                       {"content": {**self.snapshot["content"], "key": "his"}},
                       {"dependencies": []}, {"correctionRoundsUsed": 0}):
            with self.subTest(change=change):
                result = self.assess({**self.snapshot, **change}, **self.evidence())
                self.assertEqual(result["outcome"], "HOLD")
                self.assertIn("SNAPSHOT_INVALID", result["reasons"])
        self.assertIn("SNAPSHOT_INVALID", self.assess(verify_snapshot=None)["reasons"])

    def test_missing_evidence_and_wrong_snapshot_binding_fail_closed(self):
        self.assess()
        for change in ({"verify_generation": None}, {"verify_qa": None}, {"verify_claim": None},
                       {"verify_rights": None}, {"verify_policy": None}, {"verify_dependency": None},
                       {"verify_closure": None}):
            with self.subTest(change=change):
                self.assertEqual(self.assess(**{**self.evidence(), **change})["outcome"], "HOLD")
        for name in ("qa_run", "rights", "claims"):
            ev = self.evidence()
            target = ev[name][0] if name == "claims" else ev[name]
            target["factoryBindingDigest"] = "0" * 64
            self.assertEqual(self.assess(**ev)["outcome"], "HOLD")

    def test_trusted_projection_cannot_relabel_recipe_or_break_lineage(self):
        for change in ({"recipe": "N1-01"}, {"responseBranch": "choice"},
                       {"provenance": {**self.snapshot["provenance"], "lineage": [
                           {"revision": 1, "digest": "2" * 64},
                           {"revision": 2, "previousDigest": "0" * 64, "digest": "a" * 64}]}}):
            with self.subTest(change=change):
                candidate = {**self.snapshot, **change}
                self.trusted = deepcopy(candidate)
                self.assertEqual(self.assess(candidate)["reasons"], ["SNAPSHOT_INVALID"])

    def test_unauthorized_policy_revision_is_held_even_with_callback(self):
        evidence = self.evidence()
        evidence["policy"]["authority"]["editorialBlob"] = "0" * 40
        self.assertIn("POLICY_UNVERIFIED", self.assess(**evidence)["reasons"])

    def test_snapshot_is_rechecked_before_eligible_or_recorded_decision(self):
        evidence = self.evidence()
        from unittest.mock import Mock
        verifier = Mock(side_effect=[True, False])
        result = self.assess(**evidence, verify_snapshot=verifier)
        self.assertEqual(result["reasons"], ["SNAPSHOT_INVALID"])
        self.assertIsNone(result["consumerSnapshot"])
        verifier = Mock(side_effect=[True, False])
        original = {}
        state, receipt = eligibility.record_factory_n2_decision(original, "stale", self.snapshot,
                      verify_snapshot=verifier, **evidence)
        self.assertEqual(state, original)
        self.assertEqual(receipt["code"], "DECISION_REVISION_STALE")
