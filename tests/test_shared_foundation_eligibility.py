"""Synthetic shared eligibility controls, never genuine content attestations."""
from copy import deepcopy
import unittest

from english_action.content import eligibility as engine
from english_action.content.spawn import _hash


def finding(value):
    return {"status": "supported", "observed": value,
            "reason": "Synthetic fixture stipulates exact reviewed semantics."}


def snapshot(answer, *, scope="text_activity", sources=None, role="practice"):
    core = {"recipeCode": "test-recipe", "revision": 1,
            "objectiveRefs": [{"productRef": {"sourceCommit": "a" * 40}}],
            "provenance": {"sourceRef": "test-only"}, "prompt": "Fixture only",
            "sources": sources or [{"binding": "embedded", "content": {"kind": "text", "text": "Fixture"}}],
            "response": {"interactionKind": answer["kind"], "variant": answer["mode"]},
            "knowledgeOperation": "test operation", "knowledgeBindings": []}
    draft = {"candidateId": "test-only", "recipe": core["recipeCode"], "revision": 1,
             "objective": "test-objective", "construct": "test-construct", "role": role,
             "records": [core, {"revision": 1, "response": deepcopy(core["response"]),
                                "answer": answer, "explanationVi": "Test explanation"}],
             "dependencies": [{"id": "test-dependency", "revision": 1}],
             "status": "HOLD", "publicationEligible": False, "validation": {"status": "PASS"},
             "contractVersion": "foundation-text/v2", "qualificationScope": scope,
             "correctionRoundsUsed": 0, "provenance": {"currentAuthoring": {"method": "test-only"}}}
    draft["snapshotDigest"] = _hash(draft)
    return {"draft": draft, "productAuthority": {"commit": "a" * 40},
            "policyAuthority": {"commit": "a" * 40}}


def evidence(snap, *, solutions=None):
    # These callbacks are test-only. The real Factory must authenticate the
    # exact snapshot, Product scope, generation, editorial and rights facts.
    h = engine.prepare_foundation_text_review(snap, verify_snapshot=lambda **kw: True)
    b, packet = h["binding"], h["blindPacket"]
    core, spec = snap["draft"]["records"]
    a = spec["answer"]
    exact = {k: b[k] for k in ("candidateId", "candidateRevision", "sourceRevision",
                              "contentHash", "factoryBindingDigest")}
    checks = {"linguisticCorrectness": finding({"prompt": core["prompt"], "sources": core["sources"]}),
              "vietnameseExplanation": finding(spec["explanationVi"]),
              "suitability": finding({"objective": packet["objective"], "construct": packet["construct"],
                                     "knowledge": core["knowledgeBindings"], "role": packet["role"]}),
              "responseConditions": finding({"response": core["response"],
                    "comparison": {k: a[k] for k in ("normalization", "spelling", "wordCount",
                      "ambiguity", "optionReuse", "minSelections", "maxSelections", "relationMode",
                      "reviewMode") if k in a}})}
    ev = {"status": "supported", "uncertain": False, "unresolved": [],
          "reasoning": "Synthetic exact review evidence.", "checks": checks}
    structured = [s["content"] for s in core["sources"] if s["content"]["kind"] in ("table", "chart_facts")]
    if structured:
        checks["sourceInterpretation"] = finding(structured)
    if solutions is None:
        checks["openReview"] = finding({k: a[k] for k in ("requirements", "checklist", "rubricRef",
                    "reviewedExamples", "limitations", "reviewPolicyRef", "evidenceRequired") if k in a})
        checks["permissibleFeedback"] = finding("self_review_only")
    else:
        ev["solutions"] = solutions
        checks["answerCompleteness"] = finding(solutions)
        individual = ([{"blank": k, "value": v} for k, values in solutions.items() for v in values]
                      if isinstance(solutions, dict) else solutions)
        ev["solutionFindings"] = [{"solution": v, "reason": "Fixture stipulates this solution."} for v in individual]
        if a["kind"] == "choice":
            ev["optionFindings"] = {k: {"option": v, "valid": k in a["correctKeys"],
                    "reason": "Fixture stipulates option validity."} for k, v in a["options"].items()}
    common = {**exact, "policyVersion": "test-policy", "verifiedAt": "2020-01-01T00:00:00Z"}
    claims = [{**common, "fieldPath": p, "valueDigest": d, "evidenceId": f"test:{i}",
               "sourceId": "test-source", "sourceVersion": "test", "locator": "test",
               "claim": "test", "limitations": "synthetic only"}
              for i, (p, d) in enumerate(h["claimDigests"].items())]
    return {"qa_run": {**exact, "runId": "test-qa", "actorId": "test-actor", "procedureVersion": "test",
                       "blindPacketDigest": b["blindPacketDigest"], "actorKind": "ai",
                       "independence": "separate_run", "evaluation": ev},
            "claims": claims, "rights": {**common, "status": "redistributable", "useScope": b["useScope"],
                  **{k: "test" for k in ("evidenceId", "origin", "rightsHolder", "rightsBasis", "territory")}},
            "policy": {"version": "test-policy", "recipe": b["recipe"], "objective": packet["objective"],
                       "useScope": b["useScope"], "status": "active", "authority": b["policyAuthority"]},
            **{k: lambda **kw: True for k in ("verify_generation", "verify_qa", "verify_policy",
                       "verify_claim", "verify_rights", "verify_dependency", "verify_closure")}}


