"""Small allowlists over immutable source trees, never caller labels."""
import hashlib
import json
import re

# Root navigation and the historical process audit are checked by the Product
# spec validator, but are not Factory's executable Product authority inputs.
PRODUCT_DOCUMENTATION = frozenset({"README.md", "docs/history/what-why-audit.md"})
PUBLIC_DOCUMENTATION = frozenset({"README.md"})
SPEC_DOMAIN = frozenset({
    "english_action/english/spec_validate.py",
    "tests/test_spec_validate.py",
    "tests/fixtures/spec-validation/docs/product/capabilities.md",
    "tests/fixtures/spec-validation/docs/reference.md",
    "tests/fixtures/spec-validation/specs/001-synthetic-flow/spec.md",
})


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def changed_paths(before, after):
    return {path for path in before.keys() | after.keys()
            if before.get(path) != after.get(path)}


def lexical_addition(before, after):
    """A candidate path is only a possible scoped route, not a validity proof."""
    changed = changed_paths(before, after)
    if len(changed) != 1:
        return None
    path = next(iter(changed))
    if (path not in before and re.fullmatch(r"data/candidates/[A-Za-z0-9][A-Za-z0-9._-]*\.json", path)
            and after[path][:2] == ("100644", "blob")):
        return path
    return None


def product_authority(tree):
    return digest({path: entry for path, entry in tree.items()
                   if path not in PRODUCT_DOCUMENTATION})


def public_scope(paths):
    paths = set(paths)
    if paths and paths <= PUBLIC_DOCUMENTATION:
        return "documentation"
    if paths and all(path.startswith((".github/ci/", ".github/workflows/")) for path in paths):
        return "ci"
    if paths and paths <= SPEC_DOMAIN:
        return "spec"
    return "full"
