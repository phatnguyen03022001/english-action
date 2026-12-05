"""Offline Foundation semantics; only caller-verified product metadata is trusted.

These immutable descriptors are validation inputs, not persisted records,
authentication tokens, or a second product catalog. The caller must independently
verify source origin and revision and review applicability before constructing them.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping
import re


Operation = tuple[str, str]


@dataclass(frozen=True)
class RecipeContract:
    primary: str
    branches: frozenset[str]
    operation_digest: str
    source_modes: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "branches", frozenset(self.branches))
        object.__setattr__(self, "source_modes", frozenset(self.source_modes))


@dataclass(frozen=True)
class ObjectiveContract:
    competency: str
    supported: frozenset[Operation] = frozenset()
    incompatible: frozenset[Operation] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "supported", frozenset(self.supported))
        object.__setattr__(self, "incompatible", frozenset(self.incompatible))


@dataclass(frozen=True)
class FoundationAuthority:
    source_commit: str
    recipe_path: str
    objective_path: str
    recipes: Mapping[str, RecipeContract]
    objectives: Mapping[str, ObjectiveContract]

    def __post_init__(self) -> None:
        object.__setattr__(self, "recipes", MappingProxyType(dict(self.recipes)))
        object.__setattr__(self, "objectives", MappingProxyType(dict(self.objectives)))


def _valid(authority: FoundationAuthority) -> bool:
    """Reject malformed trusted-input shapes without treating them as proof."""
    if (not isinstance(authority.recipe_path, str) or not authority.recipe_path
            or not isinstance(authority.objective_path, str) or not authority.objective_path
            or not authority.recipes):
        return False
    for code, recipe in authority.recipes.items():
        if (not isinstance(code, str) or not isinstance(recipe, RecipeContract)
                or not isinstance(recipe.primary, str) or not recipe.primary
                or not recipe.branches
                or not all(isinstance(branch, str) and branch for branch in recipe.branches)
                or not recipe.source_modes <= {"text", "audio", "image", "structured_text"}
                or not isinstance(recipe.operation_digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", recipe.operation_digest)):
            return False
    for locator, objective in authority.objectives.items():
        if (not isinstance(locator, str) or not isinstance(objective, ObjectiveContract)
                or not isinstance(objective.competency, str) or not objective.competency):
            return False
        for operation in objective.supported | objective.incompatible:
            if (not isinstance(operation, tuple) or len(operation) != 2
                    or not all(isinstance(value, str) for value in operation)
                    or operation[0] not in authority.recipes
                    or operation[1] not in authority.recipes[operation[0]].branches):
                return False
    return True


def index_foundation_authorities(authorities) -> dict[str, FoundationAuthority | None]:
    """Conflicting descriptions for one revision are never last-writer-wins."""
    result: dict[str, FoundationAuthority | None] = {}
    if not isinstance(authorities, (tuple, list)):
        return result
    for authority in authorities:
        if not isinstance(authority, FoundationAuthority):
            continue
        revision = authority.source_commit
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
            continue
        if not _valid(authority) or (revision in result and result[revision] != authority):
            result[revision] = None
        else:
            result[revision] = authority
    return result


def check_foundation(record: dict, state) -> None:
    """Resolve each objective at its own revision; absence of evidence is not a violation."""
    recipe = record.get("recipeCode")
    primary = record.get("primaryCompetency")
    branch = record.get("response", {}).get("interactionKind")
    operation = (recipe, branch)
    refs = record.get("objectiveRefs", ())
    if not refs:
        state.add("PRODUCT_OBJECTIVE_AUTHORITY_UNVERIFIED", record, "objectiveRefs",
                  blocked=True)
        return

    resolved = []
    for n, objective in enumerate(refs):
        path = f"objectiveRefs/{n}"
        ref = objective.get("productRef", {})
        revision = ref.get("sourceCommit")
        if revision in state.foundation_authorities and state.foundation_authorities[revision] is None:
            state.add("PRODUCT_RECIPE_AUTHORITY_CONFLICT", record, path, blocked=True)
            continue
        authority = state.foundation_authorities.get(revision)
        if (authority is None or ref.get("owner") != "english"
                or ref.get("sourcePath") != authority.objective_path):
            state.add("PRODUCT_RECIPE_AUTHORITY_UNVERIFIED", record, path, blocked=True)
            continue
        resolved.append((path, objective, authority))

    # DATA-03 has no independent recipe revision field. Every applicable objective
    # revision must resolve the same recipe contract; do not select the latest.
    contracts = {(authority.recipe_path, authority.recipes.get(recipe))
                 for _, _, authority in resolved}
    if len(contracts) > 1:
        state.add("PRODUCT_RECIPE_AUTHORITY_CONFLICT", record, "recipeCode", blocked=True)
        return
    if not resolved:
        return
    _, contract = next(iter(contracts))
    if contract is None:
        state.add("PRODUCT_RECIPE_UNKNOWN", record, "recipeCode")
        return
    if contract.primary != primary:
        state.add("PRODUCT_RECIPE_COMPETENCY_MISMATCH", record, "primaryCompetency")
    if branch not in contract.branches:
        state.add("PRODUCT_RECIPE_RESPONSE_MISMATCH", record, "response/interactionKind")

    for path, objective, authority in resolved:
        target = authority.objectives.get(objective["productRef"].get("locator"))
        if target is None:
            state.add("PRODUCT_OBJECTIVE_AUTHORITY_UNVERIFIED", record, path, blocked=True)
            continue
        if target.competency != objective.get("competency"):
            state.add("PRODUCT_OBJECTIVE_COMPETENCY_MISMATCH", record, path + "/competency")
        if operation in target.supported and operation in target.incompatible:
            state.add("PRODUCT_OBJECTIVE_OPERATION_UNVERIFIED", record, path, blocked=True)
        elif operation in target.incompatible:
            state.add("PRODUCT_OBJECTIVE_OPERATION_MISMATCH", record, path)
        elif operation not in target.supported:
            state.add("PRODUCT_OBJECTIVE_OPERATION_UNVERIFIED", record, path, blocked=True)