class SharedFoundationEligibilityTests(unittest.TestCase):
    def assess(self, snap, ev):
        frozen = deepcopy(snap)
        return engine.assess_foundation_text(snap, verify_snapshot=lambda *, snapshot: snapshot == frozen, **ev)

    def test_closed_choice_typed_blanks_and_open_short_text(self):
        choice = {"kind": "choice", "mode": "single", "options": {"a": "yes", "b": "no"},
                  "correctKeys": ["a"], "minSelections": 1, "maxSelections": 1,
                  "optionReuse": "forbidden"}
        fill = {"kind": "fill_blank", "mode": "typed", "blanks": {"gap": {"acceptedValues": ["yes", "sure"]}},
                "normalization": "trim_case_fold", "ambiguity": "none"}
        for answer, solutions in ((choice, [["a"]]), (fill, {"gap": ["yes", "sure"]})):
            snap = snapshot(answer)
            ev = evidence(snap, solutions=solutions)
            self.assertEqual(self.assess(snap, ev)["outcome"], "ELIGIBLE")
            ev["qa_run"]["evaluation"]["solutionFindings"].pop()
            self.assertEqual(self.assess(snap, ev)["outcome"], "HOLD")
        a = {"kind": "short_text", "mode": "typed", "reviewMode": "self_review",
             "requirements": ["Explain"], "checklist": ["Meaning"], "reviewedExamples": ["Example"],
             "rubricRef": {"test": "ref"}, "limitations": ["No grade"]}
        snap = snapshot(a)
        ev = evidence(snap)
        self.assertEqual(self.assess(snap, ev)["outcome"], "ELIGIBLE")
        ev["qa_run"]["evaluation"]["checks"]["permissibleFeedback"] = finding("automatic_grade")
        self.assertEqual(self.assess(snap, ev)["outcome"], "HOLD")

    def test_position_choice_and_media_preparation_preserve_scope(self):
        answer = {"kind": "choice", "mode": "position_set", "options": {"a": "yes", "b": "no"},
                  "correctKeys": ["a"], "minSelections": 1, "maxSelections": 1,
                  "optionReuse": "forbidden", "positions": [{"key": "p1", "correctOptionKey": "a"}]}
        snap = snapshot(answer, scope="text_source_preparation")
        ev = evidence(snap, solutions=[["a"]])
        self.assertEqual(self.assess(snap, ev)["textPreparation"]["status"], "HOLD")
        ev["qa_run"]["evaluation"]["checks"]["positionBindings"] = finding(answer["positions"])
        result = self.assess(snap, ev)
        self.assertEqual(result["textPreparation"]["status"], "ELIGIBLE")
        self.assertEqual(result["outcome"], "HOLD")
        self.assertIsNone(result["consumerSnapshot"])
        ev["qa_run"]["evaluation"]["checks"]["positionBindings"] = finding([{"key": "p1", "correctOptionKey": "b"}])
        self.assertEqual(self.assess(snap, ev)["textPreparation"]["status"], "HOLD")

    def test_pairing_and_complete_order_use_exact_reviewed_solutions(self):
        pair = {"kind": "matching_ordering", "mode": "matching", "relationMode": "pairing",
                "tokens": {"a": "yes", "b": "no", "c": "affirmative", "d": "negative"},
                "relations": [{"from": "a", "to": "c"}, {"from": "b", "to": "d"}],
                "optionReuse": "forbidden"}
        order = {"kind": "matching_ordering", "mode": "ordering", "relationMode": "complete_order",
                 "tokens": {"a": "yes", "b": "today"}, "sequence": ["a", "b"],
                 "alternativeSequences": [["b", "a"]], "optionReuse": "forbidden"}
        for answer, solutions in ((pair, pair["relations"]), (order, [order["sequence"], *order["alternativeSequences"]])):
            with self.subTest(answer=answer["relationMode"]):
                snap = snapshot(answer)
                ev = evidence(snap, solutions=deepcopy(solutions))
                self.assertEqual(self.assess(snap, ev)["outcome"], "ELIGIBLE")
                ev["qa_run"]["evaluation"]["solutions"].pop()
                self.assertIn("INDEPENDENT_QA_UNVERIFIED_OR_DISPUTED", self.assess(snap, ev)["reasons"])

    def test_open_text_and_structured_source_require_review_not_grade(self):
        a = {"kind": "extended_text", "mode": "open", "requirements": ["Explain"],
             "checklist": ["State a trend"], "rubricRef": {"test": "ref"}, "limitations": ["No grade"]}
        snap = snapshot(a, sources=[{"binding": "embedded", "content": {"kind": "table", "rows": []}}])
        ev = evidence(snap)
        self.assertEqual(self.assess(snap, ev)["outcome"], "ELIGIBLE")
        ev["qa_run"]["evaluation"]["checks"].pop("sourceInterpretation")
        self.assertEqual(self.assess(snap, ev)["outcome"], "HOLD")
        ev = evidence(snap)
        ev["qa_run"]["evaluation"]["solutions"] = ["one supposed correct essay"]
        self.assertEqual(self.assess(snap, ev)["outcome"], "HOLD")

    def test_speech_preparation_cannot_become_final_activity(self):
        a = {"kind": "speech_response", "mode": "recorded", "requirements": ["Read"],
             "checklist": ["Self-review"], "limitations": ["No automatic grade"],
             "reviewPolicyRef": {"test": "ref"}, "evidenceRequired": "audio_recording"}
        snap = snapshot(a, scope="text_source_preparation")
        ev = evidence(snap)
        result = self.assess(snap, ev)
        self.assertEqual(result["outcome"], "HOLD")
        self.assertIsNone(result["consumerSnapshot"])
        self.assertEqual(result["textPreparation"]["status"], "ELIGIBLE")
        self.assertEqual(result["binding"]["useScope"], "foundation_text_source_preparation")
        state, receipt = engine.record_foundation_text_decision({}, "test-preparation", snap,
            verify_snapshot=lambda *, snapshot: snapshot == snap, **ev)
        self.assertEqual(receipt["status"], "recorded")
        self.assertIsNone(state["qualityDecisions"]["test-preparation"]["assessment"]["consumerSnapshot"])
        self.assertEqual(self.assess(snapshot(a), ev)["reasons"], ["SNAPSHOT_INVALID"])
        self.assertEqual(self.assess(snapshot(a, scope="text_source_preparation", role="independent"), ev)["reasons"],
                         ["SNAPSHOT_INVALID"])

    def test_revoked_rights_claims_and_malformed_qa_hold(self):
        a = {"kind": "short_text", "mode": "typed", "acceptedValues": ["yes"],
             "normalization": "exact", "spelling": "strict"}
        snap = snapshot(a)
        ev = evidence(snap, solutions=["yes"])
        self.assertEqual(self.assess(snap, ev)["outcome"], "ELIGIBLE")
        ev["rights"]["revokedAt"] = "2025-01-01T00:00:00Z"
        self.assertIn("SOURCE_OR_OUTPUT_RIGHTS_UNVERIFIED", self.assess(snap, ev)["reasons"])
        ev = evidence(snap, solutions=["yes"])
        ev["claims"][0]["disputed"] = True
        self.assertIn("CLAIM_EVIDENCE_INCOMPLETE", self.assess(snap, ev)["reasons"])
        ev = evidence(snap, solutions=["yes"])
        ev["qa_run"]["evaluation"]["solutionFindings"] = [None]
        self.assertIn("INDEPENDENT_QA_UNVERIFIED_OR_DISPUTED", self.assess(snap, ev)["reasons"])

    def test_contextual_response_sets_require_exact_independent_joint_review(self):
        a = {"kind": "fill_blank", "mode": "typed", "normalization": "exact", "ambiguity": "none",
             "blanks": {"subject": {"acceptedValues": ["she"],
                        "contextAlternatives": [{"condition": "plural", "acceptedValues": ["they"]}]},
                        "verb": {"acceptedValues": ["is"],
                        "contextAlternatives": [{"condition": "plural", "acceptedValues": ["are"]}]}},
             "acceptedResponseSets": [{"subject": "she", "verb": "is"}, {"subject": "they", "verb": "are"}]}
        snap = snapshot(a)
        ev = evidence(snap, solutions=deepcopy(a["acceptedResponseSets"]))
        self.assertEqual(self.assess(snap, ev)["outcome"], "HOLD")
        checks = ev["qa_run"]["evaluation"]["checks"]
        checks["contextualAlternativesReview"] = finding(
            {"blanks": a["blanks"], "acceptedResponseSets": a["acceptedResponseSets"]})
        self.assertEqual(self.assess(snap, ev)["outcome"], "ELIGIBLE")
        ev["qa_run"]["evaluation"]["solutions"].append({"subject": "she", "verb": "are"})
        self.assertEqual(self.assess(snap, ev)["outcome"], "HOLD")
