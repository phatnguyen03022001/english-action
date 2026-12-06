"""Offline Foundation semantics; only caller-verified product metadata is trusted.

These immutable descriptors are validation inputs, not persisted records,
authentication tokens, or a second product catalog. The caller must independently
verify source origin and revision and review applicability before constructing them.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha1, sha256
import json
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



@dataclass(frozen=True)
class CurriculumTargets:
    """Immutable independently bound planning input, not production authorization."""
    product_revision: str
    factory_revision: str
    plan_sha256: str
    authority: FoundationAuthority
    _plan_bytes: bytes
    adopted_product_revision: str | None = None
    adoption_factory_revision: str | None = None
    adoption_sha256: str | None = None

    @property
    def closure(self) -> dict:
        # Do not expose mutable target state that could drift after binding.
        return json.loads(self._plan_bytes)["targetSelection"]["curriculumClosure"]


_CURRICULUM_DOCUMENTS = frozenset({
    "knowledge/product/content-bank-coverage.md",
    "knowledge/product/target-language-policy.md",
})
_ADOPTED_CURRICULUM_DOCUMENTS = frozenset({
    "knowledge/product/decisions.md",
    "knowledge/product/content-bank-coverage.md",
    "knowledge/product/target-language-policy.md",
    "knowledge/features/learning/practice-methods/spec.md",
    "knowledge/features/learning/practice-methods/feedback-and-progression/spec.md",
})
_REQUIRED_TRANSFER_OBJECTIVES = frozenset({"B2/N1", "C1/N1", "C2/K3", "C2/T2"})
_FOCUS_SCOPES = {"PRIMARY": "", "SUPPORT": " [support]", "OPTIONAL_VISUAL": " [visual]",
                 "SPOKEN_ONLY": " [speech]", "EXTENDED_ONLY": " [extended]"}


def _curriculum_require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _unique_json_object(pairs):
    value = dict(pairs)
    _curriculum_require(len(value) == len(pairs), "CURRICULUM_DUPLICATE_JSON_KEY")
    return value


def _extract_2g1_rows(product_text: str) -> dict[tuple[str, str], str]:
    table = product_text.split("### 2G.1 Coverage focuses and applicable branches", 1)[1].split("### 2G.2", 1)[0]
    rows = {}
    for line in table.splitlines():
        if not re.match(r"^\| [ABC][12]/", line):
            continue
        cells = [x.strip() for x in line.strip("|").split("|")]
        _curriculum_require(len(cells) == 4 and tuple(cells[:2]) not in rows,
                            "CURRICULUM_PRODUCT_ROW_MISMATCH")
        rows[tuple(cells[:2])] = line
    return rows


def _verify_adopted_curriculum(
    adoption_bytes: bytes, *, adopted_product_revision: str | None,
    adoption_factory_revision: str | None, expected_adoption_sha256: str | None,
    adopted_product_documents: Mapping[str, bytes] | None,
    product_revision: str, factory_revision: str, expected_plan_sha256: str,
    authority: FoundationAuthority, canonical_rows: dict[tuple[str, str], str],
) -> None:
    require = _curriculum_require
    require(isinstance(adoption_bytes, bytes)
            and isinstance(expected_adoption_sha256, str)
            and sha256(adoption_bytes).hexdigest() == expected_adoption_sha256,
            "CURRICULUM_ADOPTION_DIGEST_MISMATCH")
    require(all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v)
                for v in (adopted_product_revision, adoption_factory_revision)),
            "CURRICULUM_ADOPTION_REVISION_INVALID")
    try:
        adoption = json.loads(adoption_bytes, object_pairs_hook=_unique_json_object)
        require(adoption.get("task") == "FOUNDATION-44-PRODUCTION-DEMAND-RECONCILIATION"
                and adoption.get("decision") == "FOUNDATION_44_R02_ADOPTED_SR_MC_RECONCILED"
                and adoption.get("ownerDisposition") == "OWNER_ADOPTED",
                "CURRICULUM_ADOPTION_UNSUPPORTED")
        hist = adoption["historicalBaseline"]
        require(hist["productCommit"] == product_revision
                and hist["objectiveAuthorityCommit"] == authority.source_commit
                and hist["factoryCommit"] == factory_revision
                and hist["planSHA256"] == expected_plan_sha256,
                "CURRICULUM_ADOPTION_BASELINE_MISMATCH")
        adopted = adoption["adoptedAuthority"]
        require(adopted["productCommit"] == adopted_product_revision
                and adopted["objectiveAuthorityCommit"] == authority.source_commit,
                "CURRICULUM_ADOPTED_PRODUCT_MISMATCH")
        require(isinstance(adopted_product_documents, Mapping)
                and set(adopted_product_documents) == _ADOPTED_CURRICULUM_DOCUMENTS
                and set(adopted["documentBindings"]) == _ADOPTED_CURRICULUM_DOCUMENTS,
                "CURRICULUM_ADOPTED_DOCUMENT_MISMATCH")
        for path in sorted(_ADOPTED_CURRICULUM_DOCUMENTS):
            raw = adopted_product_documents[path]
            require(isinstance(raw, bytes), "CURRICULUM_ADOPTED_DOCUMENT_MISMATCH")
            blob = sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
            require(adopted["documentBindings"][path] == {
                "blob": blob, "sha256": sha256(raw).hexdigest()},
                "CURRICULUM_ADOPTED_DOCUMENT_MISMATCH")
        adopted_coverage = adopted_product_documents["knowledge/product/content-bank-coverage.md"].decode("utf-8")
        require(_extract_2g1_rows(adopted_coverage) == canonical_rows,
                "CURRICULUM_ADOPTED_ROW_MISMATCH")
        decisions_text = adopted_product_documents["knowledge/product/decisions.md"].decode("utf-8")
        target_lang_text = adopted_product_documents["knowledge/product/target-language-policy.md"].decode("utf-8")
        require("### FOUNDATION-44 R02 adoption and production demand reconciliation" in decisions_text
                and "**OWNER_ADOPTED" in decisions_text
                and "**OWNER_ADOPTED (2026-12-06)" in adopted_coverage
                and "**Status: OWNER_ADOPTED (2026-12-06)" in target_lang_text,
                "CURRICULUM_ADOPTION_STATUS_UNVERIFIED")
        policy = adoption["policyReconciliation"]
        require(set(policy["approvedPolicies"]) == {"SR-01", "SR-02", "MC-01", "MC-02", "MC-03", "MC-04"}
                and policy["a2fMinimumFamiliesPerRequiredComponent"] == 2
                and set(policy["requiredTransferObjectives"]) == _REQUIRED_TRANSFER_OBJECTIVES
                and policy["separatelyReportedTransferObjectiveCount"] == 53
                and policy["delayedRetentionPolicy"] == "SEPARATELY_REPORTED_ALL_57"
                and policy["exploratoryRetentionWindowDays"] == [7, 14]
                and policy["exploratoryWindowIsProductionRequirement"] is False
                and policy["srAdmissibleRecipeBranch"] == "N1-01:short_text:full_recall"
                and policy["srInitialNewUnitsPerDay"] == 5
                and policy["srMultipliesInventoryDemand"] is False,
                "CURRICULUM_POLICY_RECONCILIATION_MISMATCH")
        require(adoption["locks"] == {
                "attainmentActivated": False, "productionAuthorized": False,
                "publicationEligible": False, "gate3Authorized": False,
                "runtimeAiAssessment": "OFF"},
                "CURRICULUM_LOCKS_INVALID")
    except (KeyError, TypeError, AttributeError, IndexError, UnicodeDecodeError) as exc:
        raise ValueError("CURRICULUM_ADOPTION_INVALID") from exc


def bind_curriculum_targets(plan_bytes: bytes, *, authority: FoundationAuthority,
                            product_revision: str, factory_revision: str,
                            expected_plan_sha256: str, product_documents: Mapping[str, bytes],
                            adoption_bytes: bytes | None = None,
                            adopted_product_revision: str | None = None,
                            adoption_factory_revision: str | None = None,
                            expected_adoption_sha256: str | None = None,
                            adopted_product_documents: Mapping[str, bytes] | None = None) -> CurriculumTargets:
    """Bind an R02 projection to independently authenticated source bytes.

    The caller must independently authenticate both repositories, commits and
    the expected Factory artifact digest. Never derive those trust inputs from
    the submitted plan. The Product table and full documents are verified
    here, not merely a projection's self-reported row digest.
    """
    require = _curriculum_require
    require(isinstance(plan_bytes, bytes) and
            sha256(plan_bytes).hexdigest() == expected_plan_sha256,
            "CURRICULUM_PLAN_DIGEST_MISMATCH")
    require(all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v)
                for v in (product_revision, factory_revision)), "CURRICULUM_REVISION_INVALID")
    require(index_foundation_authorities((authority,)).get(authority.source_commit) == authority,
            "CURRICULUM_OBJECTIVE_AUTHORITY_UNVERIFIED")
    try:
        plan = json.loads(plan_bytes, object_pairs_hook=_unique_json_object)
        closure = plan["targetSelection"]["curriculumClosure"]
        require(closure.get("task") == "FOUNDATION-44-TASK-05-R02",
                "CURRICULUM_REVISION_UNSUPPORTED")
        source = closure["sourceAuthority"]
        require(source["productCommit"] == product_revision
                and source["objectiveAuthorityCommit"] == authority.source_commit,
                "CURRICULUM_PRODUCT_REVISION_MISMATCH")
        require(set(product_documents) == _CURRICULUM_DOCUMENTS
                and set(source["documentBindings"]) == _CURRICULUM_DOCUMENTS,
                "CURRICULUM_PRODUCT_DOCUMENT_MISMATCH")
        for path in sorted(_CURRICULUM_DOCUMENTS):
            raw = product_documents[path]
            require(isinstance(raw, bytes), "CURRICULUM_PRODUCT_DOCUMENT_MISMATCH")
            blob = sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
            require(source["documentBindings"][path] == {
                "blob": blob, "sha256": sha256(raw).hexdigest()},
                "CURRICULUM_PRODUCT_DOCUMENT_MISMATCH")

        positive = {(o, r, b) for o, spec in authority.objectives.items()
                    for r, b in spec.supported - spec.incompatible}
        pairs = {(o, r) for o, r, _ in positive}
        catalog = {(r, b) for r, spec in authority.recipes.items() for b in spec.branches}
        pair_rows = {(x["objective"], x["recipe"]): x for x in closure["recipeObjectiveDispositions"]}
        branches = {(x["objective"], x["recipe"], x["branch"]): x
                    for x in closure["positiveBranchObjectiveDispositions"]}
        blocked = {(x["recipe"], x["branch"]) for x in closure["blockedCatalogBranches"]}
        require(set(pair_rows) == pairs and len(pair_rows) == len(closure["recipeObjectiveDispositions"])
                and set(branches) == positive and len(branches) == len(closure["positiveBranchObjectiveDispositions"])
                and blocked == catalog - {(r, b) for _, r, b in positive}
                and len(blocked) == len(closure["blockedCatalogBranches"])
                and set(closure["recipeCriteria"]) == set(authority.recipes),
                "CURRICULUM_CATALOG_MISMATCH")

        path = "knowledge/product/content-bank-coverage.md"
        product = product_documents[path].decode("utf-8")
        canonical_rows = _extract_2g1_rows(product)
        require(set(canonical_rows) == pairs, "CURRICULUM_PRODUCT_ROW_MISMATCH")
        seen_groups = set()
        for (objective, recipe), row in pair_rows.items():
            supported = {b for o, r, b in positive if (o, r) == (objective, recipe)}
            recommended = row["recommendedBranches"]
            require(set(row["supportedBranches"]) == supported
                    and bool(recommended) and len(set(recommended)) == len(recommended)
                    and set(recommended) <= supported
                    and row["disposition"] == "RECOMMENDED_CONDITIONAL_TARGET",
                    "CURRICULUM_BRANCH_DISPOSITION_MISMATCH")
            groups = {g["targetRef"]: g for g in row["targetGroups"]}
            require(bool(groups) and len(groups) == len(row["targetGroups"]) == row["targetGroupCount"]
                    and not seen_groups.intersection(groups), "CURRICULUM_GROUP_IDENTITY_MISMATCH")
            seen_groups.update(groups)
            focuses = []
            for n, (ref, group) in enumerate(groups.items(), 1):
                require(ref == f"{objective}:{recipe}:g{n:02d}"
                        and group["knowledgeType"] in closure["knowledgeTypeCriteria"]
                        and group["scope"] in _FOCUS_SCOPES
                        and group["membershipCriteriaRef"] == group["knowledgeType"]
                        and isinstance(group["focus"], str) and group["focus"].strip(),
                        "CURRICULUM_GROUP_IDENTITY_MISMATCH")
                focuses.append(group["knowledgeType"] + _FOCUS_SCOPES[group["scope"]] + ": " + group["focus"])
            paths = []
            for branch in recommended:
                spec = branches[objective, recipe, branch]["targetSpecification"]
                paths.append("/".join((branch, spec["mode"], spec["defaultSourceMode"])))
            line = "| " + " | ".join((objective, recipe, ", ".join(paths), "; ".join(focuses))) + " |"
            binding = row["targetAuthority"]
            require(line == canonical_rows[objective, recipe]
                    and binding["rowSha256"] == sha256(line.encode("utf-8")).hexdigest()
                    and binding["sourceCommit"] == product_revision and binding["sourcePath"] == path
                    and binding["objective"] == objective and binding["recipe"] == recipe,
                    "CURRICULUM_PRODUCT_ROW_MISMATCH")
            for branch in supported:
                entry = branches[objective, recipe, branch]
                spec = entry["targetSpecification"]
                selected = branch in recommended
                mode = spec["mode"]
                expected = ("RECOMMENDED_CONDITIONAL_TARGET" if selected else
                            "COMPATIBLE_ASSISTED_ALTERNATIVE_CONDITIONAL" if mode == "assisted" else
                            "CONDITIONAL_ALTERNATIVE_TARGET")
                require(spec["recommended"] is selected and entry["disposition"] == expected
                        and spec["authorityRowRef"] == f"{objective}:{recipe}"
                        and mode in {"closed", "self_review", "assisted"}
                        and (mode != "assisted" or (not selected and (recipe, branch) == ("N1-01", "fill_blank")))
                        and (mode != "closed" or branch not in {"speech_response", "extended_text"}),
                        "CURRICULUM_BRANCH_DISPOSITION_MISMATCH")
                applicable = {ref for ref, g in groups.items()
                              if g["scope"] != "OPTIONAL_VISUAL"
                              and (g["scope"] != "SPOKEN_ONLY" or branch == "speech_response")
                              and (g["scope"] != "EXTENDED_ONLY" or branch == "extended_text")}
                support = {ref for ref in applicable if groups[ref]["scope"] == "SUPPORT"}
                primary = applicable - support if mode != "assisted" else set()
                representative = {ref for ref in primary if groups[ref]["knowledgeType"] in
                                  {"lexical", "semantic", "collocation"}} if mode == "closed" else set()
                require(set(spec["instructionalGroupRefs"]) == applicable
                        and set(spec["supportGroupRefs"]) == support
                        and set(spec["primaryGroupRefs"]) == primary
                        and set(spec["unselectedConditionalGroupRefs"]) == set(groups) - applicable
                        and set(spec["representativeIndependentGroupRefs"]) == representative
                        and set(spec["requiredIndependentDistinctionRefs"]) ==
                            (primary - representative if mode == "closed" else set())
                        and set(spec["selfReviewGroupRefs"]) == (primary if mode == "self_review" else set())
                        and set(spec["assistedReuseGroupRefs"]) == (applicable if mode == "assisted" else set()),
                        "CURRICULUM_GROUP_SCOPE_MISMATCH")
                require(spec["defaultSourceMode"] in spec["sourceModes"]
                        and all(set(v.split("+")) <= authority.recipes[recipe].source_modes
                                for v in spec["sourceModes"]),
                        "CURRICULUM_SOURCE_MODE_MISMATCH")
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("CURRICULUM_PROJECTION_INVALID") from exc
    if adoption_bytes is None:
        require(all(v is None for v in (adopted_product_revision, adoption_factory_revision,
                                        expected_adoption_sha256, adopted_product_documents)),
                "CURRICULUM_ADOPTION_INPUT_INVALID")
        return CurriculumTargets(product_revision, factory_revision, expected_plan_sha256,
                                 authority, plan_bytes)
    _verify_adopted_curriculum(
        adoption_bytes,
        adopted_product_revision=adopted_product_revision,
        adoption_factory_revision=adoption_factory_revision,
        expected_adoption_sha256=expected_adoption_sha256,
        adopted_product_documents=adopted_product_documents,
        product_revision=product_revision,
        factory_revision=factory_revision,
        expected_plan_sha256=expected_plan_sha256,
        authority=authority,
        canonical_rows=canonical_rows,
    )
    return CurriculumTargets(
        product_revision, factory_revision, expected_plan_sha256, authority, plan_bytes,
        adopted_product_revision=adopted_product_revision,
        adoption_factory_revision=adoption_factory_revision,
        adoption_sha256=expected_adoption_sha256,
    )
