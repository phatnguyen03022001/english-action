"""Synthetic DATA-05 contract/graph regression; no private datasets or scorer."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from english_action.content.whole_app import WholeAppSchemas, validate_whole_app
from english_action.content.foundation_authority import FoundationAuthority, ObjectiveContract, RecipeContract

IDS = {"core": "urn:english-content:core:v1",
       "assessment": "urn:english-content:assessment:v1",
       "exam": "urn:english-content:exam:v1",
       "media": "urn:english-content:media:v1"}


def ref(kind, id, rev=1):
    return {"scope": "canonical", "targetKind": kind, "id": id, "revision": rev}


PRODUCT_PATH = "knowledge/synthetic.md"
REVISION = "a" * 40
OTHER_REVISION = "b" * 40


def objective_ref(locator="A1/K2", competency="K2", revision=REVISION):
    return {"competency": competency, "productRef": {
        "owner": "english", "sourcePath": PRODUCT_PATH,
        "sourceCommit": revision, "locator": locator}}


def synthetic_authority(revision=REVISION, branches=frozenset({"choice"}), digest="a" * 64):
    # Synthetic verifier input, not a claim about the actual product catalog.
    return FoundationAuthority(revision, PRODUCT_PATH, PRODUCT_PATH,
        {"K2-21": RecipeContract("K2", branches, digest),
         "K3-27": RecipeContract("K3", frozenset({"speech_response"}), "b" * 64)},
        {"A1/K2": ObjectiveContract("K2", frozenset(("K2-21", b) for b in branches)),
         "A1/N1": ObjectiveContract("N1", frozenset(("K2-21", b) for b in branches)),
         "A1/K3": ObjectiveContract("K3", frozenset({("K3-27", "speech_response")})),
         "A1/K1": ObjectiveContract("K1", incompatible=frozenset(("K2-21", b) for b in branches))})


def item():
    return {"kind": "foundation_item", "schemaVersion": 1, "id": "itm_test",
            "revision": 1, "lifecycle": {"state": "current"},
            "response": {"interactionKind": "choice", "variant": "single"},
            "sources": [{"binding": "shared", "ref": ref("stimulus", "st_test")}],
            "dependencies": [], "answerSpecRef": {"id": "ast_test", "revision": 1},
            "recipeCode": "K2-21", "primaryCompetency": "K2",
            "objectiveRefs": [objective_ref()]}


def stimulus(state="current", revision=1):
    return {"kind": "stimulus", "schemaVersion": 1, "id": "st_test",
            "revision": revision, "lifecycle": {"state": state}, "dependencies": []}


def answer():
    return {"kind": "answer_spec", "schemaVersion": 1, "id": "ast_test", "revision": 1,
            "itemRef": ref("foundation_item", "itm_test"),
            "response": {"interactionKind": "choice", "variant": "single"},
            "sourceBindings": [{"binding": "shared", "ref": ref("stimulus", "st_test")}],
            "answer": {"kind": "choice", "mode": "single",
                       "options": {"a": "A", "b": "B"}, "correctKeys": ["a"],
                       "minSelections": 1, "maxSelections": 1}}


def codes(result):
    return {issue["code"] for issue in result["diagnostics"]}


class WholeAppTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for area, id in IDS.items():
            folder = self.root / area
            folder.mkdir()
            content = {"$schema": "https://json-schema.org/draft/2020-12/schema",
                       "$id": id, "type": "object", "additionalProperties": True,
                       "required": ["kind", "schemaVersion"],
                       "properties": {"kind": {"type": "string"},
                                      "schemaVersion": {"const": 1}}}
            (folder / f"{area}-v1.schema.json").write_text(json.dumps(content))
        self.schemas = WholeAppSchemas(self.root)

    def check(self, records, **kwargs):
        kwargs.setdefault("trusted_foundation_authorities", (synthetic_authority(),))
        return validate_whole_app(records, schemas=self.schemas, **kwargs)

    def test_complete_exact_revision_graph_passes_contract_validation(self):
        outcome = self.check([stimulus(), item(), answer()])
        self.assertEqual((outcome["status"], outcome["diagnostics"]), ("PASS", []))

    def bounded_graph(self, kind, mode, key):
        candidate, spec = item(), answer()
        candidate["response"] = spec["response"] = {
            "interactionKind": kind, "variant": mode}
        spec["answer"] = {"kind": kind, "mode": mode, **key}
        return [stimulus(), candidate, spec]

    def check_bounded(self, graph):
        branch = graph[1]["response"]["interactionKind"]
        return self.check(graph, trusted_foundation_authorities=(
            synthetic_authority(branches=frozenset({branch})),))

    def test_complete_order_alternatives_must_be_distinct_complete_token_sequences(self):
        key = {"relationMode": "complete_order",
               "tokens": {"a": "we", "b": "won", "c": "today"},
               "optionReuse": "forbidden", "sequence": ["a", "b", "c"]}
        for alternatives, expected in (
            (None, None),
            ([["c", "a", "b"]], None),
            ([["c", "a", "x"]], "ANSWER_TOKEN_MISSING"),
            ([["c", "a"]], "ANSWER_ORDER_INCOMPLETE"),
            ([["c", "a", "a"]], "ANSWER_ORDER_INCOMPLETE"),
            ([["c", "a", "b"], ["c", "a", "b"]], "ANSWER_ALTERNATIVE_DUPLICATE"),
            ([["a", "b", "c"]], "ANSWER_ALTERNATIVE_DUPLICATE"),
        ):
            with self.subTest(alternatives=alternatives):
                graph = self.bounded_graph("matching_ordering", "ordering", deepcopy(key))
                if alternatives is not None:
                    graph[2]["answer"]["alternativeSequences"] = alternatives
                result = self.check_bounded(graph)
                self.assertEqual(result["status"], "FAIL" if expected else "PASS", result)
                if expected:
                    self.assertIn(expected, codes(result))
        graph = self.bounded_graph("matching_ordering", "matching", {
            "relationMode": "pairing", "tokens": {"a": "left", "b": "right"},
            "optionReuse": "forbidden", "relations": [{"from": "a", "to": "b"}],
            "alternativeSequences": [["a", "b"]]})
        self.assertIn("ANSWER_MODE_MISMATCH", codes(self.check_bounded(graph)))

    def test_foundation_bounded_short_text_checks_every_accepted_value(self):
        for values, bounds, expected in (
            (["home"], {"maximum": 1}, None),
            (["I am at home"], {"maximum": 4}, None),
            (["I am at home"], {"maximum": 1}, "ANSWER_WORD_COUNT"),
            (["home", "I am at home"], {"maximum": 1}, "ANSWER_WORD_COUNT"),
            (["home"], {"minimum": 2, "maximum": 4}, "ANSWER_WORD_COUNT"),
            (["home"], {"minimum": 3, "maximum": 1}, "ANSWER_WORD_COUNT_BOUNDS"),
            (["I am at home"], None, None),
            (["  don't\t re-enter  "], {"minimum": 2, "maximum": 2}, None),
        ):
            with self.subTest(values=values, bounds=bounds):
                key = {"acceptedValues": values, "normalization": "exact", "spelling": "strict"}
                if bounds is not None:
                    key["wordCount"] = bounds
                result = self.check_bounded(self.bounded_graph("short_text", "typed", key))
                self.assertEqual(result["status"], "FAIL" if expected else "PASS", result)
                if expected:
                    self.assertIn(expected, codes(result))

    def test_foundation_word_count_cannot_conflict_with_response_constraint(self):
        graph = self.bounded_graph("short_text", "typed", {
            "acceptedValues": ["at home"], "normalization": "exact", "spelling": "strict",
            "wordCount": {"maximum": 2}})
        graph[1]["response"] = {"interactionKind": "short_text", "variant": "typed",
                                "constraints": {"maxWords": 1}}
        result = self.check_bounded(graph)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertIn("ANSWER_WORD_COUNT_CONFLICT", codes(result))
        del graph[2]["answer"]["wordCount"]
        result = self.check_bounded(graph)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertIn("ANSWER_WORD_COUNT", codes(result))

    def test_foundation_canonical_short_text_respects_active_item_word_limit(self):
        graph = self.bounded_graph("short_text", "typed", {
            "acceptedValues": ["at home"], "normalization": "exact", "spelling": "strict"})
        graph[1]["response"] = {"interactionKind": "short_text", "variant": "typed",
                                "constraints": {"maxWords": 1}}
        result = self.check(graph[:2], canonical_records=(graph[2],),
                            trusted_foundation_authorities=(
                                synthetic_authority(branches=frozenset({"short_text"})),))
        self.assertEqual(result["status"], "FAIL", result)
        self.assertIn("ANSWER_WORD_COUNT", codes(result))
        self.assertEqual(result["affected"], [graph[1]["id"]])

    def test_foundation_recipe_requires_authoritative_semantics(self):
        candidate = item()
        candidate.update(recipeCode="K3-27", primaryCompetency="K3",
                         objectiveRefs=[{"competency": "K3", "productRef": {
                             "owner": "english", "sourcePath": "knowledge/synthetic.md",
                             "sourceCommit": "a" * 40, "locator": "A1/K3"}}])
        result = self.check([stimulus(), candidate, answer()],
                            trusted_foundation_authorities=())
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["publicationEligible"])

    def test_foundation_rejects_incompatible_recipe_branch_primary_and_objective(self):
        for changes, expected in (
            ({"recipeCode": "K3-27", "primaryCompetency": "K3",
              "objectiveRefs": [objective_ref("A1/K3", "K3")]},
             "PRODUCT_RECIPE_RESPONSE_MISMATCH"),
            ({"recipeCode": "K2-99"}, "PRODUCT_RECIPE_UNKNOWN"),
            ({"primaryCompetency": "N1"}, "PRODUCT_RECIPE_COMPETENCY_MISMATCH"),
            ({"objectiveRefs": [objective_ref("A1/K1", "K1")]},
             "PRODUCT_OBJECTIVE_OPERATION_MISMATCH"),
            ({"objectiveRefs": [objective_ref("A1/K2", "K1")]},
             "PRODUCT_OBJECTIVE_COMPETENCY_MISMATCH"),
        ):
            with self.subTest(expected=expected):
                candidate = item()
                candidate.update(changes)
                result = self.check([stimulus(), candidate, answer()])
                self.assertEqual(result["status"], "FAIL")
                self.assertIn(expected, codes(result))
                self.assertFalse(result["publicationEligible"])

    def test_foundation_blocks_unverified_wrong_or_conflicting_authority(self):
        for authorities in ((), ({"source_commit": REVISION},),
                            (synthetic_authority(OTHER_REVISION),),
                            (synthetic_authority(), synthetic_authority(
                                branches=frozenset({"short_text"})))):
            with self.subTest(authorities=authorities):
                result = self.check([stimulus(), item(), answer()],
                                    trusted_foundation_authorities=authorities)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertFalse(result["publicationEligible"])

    def test_foundation_multi_competency_and_mixed_revisions_require_each_mapping(self):
        candidate = item()
        candidate["objectiveRefs"].append(objective_ref("A1/N1", "N1", OTHER_REVISION))
        records = [stimulus(), candidate, answer()]
        self.assertEqual(self.check(records)["status"], "BLOCKED")
        both = (synthetic_authority(), synthetic_authority(OTHER_REVISION))
        self.assertEqual(self.check(records, trusted_foundation_authorities=both)["status"], "PASS")
        conflicting = (both[0], synthetic_authority(OTHER_REVISION, frozenset({"short_text"})))
        result = self.check(records, trusted_foundation_authorities=conflicting)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("PRODUCT_RECIPE_AUTHORITY_CONFLICT", codes(result))
        changed_definition = (both[0], synthetic_authority(OTHER_REVISION, digest="c" * 64))
        result = self.check(records, trusted_foundation_authorities=changed_definition)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("PRODUCT_RECIPE_AUTHORITY_CONFLICT", codes(result))

    def test_foundation_conflicting_objective_evidence_and_malformed_descriptor_block(self):
        authority = synthetic_authority()
        mapping = dict(authority.objectives)
        mapping["A1/K2"] = ObjectiveContract("K2",
            frozenset({("K2-21", "choice")}), frozenset({("K2-21", "choice")}))
        contradictory = FoundationAuthority(REVISION, PRODUCT_PATH, PRODUCT_PATH,
                                             authority.recipes, mapping)
        malformed = FoundationAuthority(REVISION, PRODUCT_PATH, PRODUCT_PATH,
                                         {"K2-21": {"branches": ["choice"]}}, mapping)
        for descriptor in (contradictory, malformed):
            with self.subTest(descriptor=descriptor):
                result = self.check([stimulus(), item(), answer()],
                                    trusted_foundation_authorities=(descriptor,))
                self.assertEqual(result["status"], "BLOCKED")
                self.assertFalse(result["publicationEligible"])

    def test_foundation_unknown_objective_and_unproven_operation_block_not_fail(self):
        for target in (objective_ref("A2/K2"), objective_ref("A1/K3", "K3")):
            with self.subTest(target=target):
                candidate = item()
                candidate["objectiveRefs"].append(target)
                result = self.check([stimulus(), candidate, answer()])
                self.assertEqual(result["status"], "BLOCKED")

    def test_missing_wrong_revision_and_withdrawn_references(self):
        self.assertIn("REFERENCE_MISSING", codes(self.check([item(), answer()])))
        self.assertIn("REFERENCE_REVISION", codes(self.check([stimulus(revision=2), item(), answer()])))
        self.assertIn("DEPENDENCY_WITHDRAWN", codes(self.check([stimulus("withdrawn"), item(), answer()])))
        self.assertEqual(self.check([stimulus(), item(), answer()])["status"], "PASS")

    def test_wrong_type_and_duplicate_canonical_identity(self):
        data = [stimulus(), item(), answer()]
        bad = deepcopy(data)
        bad[1]["sources"][0]["ref"]["targetKind"] = "exam_item"
        self.assertIn("REFERENCE_TYPE", codes(self.check(bad)))
        self.assertIn("IDENTITY_CONFLICT", codes(self.check(data + [deepcopy(data[0])])))

    def test_answer_binding_and_option_cardinality(self):
        data = [stimulus(), item(), answer()]
        bad = deepcopy(data)
        bad[2]["answer"]["correctKeys"] = ["z"]
        self.assertIn("ANSWER_OPTION_MISSING", codes(self.check(bad)))
        bad = deepcopy(data)
        bad[2]["response"]["variant"] = "multiple"
        self.assertIn("ANSWER_RESPONSE_MISMATCH", codes(self.check(bad)))
        bad = deepcopy(data)
        bad[2]["itemRef"]["revision"] = 2
        self.assertIn("REFERENCE_REVISION", codes(self.check(bad)))

    def test_borrowed_answer_is_attributed_only_to_borrowing_item(self):
        owner, spec = item(), answer()
        borrower = deepcopy(owner)
        borrower["id"] = "itm_borrower"
        dependent = stimulus()
        dependent["id"] = "st_dependent"
        dependent["dependencies"] = [ref("foundation_item", borrower["id"])]
        unrelated = stimulus()
        unrelated["id"] = "st_unrelated"
        result = self.check([stimulus(), owner, spec, borrower, dependent, unrelated])
        self.assertEqual(result["status"], "FAIL", result)
        self.assertEqual(set(result["affected"]), {borrower["id"], dependent["id"]})
        self.assertEqual([(d["code"], d["entity"], d["path"]) for d in result["diagnostics"]],
                         [("ANSWER_ITEM_BINDING", borrower["id"], "answerSpecRef")])
        self.assertFalse(result["publicationEligible"])

    def test_external_answer_requires_exact_canonical_owner(self):
        owner, spec = item(), answer()
        self.assertEqual(self.check([stimulus(), owner], canonical_records=(spec,))["status"], "PASS")
        for field, value in (("scope", "candidate"), ("targetKind", "exam_item"),
                             ("id", "itm_other"), ("revision", 2)):
            with self.subTest(field=field):
                invalid = deepcopy(spec)
                invalid["itemRef"][field] = value
                result = self.check([stimulus(), owner], canonical_records=(invalid,))
                self.assertEqual(result["status"], "FAIL", result)
                self.assertEqual(result["affected"], [owner["id"]])
                self.assertEqual(codes(result), {"ANSWER_ITEM_BINDING"})
                self.assertEqual(result["diagnostics"][0]["path"], "answerSpecRef")
        invalid = deepcopy(spec)
        invalid.pop("itemRef")
        self.assertEqual(codes(self.check([stimulus(), owner], canonical_records=(invalid,))),
                         {"ANSWER_ITEM_BINDING"})

    def test_shared_stimulus_and_independent_revisions_keep_reciprocal_pairs(self):
        owner, spec = item(), answer()
        another, another_spec = deepcopy(owner), deepcopy(spec)
        another["id"] = "itm_other"
        another_spec["id"] = "ast_other"
        another_spec["itemRef"] = ref("foundation_item", another["id"])
        another["answerSpecRef"]["id"] = another_spec["id"]
        revised, revised_spec = deepcopy(owner), deepcopy(spec)
        revised["revision"] = 2
        revised["answerSpecRef"]["revision"] = revised_spec["revision"] = 3
        revised_spec["itemRef"]["revision"] = 2
        records = [stimulus(), owner, spec, another, another_spec, revised, revised_spec]
        self.assertEqual(self.check(records)["status"], "PASS")
        revised["answerSpecRef"]["revision"] = 1
        records.remove(revised_spec)
        result = self.check(records)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertEqual(codes(result), {"ANSWER_ITEM_BINDING"})
        self.assertEqual(result["affected"], [revised["id"]])

    def test_borrowed_answer_remains_invalid_after_diagnostic_capacity(self):
        owner, spec = item(), answer()
        borrower = deepcopy(owner)
        borrower["id"] = "itm_borrower"
        early = []
        for n in range(3):
            source = stimulus()
            source["id"] = f"st_invalid_{n}"
            source["dependencies"] = [ref("stimulus", "st_absent")]
            early.append(source)
        full = self.assert_limit_invariance(
            [*early, stimulus(), owner, spec, borrower], "FAIL",
            {borrower["id"], *(r["id"] for r in early)})
        self.assertIn("ANSWER_ITEM_BINDING", codes(full))
        limited = self.check([*early, stimulus(), owner, spec, borrower], limit=3)
        self.assertNotIn("ANSWER_ITEM_BINDING", codes(limited))

    def test_transitive_invalidation_without_unrelated_items(self):
        other = stimulus()
        other["id"] = "st_other"
        dependent = item()
        dependent["dependencies"] = [ref("stimulus", "st_test")]
        dependent["sources"][0]["ref"] = ref("stimulus", "st_other")
        result = self.check([stimulus("withdrawn"), other, dependent, answer()])
        self.assertIn("DEPENDENCY_WITHDRAWN", codes(result))
        self.assertIn("itm_test", result["affected"])
        self.assertNotIn("st_other", result["affected"])

    def test_reject_unresolved_and_remote_schema_refs(self):
        path = self.root / "assessment" / "assessment-v1.schema.json"
        schema = json.loads(path.read_text())
        schema["properties"]["source"] = {"$ref": "https://malicious.example/schema"}
        path.write_text(json.dumps(schema))
        with self.assertRaises(ValueError):
            WholeAppSchemas(self.root)
        schema["properties"]["source"]["$ref"] = "urn:english-content:missing:v1#/$defs/unknown"
        path.write_text(json.dumps(schema))
        with self.assertRaises(ValueError):
            WholeAppSchemas(self.root)

    def test_asset_spec_never_implies_asset_exists(self):
        media = {"kind": "audio_source", "schemaVersion": 1,
                 "sourceBinding": {"binding": "shared", "ref": ref("stimulus", "st_test")},
                 "reviewedText": "Hello.", "transcript": "Hello.",
                 "turns": [{"position": 1, "speakerKey": "A", "text": "Hello."}],
                 "speakers": [{"key": "A"}], "assetState": "not_generated"}
        source = stimulus()
        source.update(content={"kind": "text", "text": "Hello."},
                      provenance={"sourceRef": "synthetic:audio", "evidenceRefs": [],
                                  "rightsEvidenceRefs": []})
        self.assertEqual(self.check([source, media])["status"], "PASS")
        result = self.check([source, media], require_eligibility=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("MEDIA_NOT_GENERATED", codes(result))
        invalid = deepcopy(media)
        invalid["turns"][0]["speakerKey"] = "Z"
        self.assertIn("MEDIA_SPEAKER_MISSING", codes(self.check([source, invalid])))
        invalid = deepcopy(media)
        invalid["transcript"] = "Extra. Hello."
        self.assertIn("MEDIA_TRANSCRIPT_MISMATCH", codes(self.check([source, invalid])))
        source["content"]["text"] = "Different."
        self.assertIn("MEDIA_SOURCE_MISMATCH", codes(self.check([source, media])))

    def image_pair(self, facts, origin="deterministic_static_png_svg"):
        source = stimulus()
        provenance = {"sourceRef": "synthetic:image", "evidenceRefs": [],
                      "rightsEvidenceRefs": []}
        source.update(content=deepcopy(facts), provenance=provenance)
        image = {"kind": "image_source", "schemaVersion": 1,
                 "sourceBinding": {"binding": "shared", "ref": ref("stimulus", "st_test")},
                 "provenance": provenance, "intendedUse": "Synthetic test only",
                 "assetState": "not_generated", "renderingOrigin": origin,
                 "sourceFacts": deepcopy(facts), "sceneDescription": "Synthetic visual",
                 "requiredObjects": [{"key": "a", "description": "Visual object A"}],
                 "altText": "Synthetic visual"}
        return source, image

    def test_deterministic_image_scene_claims_fail_closed(self):
        # Even linked free-text scene relations cannot distinguish a reviewed
        # exact data graphic from an ordinary illustration.
        scenes = {
            "ordinary": {"kind": "scene", "description": "A book beside a cup.",
                         "objects": ["book", "cup"], "relations": [
                             {"subject": "book", "relation": "beside", "object": "cup"}]},
            "claimed_diagram": {"kind": "scene", "description": "A process diagram.",
                                "objects": ["intake", "filter"]},
            "process": {"kind": "scene", "description": "Intake flows to filter.",
                        "objects": ["intake", "filter"], "relations": [
                            {"subject": "intake", "relation": "flows to", "object": "filter"}]},
            "map": {"kind": "scene", "description": "Station north of park.",
                    "objects": ["station", "park"], "relations": [
                        {"subject": "station", "relation": "north of", "object": "park"}]},
        }
        for name, facts in scenes.items():
            with self.subTest(scene=name):
                source, image = self.image_pair(facts)
                image["intendedUse"] = "Educational diagram"
                result = self.check([source, image])
                self.assertEqual(result["status"], "FAIL", result)
                self.assertIn("MEDIA_DETERMINISTIC_SOURCE_REQUIRES_CHART_OR_TABLE_FACTS",
                              codes(result))
                self.assertFalse(result["publicationEligible"])
                image["renderingOrigin"] = "ai_pre_generated"
                self.assertEqual(self.check([source, image])["status"], "PASS")

    def test_deterministic_image_chart_and_table_source_only(self):
        chart = {"kind": "chart_facts", "axes": {"xLabel": "Day", "yLabel": "Count"},
                 "categories": ["A", "B"], "series": [{"label": "Count", "values": [1, 2]}],
                 "unit": "count"}
        table = {"kind": "table", "columns": [{"key": "n", "label": "Count"}],
                 "rows": [{"label": "A", "cells": [{"columnKey": "n", "value": 1}]}]}
        for facts in (chart, table):
            with self.subTest(kind=facts["kind"]):
                source, image = self.image_pair(facts)
                result = self.check([source, image])
                self.assertEqual(result["status"], "PASS", result)
                self.assertFalse(result["publicationEligible"])
                result = self.check([source, image], require_eligibility=True)
                self.assertEqual(result["status"], "BLOCKED", result)
                self.assertIn("MEDIA_NOT_GENERATED", codes(result))
                self.assertFalse(result["publicationEligible"])

        source, image = self.image_pair(chart)
        image["sourceFacts"]["series"][0]["values"].pop()
        result = self.check([source, image])
        self.assertEqual(result["status"], "FAIL", result)
        self.assertIn("MEDIA_CHART_SHAPE", codes(result))

        source, image = self.image_pair(chart)
        image["scaleConstraints"] = [{"axis": "y", "minimum": 0, "maximum": 1}]
        result = self.check([source, image])
        self.assertEqual(result["status"], "FAIL", result)
        self.assertIn("MEDIA_CHART_SCALE", codes(result))

    def test_evidence_unavailable_is_blocked_and_never_pass(self):
        result = self.check([stimulus(), item(), answer()], require_eligibility=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("EVIDENCE_UNVERIFIED", codes(result))
        self.assertEqual(self.check([stimulus(), item(), answer()])["status"], "PASS")

    def test_exam_form_bindings_are_exact(self):
        version = {"kind": "exam_version", "schemaVersion": 1,
                   "family": "PTE", "formatVariant": "core", "versionTag": "v1",
                   "formatRef": {"owner": "english", "sourcePath": "x",
                                 "sourceCommit": "a" * 40, "locator": "PTE Core"}}
        binding = {k: version[k] for k in ("family", "formatVariant", "versionTag", "formatRef")}
        blueprint = {"kind": "blueprint", "schemaVersion": 1, "compositionKey": "b",
                     "revision": 1, "examVersion": binding,
                     "completeness": "illustrative_unresolved", "sections": []}
        form = {"kind": "exam_form", "schemaVersion": 1, "formKey": "f",
                "revision": 1, "examVersion": binding,
                "blueprintRef": {"compositionKey": "b", "revision": 2},
                "sections": [], "mediaDependencies": []}
        result = self.check([version, blueprint, form])
        self.assertIn("BLUEPRINT_REVISION", codes(result))
        form["blueprintRef"]["revision"] = 1
        self.assertNotIn("BLUEPRINT_REVISION", codes(self.check([version, blueprint, form])))

    def test_same_batch_candidate_is_not_global_canonical(self):
        data = [stimulus(), item(), answer()]
        data[1]["dependencies"] = [{"scope": "candidate", "targetKind": "sns", "id": "candidate:local"}]
        entry = {"candidateId": "candidate:local", "batchId": "batch-A", "targetKind": "sns"}
        self.assertEqual(self.check(data, batch_id="batch-A", candidate_records=[entry])["status"], "PASS")
        self.assertIn("CANDIDATE_SCOPE_INVALID", codes(self.check(
            data, batch_id="batch-B", candidate_records=[entry])))
        self.assertIn("CANDIDATE_SCOPE_INVALID", codes(self.check(data)))

    def test_non_cyclic_dependency_and_invalid_cycle(self):
        source_a, source_b = stimulus(), stimulus()
        source_b["id"] = "st_other"
        source_a["dependencies"] = [ref("stimulus", "st_other")]
        source_b["dependencies"] = [ref("stimulus", "st_test")]
        self.assertIn("DEPENDENCY_CYCLE", codes(self.check([source_a, source_b])))
        source_b["dependencies"] = []
        self.assertNotIn("DEPENDENCY_CYCLE", codes(self.check([source_a, source_b])))

    def test_external_canonical_revision_is_not_silently_upgraded(self):
        data = [stimulus(), item(), answer()]
        data[1]["dependencies"] = [ref("sns", "sns_test", 2)]
        canonical = {"_id": "sns_test", "revision": 2, "lifecycleStatus": "active"}
        self.assertEqual(self.check(data, canonical_records=[canonical])["status"], "PASS")
        canonical["revision"] = 3
        self.assertIn("REFERENCE_REVISION", codes(self.check(data, canonical_records=[canonical])))

    def test_deep_authority_payload_remains_bounded_and_no_recursion_crash(self):
        record = stimulus()
        current = record
        for _ in range(1200):
            next_value = {}
            current["nested"] = next_value
            current = next_value
        result = self.check([record], require_eligibility=True)
        self.assertEqual(result["status"], "BLOCKED")

    def test_revision_specific_invalidation_does_not_spread_to_other_revision(self):
        source = stimulus("withdrawn")
        item_v1 = item()
        item_v2 = deepcopy(item())
        item_v2["revision"] = 2
        item_v2["sources"] = [{"binding": "shared", "ref": ref("stimulus", "st_other")}]
        other = stimulus()
        other["id"] = "st_other"
        answer_v2 = deepcopy(answer())
        answer_v2["revision"] = 2
        answer_v2["itemRef"]["revision"] = 2
        answer_v2["sourceBindings"] = item_v2["sources"]
        item_v2["answerSpecRef"]["revision"] = 2
        downstream = stimulus()
        downstream["id"] = "st_downstream"
        downstream["dependencies"] = [ref("foundation_item", "itm_test", 2)]
        result = self.check([source, other, item_v1, item_v2, answer(), answer_v2, downstream])
        self.assertEqual(result["status"], "FAIL")
        self.assertNotIn("st_downstream", result["affected"])

    def test_diagnostics_include_stage_and_safely_bounded_explanation(self):
        result = self.check([item()])
        self.assertEqual(result["status"], "FAIL")
        for diagnostic in result["diagnostics"]:
            self.assertTrue({"status", "stage", "code", "entity", "path",
                             "required", "message"}.issubset(diagnostic))
            self.assertLessEqual(len(diagnostic["message"]), 160)

    def test_diagnostic_truncation_is_explicit(self):
        records = []
        for n in range(10):
            candidate = deepcopy(item())
            candidate["id"] = f"itm_{n}"
            records.append(candidate)
        result = self.check(records, limit=2)
        self.assertEqual(len(result["diagnostics"]), 2)
        self.assertTrue(result["truncated"])

    def test_missing_batch_context_cannot_resolve_candidate(self):
        data = [stimulus(), item(), answer()]
        data[1]["dependencies"] = [{"scope": "candidate", "targetKind": "sns", "id": "c"}]
        candidate_record = {"candidateId": "c", "targetKind": "sns"}
        self.assertIn("CANDIDATE_SCOPE_INVALID",
                      codes(self.check(data, candidate_records=[candidate_record])))

    def test_caller_supplied_canonical_malformed_record_fails_closed(self):
        result = self.check([stimulus()], canonical_records=["invalid"])
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("CANONICAL_INVALID", codes(result))

    def test_invalid_records_and_limits_never_succeed(self):
        self.assertIn("SCHEMA_INVALID", codes(self.check([{"kind": "stimulus"}])))
        self.assertIn("INPUT_LIMIT", codes(self.check([stimulus(), item(), answer()], limit=0)))
        self.assertIn("INPUT_LIMIT", codes(self.check([stimulus()] * 10001)))

    def test_structured_chart_validates_every_series_without_image(self):
        source = stimulus()
        source["content"] = {"kind": "chart_facts", "categories": ["A", "B"],
                             "series": [{"label": "first", "values": [1, 2]},
                                        {"label": "second", "values": [3, 4]}]}
        self.assertEqual(self.check([source])["status"], "PASS")
        source["content"]["series"][1]["values"].pop()
        result = self.check([source])
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("STRUCTURED_CHART_SHAPE", codes(result))

    def test_structured_table_preserves_sparse_rows_and_rejects_ambiguous_keys(self):
        source = stimulus()
        source["content"] = {"kind": "table",
                             "columns": [{"key": "a"}, {"key": "b"}],
                             "rows": [{"cells": [{"columnKey": "b", "value": 1}]}]}
        self.assertEqual(self.check([source])["status"], "PASS")
        for field, change, code in (
            ("columns", {"key": "b"}, "STRUCTURED_TABLE_COLUMN_DUPLICATE"),
            ("cells", {"columnKey": "missing", "value": 1}, "STRUCTURED_TABLE_COLUMN_MISSING"),
            ("cells", {"columnKey": "b", "value": "again"}, "STRUCTURED_TABLE_CELL_DUPLICATE"),
        ):
            with self.subTest(code=code):
                invalid = deepcopy(source)
                facts = invalid["content"]
                (facts["columns"] if field == "columns" else facts["rows"][0]["cells"]).append(change)
                result = self.check([invalid])
                self.assertEqual(result["status"], "FAIL")
                self.assertIn(code, codes(result))

    def test_invalid_canonical_structured_source_invalidates_actual_consumers_once(self):
        source = stimulus()
        source["content"] = {"kind": "chart_facts", "categories": ["A", "B"],
                             "series": [{"label": "series", "values": [1]}]}
        unrelated = stimulus()
        unrelated["id"] = "st_unrelated"
        result = self.check([item(), answer(), unrelated], canonical_records=(source,))
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(set(result["affected"]), {"st_test", "itm_test", "ast_test"})
        self.assertEqual(sum(d["code"] == "STRUCTURED_CHART_SHAPE"
                             for d in result["diagnostics"]), 1)

    def assert_limit_invariance(self, records, status, affected, **kwargs):
        full = self.check(records, limit=256, **kwargs)
        self.assertEqual(full["status"], status, full)
        self.assertEqual(set(full["affected"]), set(affected), full)
        self.assertFalse(full["truncated"], full)
        for limit in (1, 2, 3, 16, 256):
            with self.subTest(limit=limit):
                result = self.check(records, limit=limit, **kwargs)
                self.assertEqual(set(result), {"status", "diagnostics", "affected",
                                               "publicationEligible", "truncated"})
                self.assertEqual(result["status"], status, result)
                self.assertEqual(result["affected"], full["affected"], result)
                self.assertFalse(result["publicationEligible"], result)
                self.assertEqual(len(result["diagnostics"]), min(limit, len(full["diagnostics"])))
                self.assertEqual(result["truncated"], len(full["diagnostics"]) > limit)
                self.assertEqual(result, self.check(records, limit=limit, **kwargs))
        return full

    def test_diagnostic_limit_mixed_precedence_and_dependency_invariance(self):
        source = stimulus()
        source["content"] = {"kind": "chart_facts", "categories": ["A", "B"],
                             "series": [{"label": "series", "values": [1]}]}
        unrelated = stimulus()
        unrelated["id"] = "st_unrelated"
        for records, first_status in (
            ([item(), source, answer(), unrelated], "BLOCKED"),
            ([source, item(), answer(), unrelated], "FAIL"),
        ):
            with self.subTest(first_status=first_status):
                kwargs = {"trusted_foundation_authorities": ()}
                result = self.assert_limit_invariance(
                    records, "FAIL", {"st_test", "itm_test", "ast_test"}, **kwargs)
                self.assertIn("STRUCTURED_CHART_SHAPE", codes(result))
                self.assertIn("PRODUCT_RECIPE_AUTHORITY_UNVERIFIED", codes(result))
                self.assertEqual(self.check(records, limit=1, **kwargs)
                                 ["diagnostics"][0]["status"], first_status)

    def test_diagnostic_limit_pass_blocked_and_fail_only(self):
        records = [stimulus(), item(), answer()]
        self.assert_limit_invariance(records, "PASS", set())
        self.assert_limit_invariance(records, "BLOCKED", set(), require_eligibility=True)
        for n in (1, 3):
            invalid = []
            for i in range(n):
                source = stimulus()
                source["id"] = f"st_invalid_{i}"
                source["dependencies"] = [ref("stimulus", "st_absent")]
                invalid.append(source)
            full = self.assert_limit_invariance(
                invalid, "FAIL", {r["id"] for r in invalid})
            self.assertEqual(len(full["diagnostics"]), n)

    def test_diagnostic_limit_schema_preflight_keeps_structural_fail_closed(self):
        records = [stimulus(), stimulus()]
        for n, record in enumerate(records):
            record["id"] = f"st_schema_{n}"
            del record["schemaVersion"]
        self.assert_limit_invariance(records, "FAIL", {"st_schema_0", "st_schema_1"})
        self.assertEqual(self.check(records, limit=1)["diagnostics"][0]["code"],
                         "SCHEMA_INVALID")

    def test_invalid_diagnostic_limits_fail_closed(self):
        for limit in (0, -1, 4097, True, False, 1.0, "1", None):
            with self.subTest(limit=limit):
                result = self.check([stimulus()], limit=limit)
                self.assertEqual(result["status"], "FAIL")
                self.assertEqual(codes(result), {"INPUT_LIMIT"})
                self.assertFalse(result["publicationEligible"])


if __name__ == "__main__":
    unittest.main()
