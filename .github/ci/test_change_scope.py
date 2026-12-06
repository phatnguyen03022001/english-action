"""Conservative scope and evidence-input tests with synthetic Git trees."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))


class ChangeScopeTests(unittest.TestCase):
    def module(self):
        try:
            import change_scope
        except ImportError:
            self.fail("Change-aware scope calculation is missing")
        return change_scope

    def test_exact_baseline_delta_includes_deletions_renames_and_mixed_changes(self):
        scope = self.module()
        regular = ("100644", "blob", "a" * 40)
        modified = ("100644", "blob", "b" * 40)
        before = {"data/candidates/old.json": regular, "schemas/v2/entity.json": regular}
        after = {"data/candidates/new.json": regular, "schemas/v2/entity.json": modified}
        self.assertEqual(scope.changed_paths(before, after), set(before) | set(after))
        self.assertIsNone(scope.lexical_addition(before, after))

    def test_only_one_new_regular_candidate_can_be_considered_for_bounded_validation(self):
        scope = self.module()
        regular = ("100644", "blob", "a" * 40)
        before = {"data/state/candidates-state.json": regular}
        after = {**before, "data/candidates/test-only.json": regular}
        self.assertEqual(scope.lexical_addition(before, after), "data/candidates/test-only.json")
        self.assertIsNone(scope.lexical_addition(before, {**after, "docs/unknown.md": regular}))
        self.assertIsNone(scope.lexical_addition(before, {**before,
                          "data/candidates/link.json": ("120000", "blob", "b" * 40)}))

    def test_product_authority_not_classified_by_markdown_extension(self):
        scope = self.module()
        regular = ("100644", "blob", "a" * 40)
        modified = ("100644", "blob", "b" * 40)
        before = {"README.md": regular, "knowledge/product/decisions.md": regular}
        self.assertEqual(scope.product_authority(before),
                         scope.product_authority({**before, "README.md": modified}))
        self.assertNotEqual(scope.product_authority(before),
                            scope.product_authority({**before, "knowledge/product/decisions.md": modified}))

    def test_public_scope_is_conservative(self):
        scope = self.module()
        self.assertEqual(scope.public_scope({"README.md"}), "documentation")
        self.assertEqual(scope.public_scope({".github/ci/central_ci.py"}), "ci")
        self.assertEqual(scope.public_scope({"english_action/english/spec_validate.py",
                                            "tests/test_spec_validate.py"}), "spec")
        for paths in ({"english_action/content/ledger.py"}, {"unknown.md"}, {"QUALITY_ENGINE.md"},
                      {"README.md", ".github/ci/central_ci.py", "english_action/content/ledger.py"}):
            self.assertEqual(scope.public_scope(paths), "full")
