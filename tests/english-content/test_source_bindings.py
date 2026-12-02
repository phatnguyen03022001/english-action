"""Synthetic E01 regression using caller-supplied, actual whole-app schemas.

Run explicitly with ENGLISH_CONTENT_SCHEMA_ROOT pointing to the producer's schemas.
No private records or schema copies belong in this repository.
"""
from copy import deepcopy
import os
import unittest

from english_action.content.whole_app import WholeAppSchemas, validate_whole_app
from english_action.content.foundation_authority import FoundationAuthority, ObjectiveContract, RecipeContract


def identifier(prefix, number):
    return f"{prefix}_00000000-0000-4000-8000-{number:012d}"


def ref(kind, number, revision):
    prefix = {"foundation_item": "itm", "exam_item": "itm", "stimulus": "st"}[kind]
    return {"scope": "canonical", "targetKind": kind,
            "id": identifier(prefix, number), "revision": revision}


def provenance():
    return {"sourceRef": "synthetic-test-only"}


def embedded():
    return {"binding": "embedded",
            "content": {"kind": "text", "text": "The train leaves at noon."},
            "provenance": provenance()}


def shared(number=2, revision=4):
    return {"binding": "shared", "ref": ref("stimulus", number, revision)}


def stimulus(number=2, revision=4, state="current"):
    return {"kind": "stimulus", "schemaVersion": 1,
            "id": identifier("st", number), "revision": revision,
            "lifecycle": {"state": state}, "provenance": provenance(),
            "content": {"kind": "text", "text": "The train leaves at noon."}}


def pair(kind="foundation_item"):
    product_ref = {"owner": "english", "sourcePath": "knowledge/synthetic.md",
                   "sourceCommit": "a" * 40, "locator": "A1/K2"}
    item = {"kind": kind, "schemaVersion": 1,
            "id": identifier("itm", 1), "revision": 3,
            "lifecycle": {"state": "current"}, "provenance": provenance(),
            "prompt": "When does the train leave?",
            "sources": [embedded()],
            "response": {"interactionKind": "choice", "variant": "single"},
            "answerSpecRef": {"id": identifier("ast", 1), "revision": 2}}
    if kind == "foundation_item":
        item.update(recipeCode="K2-21", primaryCompetency="K2",
                    objectiveRefs=[{"productRef": product_ref, "competency": "K2"}])
    else:
        item.update(examFamily="TOEIC",
                    formatRef={**product_ref, "locator": "Synthetic L&R format"},
                    taskProfileRef={**product_ref, "locator": "Synthetic reading task"})
    answer = {"kind": "answer_spec", "schemaVersion": 1,
              **item["answerSpecRef"], "itemRef": ref(kind, 1, 3),
              "response": deepcopy(item["response"]),
              "sourceBindings": [{"binding": "embedded", "itemRevision": 3}],
              "answer": {"kind": "choice", "mode": "single",
                         "options": {"a": "At noon", "b": "At night"},
                         "correctKeys": ["a"], "minSelections": 1,
                         "maxSelections": 1, "optionReuse": "forbidden"},
              "provenance": provenance()}
    return item, answer


def synthetic_exam_contracts():
    # Independent fixed TEST_ONLY contract for source binding tests. It is
    # unrelated to actual provider rules, and never projected from an item.
    base = {"owner": "english", "sourcePath": "knowledge/synthetic.md",
            "sourceCommit": "a" * 40}
    format_ref = {**base, "locator": "Synthetic L&R format"}
    profile_ref = {**base, "locator": "Synthetic reading task"}
    version = {"family": "TOEIC", "formatVariant": "listening_reading",
               "versionTag": "synthetic:v1", "formatRef": format_ref}
    return (
        {"kind": "exam_version", "schemaVersion": 1, **version,
         "offerings": ["toeic_listening_reading"], "reportingMode": "listening_reading",
         "sections": [{"key": "Reading", "position": 1, "taskProfileRefs": [profile_ref]}],
         "provenance": provenance()},
        {"kind": "task_profile", "schemaVersion": 1, "examVersion": version,
         "profileRef": profile_ref, "section": "Reading",
         "interaction": {"interactionKind": "choice", "variant": "single"},
         "stimulusRequirements": ["text"], "mediaModalities": ["text"],
         "policyStatus": "unresolved", "provenance": provenance()},
    )


class SourceBindingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = WholeAppSchemas(os.environ["ENGLISH_CONTENT_SCHEMA_ROOT"])

    def check(self, records, *, schema_valid=True, **kwargs):
        if schema_valid:
            for record in records:
                self.assertFalse(self.schemas.errors(record))
        # This suite tests source bindings, using explicitly synthetic product authority.
        kwargs.setdefault("trusted_foundation_authorities", (FoundationAuthority(
            "a" * 40, "knowledge/synthetic.md", "knowledge/synthetic.md",
            {"K2-21": RecipeContract("K2", frozenset({"choice"}), "a" * 64)},
            {"A1/K2": ObjectiveContract("K2", frozenset({("K2-21", "choice")}))}),))
        if any(record["kind"] == "exam_item" for record in records):
            kwargs.setdefault("canonical_records", synthetic_exam_contracts())
        result = validate_whole_app(records, schemas=self.schemas, **kwargs)
        self.assertFalse(result["publicationEligible"])
        return result

    def assert_pass(self, records, **kwargs):
        result = self.check(records, **kwargs)
        self.assertEqual((result["status"], result["diagnostics"]), ("PASS", []))

    def assert_fail(self, records, code, **kwargs):
        result = self.check(records, **kwargs)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn(code, {d["code"] for d in result["diagnostics"]})

    def test_embedded_binds_owning_item_revision_for_both_item_kinds(self):
        for kind in ("foundation_item", "exam_item"):
            with self.subTest(kind=kind):
                self.assert_pass(list(pair(kind)))

    def test_embedded_wrong_revision_is_rejected_even_if_answer_revision_matches(self):
        item, answer = pair()
        answer["sourceBindings"][0]["itemRevision"] = answer["revision"]
        self.assert_fail([item, answer], "ANSWER_SOURCE_MISMATCH")

    def test_shared_exact_reference_for_both_item_kinds(self):
        for kind in ("foundation_item", "exam_item"):
            with self.subTest(kind=kind):
                item, answer = pair(kind)
                item["sources"] = [shared()]
                answer["sourceBindings"] = [shared()]
                self.assert_pass([stimulus(), item, answer])

    def test_shared_identity_and_revision_mismatch_even_when_both_targets_exist(self):
        for number, revision in ((3, 4), (2, 5)):
            with self.subTest(number=number, revision=revision):
                item, answer = pair()
                item["sources"] = [shared()]
                answer["sourceBindings"] = [shared(number, revision)]
                self.assert_fail([stimulus(), stimulus(number, revision), item, answer],
                                 "ANSWER_SOURCE_MISMATCH")

    def test_shared_missing_wrong_revision_and_withdrawn_remain_rejected(self):
        item, answer = pair()
        item["sources"] = [shared()]
        answer["sourceBindings"] = [shared()]
        for sources, code in (([], "REFERENCE_MISSING"),
                              ([stimulus(revision=5)], "REFERENCE_REVISION"),
                              ([stimulus(state="withdrawn")], "DEPENDENCY_WITHDRAWN")):
            with self.subTest(code=code):
                self.assert_fail([*sources, item, answer], code)

    def test_mixed_bindings_preserve_cardinality_order_and_kind(self):
        item, answer = pair()
        item["sources"].append(shared())
        answer["sourceBindings"].append(shared())
        self.assert_pass([stimulus(), item, answer])
        original = deepcopy(answer["sourceBindings"])
        for bindings in (original[::-1], original[:1], original + [shared()],
                         [shared(), shared()]):
            with self.subTest(bindings=bindings):
                answer["sourceBindings"] = bindings
                self.assert_fail([stimulus(), item, answer], "ANSWER_SOURCE_MISMATCH")

    def test_malformed_or_unknown_binding_is_schema_invalid(self):
        for binding in ({"binding": "unknown"}, {"binding": "embedded"},
                        {"binding": "embedded", "itemRevision": True},
                        {"binding": "shared", "ref": {"scope": "canonical"}},
                        {"binding": "embedded", "itemRevision": 3, "content": {}}):
            with self.subTest(binding=binding):
                item, answer = pair()
                answer["sourceBindings"] = [binding]
                self.assert_fail([item, answer], "SCHEMA_INVALID", schema_valid=False)

    def test_external_exact_item_revision_binds_without_missing_payload(self):
        item, answer = pair()
        self.assert_pass([answer], canonical_records=[item])
        item["sources"][0].pop("content")
        self.assert_fail([answer], "ANSWER_SOURCE_MISMATCH", canonical_records=[item])

    def test_valid_embedded_is_not_publication_eligible(self):
        result = self.check(list(pair()), require_eligibility=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("EVIDENCE_UNVERIFIED", {d["code"] for d in result["diagnostics"]})


if __name__ == "__main__":
    unittest.main()
