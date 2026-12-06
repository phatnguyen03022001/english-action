"""TEST_ONLY actual Engine execution for the CI content-transition boundary."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / ".github/ci"), str(ROOT / "tests")]
from test_quality import synth_schemas, candidate
from english_action.content.contracts import SchemaDirectory
from english_action.content.ledger import blank_state, prepare_batch, revise_candidates


class ContentTransitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        synth_schemas(root)
        self.schemas = SchemaDirectory(root)
        self.before = blank_state()
        self.batch = candidate("synthetic-test-only", batch="test-only-new")
        self.batch["records"][0]["sourceItemKey"] = "TEST_ONLY:1"

    def verify(self, before, after, batches):
        try:
            from content_transition import verify_transition
        except ImportError:
            self.fail("Content transition verification is not implemented")
        return verify_transition(before, after, batches, self.schemas)

    def test_real_unapplied_batch_validates_without_mutating_state(self):
        before = deepcopy(self.before)
        self.assertEqual(self.verify(self.before, self.before, [self.batch]), "PASS")
        self.assertEqual(self.before, before)

    def test_applied_batch_and_draft_revision_reconstruct_exact_state(self):
        grown, result = prepare_batch(self.batch, self.before, self.schemas)
        self.assertEqual(result["status"], "prepared")
        revised, result = revise_candidates(grown, {
            "revisionId": "test-only-revision",
            "changes": [{"canonicalId": grown["records"][0]["_id"],
                         "expectedRevision": 1, "set": {"usageNote": "TEST_ONLY"}}],
        }, self.schemas)
        self.assertEqual(result["status"], "revised")
        self.assertEqual(self.verify(self.before, revised, [self.batch]), "PASS")
        self.assertEqual(self.verify(grown, revised, []), "PASS")

    def test_invalid_duplicate_and_broken_reference_are_rejected(self):
        duplicate = deepcopy(self.batch)
        duplicate["records"] *= 2
        bad = deepcopy(self.batch)
        bad["records"].append({"candidateId": "sense", "type": "sns", "entity": {
            "entryId": "candidate:missing", "definition": "TEST_ONLY",
            "lifecycleStatus": "active", "editorialStatus": "draft"}})
        for batch in (duplicate, bad):
            with self.subTest(batch=batch["batchId"]):
                self.assertEqual(self.verify(self.before, self.before, [batch]), "FAIL")

    def test_history_rewrite_or_unrecorded_mutation_is_rejected(self):
        grown, result = prepare_batch(self.batch, self.before, self.schemas)
        self.assertEqual(result["status"], "prepared")
        for mutate in (
            lambda state: state["history"].clear(),
            lambda state: state["records"][0].update(usageNote="unrecorded"),
            lambda state: state["records"].append(deepcopy(state["records"][0])),
            lambda state: state["mappings"].clear(),
        ):
            altered = deepcopy(grown)
            mutate(altered)
            self.assertEqual(self.verify(grown, altered, []), "FAIL")

    def test_accumulated_batches_are_validated_together(self):
        second = deepcopy(self.batch)
        second["batchId"] = "test-only-next"
        second["records"][0]["entity"]["lemma"] = "different"
        self.assertEqual(self.verify(self.before, self.before, [self.batch, second]), "FAIL")


if __name__ == "__main__":
    unittest.main()
