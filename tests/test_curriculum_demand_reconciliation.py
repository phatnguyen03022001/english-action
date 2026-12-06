"""Synthetic curriculum demand reconciliation checks; never real content or attainment."""
from collections import Counter
from copy import deepcopy
from hashlib import sha1, sha256
import json
from math import ceil
import unittest

from english_action.content import eligibility, foundation_authority, foundation_text
from english_action.content.foundation_authority import (
    FoundationAuthority, ObjectiveContract, RecipeContract, bind_curriculum_targets,
)
from english_action.content.ledger import blank_state
from english_action.content.spawn import _hash

from test_shared_foundation_eligibility import evidence, finding


def _blob_and_sha(raw: bytes) -> dict:
    return {
        "blob": sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest(),
        "sha256": sha256(raw).hexdigest(),
    }


def _build_synthetic_curriculum():
    obj_rev = "1" * 40
    prod_rev = "2" * 40
    fact_rev = "3" * 40
    adopted_prod = "4" * 40
    adopted_fact = "5" * 40
    digest = "a" * 64
    recipes = {
        "N2-06": RecipeContract("N2", frozenset({"fill_blank"}), digest, frozenset({"text"})),
        "N1-01": RecipeContract("N1", frozenset({"short_text"}), digest, frozenset({"text"})),
        "K3-29": RecipeContract("K3", frozenset({"speech_response"}), digest, frozenset({"text"})),
    }
    objectives = {
        "A1/N2": ObjectiveContract("N2", frozenset({("N2-06", "fill_blank")})),
        "B2/N1": ObjectiveContract("N1", frozenset({("N1-01", "short_text")})),
        "C2/K3": ObjectiveContract("K3", frozenset({("K3-29", "speech_response")})),
    }
    authority = FoundationAuthority(
        obj_rev,
        "knowledge/features/learning/practice-methods/recipe-catalog/spec.md",
        "knowledge/features/learning/practice-methods/feedback-and-progression/spec.md",
        recipes,
        objectives,
    )
    rows_spec = [
        ("A1/N2", "N2-06", "fill_blank", "closed", "text", [
            ("grammatical", "PRIMARY", "be singular"),
            ("grammatical", "PRIMARY", "be plural"),
            ("orthographic", "SUPPORT", "sentence punctuation"),
        ]),
        ("B2/N1", "N1-01", "short_text", "closed", "text", [
            ("lexical", "PRIMARY", "recommendation vocabulary"),
            ("orthographic", "SUPPORT", "exact form"),
        ]),
        ("C2/K3", "K3-29", "speech_response", "self_review", "text", [
            ("pragmatic", "PRIMARY", "mixed audience framing"),
        ]),
    ]

    def make_pool(obj, recipe, branch, role, primary, mode):
        count = max(4 if role == "independent" else 6, len(primary))
        cap = 1 if role == "independent" else 2
        res = ceil(count / 0.9) - count
        base_slots = [{"focusRef": primary[i % len(primary)], "sourceMode": mode} for i in range(count)]
        res_slots = [{"focusRef": primary[i % len(primary)], "sourceMode": mode} for i in range(res)]
        return {
            "pool": f"{obj}:{recipe}:{branch}:{role}",
            "role": role,
            "opportunities": count * cap,
            "opportunitiesPerFamily": cap,
            "targetFamilies": count,
            "reserveFamilies": res,
            "targetWithReserve": count + res,
            "eligibleFamilyIds": [],
            "reusedFamilyIds": [],
            "missingFamilies": count,
            "missingWithReserve": count + res,
            "baseSlots": base_slots,
            "reserveSlots": res_slots,
        }

    pair_rows, pos_branches, table_lines = [], [], []
    all_counts = Counter()
    dims = {k: {} for k in ("byLevel", "byCompetency", "byRecipe", "byObjective", "byBranch", "byCohort", "byRole")}
    for cohort_idx, (obj, recipe, branch, mode, src_mode, focus_specs) in enumerate(rows_spec, 1):
        cohort = f"{cohort_idx:02d}"
        groups = []
        focus_texts = []
        scope_sfx = {"PRIMARY": "", "SUPPORT": " [support]"}
        for n, (ktype, scope, text) in enumerate(focus_specs, 1):
            ref = f"{obj}:{recipe}:g{n:02d}"
            groups.append({
                "targetRef": ref, "knowledgeType": ktype, "scope": scope,
                "membershipCriteriaRef": ktype, "focus": text,
                "modalityRequirements": {"text": "REQUIRED", "audio": "NOT_APPLICABLE", "image": "NOT_APPLICABLE"},
            })
            focus_texts.append(f"{ktype}{scope_sfx[scope]}: {text}")
        applicable = [g["targetRef"] for g in groups]
        support = [g["targetRef"] for g in groups if g["scope"] == "SUPPORT"]
        primary = [g["targetRef"] for g in groups if g["scope"] == "PRIMARY"]
        rep = [g["targetRef"] for g in groups if g["scope"] == "PRIMARY" and mode == "closed"
               and g["knowledgeType"] in {"lexical", "semantic", "collocation"}]
        req_ind = [r for r in primary if r not in rep] if mode == "closed" else []
        role_pools = (
            [make_pool(obj, recipe, branch, "practice", primary, src_mode),
             make_pool(obj, recipe, branch, "independent", primary, src_mode)]
            if mode == "closed" else
            [make_pool(obj, recipe, branch, "self_review", primary, src_mode)]
        )
        branch_qty = Counter()
        for pl in role_pools:
            rname = pl["role"]
            b, r, t = pl["targetFamilies"], pl["reserveFamilies"], pl["targetWithReserve"]
            c = Counter(opportunities=pl["opportunities"], baseFamilies=b, reserveFamilies=r, familySlots=t,
                        exerciseSourceBindings=t, textSourceBindings=t, audioSourceBindings=0,
                        imageSourceBindings=0, minimumAudioUtteranceBindings=0,
                        postAttemptFeedbackUseBindings=t)
            c[rname + "BaseFamilies"] = b
            c[rname + "FamilySlots"] = t
            if rname == "self_review":
                c["selfReviewModelOrChecklistUseBindings"] = t
            if branch == "speech_response":
                c["learnerSpeechResponseSlots"] = t
            branch_qty.update(c)
            all_counts.update(c)
            dims["byRole"].setdefault(rname, Counter()).update(c)
        for dim, key in (("byLevel", obj[:2]), ("byCompetency", recipe[:2]), ("byRecipe", recipe),
                         ("byObjective", obj), ("byBranch", f"{recipe}:{branch}"), ("byCohort", cohort)):
            dims[dim].setdefault(key, Counter()).update(branch_qty)

        line = f"| {obj} | {recipe} | {branch}/{mode}/{src_mode} | {'; '.join(focus_texts)} |"
        table_lines.append(line)
        pair_rows.append({
            "objective": obj, "recipe": recipe, "supportedBranches": [branch],
            "recommendedBranches": [branch], "disposition": "RECOMMENDED_CONDITIONAL_TARGET",
            "targetGroupCount": len(groups), "targetGroups": groups,
            "targetAuthority": {
                "sourceCommit": prod_rev, "sourcePath": "knowledge/product/content-bank-coverage.md",
                "objective": obj, "recipe": recipe,
                "rowSha256": sha256(line.encode("utf-8")).hexdigest(),
            },
        })
        pos_branches.append({
            "objective": obj, "recipe": recipe, "branch": branch,
            "disposition": "RECOMMENDED_CONDITIONAL_TARGET",
            "targetSpecification": {
                "recommended": True, "authorityRowRef": f"{obj}:{recipe}", "mode": mode,
                "cohort": cohort, "sourceModes": [src_mode], "defaultSourceMode": src_mode,
                "instructionalGroupRefs": applicable, "supportGroupRefs": support,
                "primaryGroupRefs": primary, "unselectedConditionalGroupRefs": [],
                "representativeIndependentGroupRefs": rep, "requiredIndependentDistinctionRefs": req_ind,
                "selfReviewGroupRefs": primary if mode == "self_review" else [],
                "assistedReuseGroupRefs": [], "requiredVisualFocusRefs": [],
                "modalities": {
                    "learningContent": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "NOT_APPLICABLE"},
                    "exercise": {"text": "REQUIRED", "audio": "NOT_APPLICABLE", "image": "NOT_APPLICABLE"},
                },
                "audioSpecification": {"provider": "edge-tts", "minimumTurnsPerAudioSourceBinding": 1},
                "rolePools": role_pools,
                "quantity": dict(branch_qty),
            },
        })

    coverage_doc = (
        "# Coverage\n### 2G.1 Coverage focuses and applicable branches\n"
        "| Objective | Recipe | Recommended branch / role / source | Typed coverage focuses |\n"
        "| --- | --- | --- | --- |\n" + "\n".join(table_lines) + "\n### 2G.2\n"
    ).encode("utf-8")
    target_lang_doc = b"# Target Language\n**Status: Candidate**\n"
    r02_docs = {
        "knowledge/product/content-bank-coverage.md": coverage_doc,
        "knowledge/product/target-language-policy.md": target_lang_doc,
    }
    plan = {
        "targetSelection": {
            "curriculumClosure": {
                "task": "FOUNDATION-44-TASK-05-R02",
                "sourceAuthority": {
                    "productCommit": prod_rev,
                    "objectiveAuthorityCommit": obj_rev,
                    "documentBindings": {k: _blob_and_sha(v) for k, v in r02_docs.items()},
                },
                "recipeCriteria": list(recipes),
                "knowledgeTypeCriteria": ["grammatical", "lexical", "orthographic", "pragmatic"],
                "recipeObjectiveDispositions": pair_rows,
                "positiveBranchObjectiveDispositions": pos_branches,
                "blockedCatalogBranches": [],
                "quantities": {
                    "recommendedFullCurriculum": {
                        "all": dict(all_counts),
                        "knowledgeGroups": sum(r["targetGroupCount"] for r in pair_rows),
                        "instructionalGroupUseBindingsAtFloor": sum(r["targetGroupCount"] for r in pair_rows),
                        **{dim: {k: dict(v) for k, v in rows.items()} for dim, rows in dims.items()},
                    },
                },
            },
        },
    }
    plan_bytes = json.dumps(plan).encode("utf-8")

    adopted_docs = {
        "knowledge/product/decisions.md": (
            b"### FOUNDATION-44 R02 adoption and production demand reconciliation\n"
            b"**OWNER_ADOPTED**\n"
        ),
        "knowledge/product/content-bank-coverage.md": coverage_doc.replace(
            b"# Coverage\n", b"# Coverage\n**OWNER_ADOPTED (2026-12-06)**\n"),
        "knowledge/product/target-language-policy.md": (
            b"# Target Language\n**Status: OWNER_ADOPTED (2026-12-06)**\n"
        ),
        "knowledge/features/learning/practice-methods/spec.md": b"# Methods\n",
        "knowledge/features/learning/practice-methods/feedback-and-progression/spec.md": b"# F01\n",
    }
    adoption = {
        "task": "FOUNDATION-44-PRODUCTION-DEMAND-RECONCILIATION",
        "decision": "FOUNDATION_44_R02_ADOPTED_SR_MC_RECONCILED",
        "ownerDisposition": "OWNER_ADOPTED",
        "historicalBaseline": {
            "productCommit": prod_rev,
            "objectiveAuthorityCommit": obj_rev,
            "factoryCommit": fact_rev,
            "planSHA256": sha256(plan_bytes).hexdigest(),
        },
        "adoptedAuthority": {
            "productCommit": adopted_prod,
            "objectiveAuthorityCommit": obj_rev,
            "documentBindings": {k: _blob_and_sha(v) for k, v in adopted_docs.items()},
        },
        "policyReconciliation": {
            "approvedPolicies": ["SR-01", "SR-02", "MC-01", "MC-02", "MC-03", "MC-04"],
            "a2fMinimumFamiliesPerRequiredComponent": 2,
            "requiredTransferObjectives": ["B2/N1", "C1/N1", "C2/K3", "C2/T2"],
            "separatelyReportedTransferObjectiveCount": 53,
            "delayedRetentionPolicy": "SEPARATELY_REPORTED_ALL_57",
            "exploratoryRetentionWindowDays": [7, 14],
            "exploratoryWindowIsProductionRequirement": False,
            "srAdmissibleRecipeBranch": "N1-01:short_text:full_recall",
            "srInitialNewUnitsPerDay": 5,
            "srMultipliesInventoryDemand": False,
        },
        "locks": {
            "attainmentActivated": False,
            "productionAuthorized": False,
            "publicationEligible": False,
            "gate3Authorized": False,
            "runtimeAiAssessment": "OFF",
        },
    }
    adoption_bytes = json.dumps(adoption).encode("utf-8")
    return {
        "authority": authority, "plan_bytes": plan_bytes, "prod_rev": prod_rev,
        "fact_rev": fact_rev, "r02_docs": r02_docs, "adoption_bytes": adoption_bytes,
        "adopted_prod": adopted_prod, "adopted_fact": adopted_fact, "adopted_docs": adopted_docs,
    }


def _admit_independent_item(
    cid, *, recipe, branch, objective, pool, group_ref, member_id, deps,
    plan_sha, membership_digest, stimulus_family, solution_family,
    text="He ___ here.", phase="base", slot=0, exposed=False,
    status="verified", outcome="ELIGIBLE", scope="GENUINE", blanks=None,
):
    blanks_spec = blanks or {"gap": {"acceptedValues": ["is"]}}
    answer = ({"kind": "fill_blank", "mode": "typed", "normalization": "exact",
               "ambiguity": "none", "blanks": blanks_spec}
              if branch == "fill_blank" else
              {"kind": "short_text", "mode": "typed", "normalization": "exact",
               "ambiguity": "none", "acceptedValues": ["viable"]})
    solutions = ({k: v["acceptedValues"] for k, v in blanks_spec.items()}
                 if branch == "fill_blank" else ["viable"])
    core = {
        "recipeCode": recipe, "revision": 1,
        "objectiveRefs": [{"productRef": {"sourceCommit": "1" * 40}}],
        "provenance": {"sourceRef": "test-only"}, "prompt": "Complete.",
        "sources": [{"binding": "embedded", "content": {"kind": "text", "text": text}}],
        "response": {"interactionKind": branch, "variant": "typed"},
        "knowledgeOperation": "test operation",
        "knowledgeBindings": [{"ref": {"id": d["id"], "revision": d["revision"]}, "role": "Required"} for d in deps],
    }
    family = {"familyId": cid, "solutionFamily": solution_family,
              "stimulusFamily": stimulus_family, "conditions": "unassisted_closed"}
    draft = {
        "candidateId": cid, "recipe": recipe, "revision": 1,
        "objective": objective, "construct": "test-construct", "role": "independent",
        "records": [core, {"revision": 1, "response": deepcopy(core["response"]),
                           "answer": answer, "explanationVi": "Giải thích"}],
        "dependencies": deps, "family": family,
        "status": "HOLD", "publicationEligible": False, "validation": {"status": "PASS"},
        "contractVersion": "foundation-text/v2", "qualificationScope": "text_activity",
        "correctionRoundsUsed": 0,
        "provenance": {"currentAuthoring": {"method": "test-only" if scope == "TEST_ONLY" else "author"}},
    }
    if scope == "TEST_ONLY":
        draft["evidenceScope"] = "TEST_ONLY"
    draft["snapshotDigest"] = _hash(draft)
    snap = {"draft": draft, "productAuthority": {"commit": "1" * 40},
            "policyAuthority": {"commit": "1" * 40}}
    ev = evidence(snap, solutions=solutions)
    h = eligibility.prepare_foundation_text_review(snap, verify_snapshot=lambda **kw: True)
    ev["qa_run"]["evaluation"]["checks"]["familyEquivalence"] = finding(family)
    ev["qa_run"]["evaluation"]["checks"]["sourceModalities"] = finding(["text"])
    ev["claims"].extend([
        {**ev["claims"][0], "fieldPath": "/content/family", "valueDigest": _hash(family)},
        {**ev["claims"][0], "fieldPath": "/content/sourceModalities", "valueDigest": _hash(["text"])},
    ])
    # Update claimDigests coverage via assess_foundation_text
    assessed = eligibility.assess_foundation_text(snap, verify_snapshot=lambda **kw: True, **ev)
    if outcome != "ELIGIBLE":
        assessed = {"outcome": outcome, "reasons": ["FORCED_NON_ELIGIBLE"], "consumerSnapshot": None}
    return {
        "scope": scope, "status": status, "verifiedAt": "2020-01-01T00:00:00Z",
        "snapshot": snap, "assessment": assessed,
        "compatibilities": [{
            "pool": pool, "phase": phase, "slot": slot,
            "groupRef": group_ref, "memberId": member_id, "sourceMode": "text",
            "planSHA256": plan_sha, "membershipDigest": membership_digest,
        }],
        "exposure": {
            "state": "EXPOSED" if exposed else "UNSEEN",
            "solutionFamilies": [], "stimulusFamilies": [],
        },
    }


class CurriculumDemandReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.env = _build_synthetic_curriculum()
        self.targets = bind_curriculum_targets(
            self.env["plan_bytes"],
            authority=self.env["authority"],
            product_revision=self.env["prod_rev"],
            factory_revision=self.env["fact_rev"],
            expected_plan_sha256=sha256(self.env["plan_bytes"]).hexdigest(),
            product_documents=self.env["r02_docs"],
            adoption_bytes=self.env["adoption_bytes"],
            adopted_product_revision=self.env["adopted_prod"],
            adoption_factory_revision=self.env["adopted_fact"],
            expected_adoption_sha256=sha256(self.env["adoption_bytes"]).hexdigest(),
            adopted_product_documents=self.env["adopted_docs"],
        )
        self.ledger = blank_state()
        self.r1 = {"_id": "con_01800000-0000-7000-8000-000000000001", "revision": 1, "lifecycleStatus": "active",
                   "operationKind": "grammar", "constructionType": "other"}
        self.r2 = {"_id": "con_01800000-0000-7000-8000-000000000002", "revision": 1, "lifecycleStatus": "active",
                   "operationKind": "grammar", "constructionType": "other"}
        self.r3 = {"_id": "con_01800000-0000-7000-8000-000000000003", "revision": 1, "lifecycleStatus": "active",
                   "operationKind": "orthographic", "constructionType": "other"}
        self.r_lex = {"_id": "sns_01800000-0000-7000-8000-000000000004", "revision": 1, "lifecycleStatus": "active"}
        self.r_lex_sup = {"_id": "con_01800000-0000-7000-8000-000000000005", "revision": 1, "lifecycleStatus": "active",
                          "operationKind": "orthographic", "constructionType": "other"}
        self.ledger["records"] = [self.r1, self.r2, self.r3, self.r_lex, self.r_lex_sup]
        self.d1 = {"id": self.r1["_id"], "revision": 1, "recordDigest": _hash(self.r1), "role": "Required"}
        self.d2 = {"id": self.r2["_id"], "revision": 1, "recordDigest": _hash(self.r2), "role": "Required"}
        self.d3 = {"id": self.r3["_id"], "revision": 1, "recordDigest": _hash(self.r3), "role": "Required"}
        self.d_lex = {"id": self.r_lex["_id"], "revision": 1, "recordDigest": _hash(self.r_lex), "role": "Required"}
        self.d_lex_sup = {"id": self.r_lex_sup["_id"], "revision": 1, "recordDigest": _hash(self.r_lex_sup), "role": "Required"}
        self.memberships = {
            "A1/N2:N2-06:g01": {"status": "FROZEN", "members": [self.d1], "prerequisites": [], "selectionRationale": "be singular"},
            "A1/N2:N2-06:g02": {"status": "FROZEN", "members": [self.d2], "prerequisites": [], "selectionRationale": "be plural"},
            "A1/N2:N2-06:g03": {"status": "FROZEN", "members": [self.d3], "prerequisites": [], "selectionRationale": "support punctuation"},
            "B2/N1:N1-01:g01": {"status": "FROZEN", "members": [self.d_lex], "prerequisites": [], "selectionRationale": "recommendation lexical"},
            "B2/N1:N1-01:g02": {"status": "FROZEN", "members": [self.d_lex_sup], "prerequisites": [], "selectionRationale": "support orthography"},
        }

    def _mdigest(self, group_ref, support_ref):
        return _hash({group_ref: self.memberships[group_ref], support_ref: self.memberships[support_ref]})

    def _verify_ev(self, *, kind, evidence, scope, **kwargs):
        if kind == "component_assessment":
            return (_hash(kwargs["claim"]) == evidence.get("claimDigest")
                    and evidence.get("scope") == scope)
        if kind == "transfer_evidence":
            return (_hash(kwargs["claim"]) == evidence.get("claimDigest")
                    and evidence.get("scope") == scope)
        return False

    def test_adoption_binding_and_tamper_rejection(self):
        self.assertEqual(self.targets.adopted_product_revision, self.env["adopted_prod"])
        bad_docs = dict(self.env["adopted_docs"])
        bad_docs["knowledge/product/decisions.md"] = b"# tampered\n"
        with self.assertRaisesRegex(ValueError, "CURRICULUM_ADOPTED_DOCUMENT_MISMATCH"):
            bind_curriculum_targets(
                self.env["plan_bytes"], authority=self.env["authority"],
                product_revision=self.env["prod_rev"], factory_revision=self.env["fact_rev"],
                expected_plan_sha256=sha256(self.env["plan_bytes"]).hexdigest(),
                product_documents=self.env["r02_docs"],
                adoption_bytes=self.env["adoption_bytes"],
                adopted_product_revision=self.env["adopted_prod"],
                adoption_factory_revision=self.env["adopted_fact"],
                expected_adoption_sha256=sha256(self.env["adoption_bytes"]).hexdigest(),
                adopted_product_documents=bad_docs,
            )

    def test_a2f_one_vs_two_independent_and_shared_exposure_collapse(self):
        pool = "A1/N2:N2-06:fill_blank:independent"
        md = self._mdigest("A1/N2:N2-06:g01", "A1/N2:N2-06:g03")
        f1 = _admit_independent_item(
            "fam-1", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md,
            stimulus_family="stim-1", solution_family="sol-1", text="She ___ happy.", slot=0,
        )
        f1_shared = _admit_independent_item(
            "fam-1b", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md,
            stimulus_family="stim-2", solution_family="sol-1", text="They ___ ready.", slot=1,
        )
        f2 = _admit_independent_item(
            "fam-2", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md,
            stimulus_family="stim-3", solution_family="sol-2", text="He ___ outside.", slot=2,
        )
        claims = [{"claimId": "c1", "pool": pool, "objective": "A1/N2",
                   "components": [{"componentId": "comp1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]}]
        evs = [self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                             group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                             response_target={"kind": "blank", "blankId": "gap"})
               for x in (f1, f1_shared, f2)]

        one = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=claims, semantic_evidence=evs[:1], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertFalse(one["a2fMinimumSatisfied"])
        self.assertEqual(one["components"][0]["distinctIndependentFamilies"], 1)

        shared = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f1_shared], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=claims, semantic_evidence=evs[:2], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertFalse(shared["a2fMinimumSatisfied"])
        self.assertEqual(shared["components"][0]["distinctIndependentFamilies"], 1)

        two = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=claims, semantic_evidence=[evs[0], evs[2]], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertTrue(two["a2fMinimumSatisfied"])
        self.assertTrue(two["a2fIsNecessaryMinimumNotAutomaticSufficiency"])
        self.assertFalse(two["attainmentActivated"])
        self.assertFalse(two["productionAuthorized"])

    def test_multi_component_packing_and_unresolved_membership(self):
        pool = "A1/N2:N2-06:fill_blank:independent"
        md1 = self._mdigest("A1/N2:N2-06:g01", "A1/N2:N2-06:g03")
        f1 = _admit_independent_item(
            "pack-1", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="ps-1", solution_family="psol-1", text="He ___ and they ___.", slot=0,
            blanks={"gap1": {"acceptedValues": ["is"]}, "gap2": {"acceptedValues": ["are"]}},
        )
        f2 = _admit_independent_item(
            "pack-2", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="ps-2", solution_family="psol-2", text="She ___ and we ___.", slot=2,
            blanks={"gap1": {"acceptedValues": ["is"]}, "gap2": {"acceptedValues": ["are"]}},
        )
        pack_evs = [
            self._comp_ev(f1, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap1"}),
            self._comp_ev(f1, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap2"},
                          operation="Assesses plural agreement in gap2.",
                          criterion="Key 'are' requires plural subject agreement."),
            self._comp_ev(f2, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap1"}),
            self._comp_ev(f2, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap2"},
                          operation="Assesses plural agreement in gap2.",
                          criterion="Key 'are' requires plural subject agreement."),
        ]
        packed_claim = [{
            "claimId": "packed", "pool": pool, "objective": "A1/N2",
            "components": [
                {"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]},
                {"componentId": "c2", "groupRef": "A1/N2:N2-06:g02", "memberId": self.d2["id"]},
            ],
            "packingFamilies": [
                {"packingId": "p1", "componentIds": ["c1", "c2"]},
                {"packingId": "p2", "componentIds": ["c1", "c2"]},
            ],
            "stockComponentCoverage": {"pack-1": ["c1", "c2"], "pack-2": ["c1", "c2"]},
        }]
        res = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=packed_claim,
            semantic_evidence=pack_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(res["requiredClaimFamilies"], 2)
        self.assertEqual(res["exactFinalAdditionalFamilies"], 0)
        self.assertTrue(res["a2fMinimumSatisfied"])

        unresolved = [{
            "claimId": "unresolved", "pool": pool, "objective": "A1/N2",
            "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": None}],
        }]
        ures = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            attainment_claims=unresolved,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertFalse(ures["membershipResolved"])
        self.assertIsNone(ures["exactFinalRequiredFamilies"])
        self.assertIsNone(ures["genuineRemainingShortage"])
        self.assertFalse(ures["a2fMinimumSatisfied"])

    def test_transfer_open_self_review_reassessment_reserve_and_srs(self):
        pool_n1 = "B2/N1:N1-01:short_text:independent"
        md_n1 = self._mdigest("B2/N1:N1-01:g01", "B2/N1:N1-01:g02")
        n1_a = _admit_independent_item(
            "n1-1", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="n1s-1", solution_family="n1sol-1", text="Formal board memo.", slot=0,
        )
        n1_b = _admit_independent_item(
            "n1-2", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="n1s-2", solution_family="n1sol-2", text="Client advisory note.", slot=1,
        )
        # Superficial topic substitution fails closed
        with self.assertRaisesRegex(ValueError, "CURRICULUM_TRANSFER_CONDITION_SUPERFICIAL"):
            foundation_text.reconcile_curriculum_targets(
                self.targets, memberships=self.memberships, ledger=self.ledger,
                attainment_claims=[{
                    "claimId": "t-bad", "pool": pool_n1, "objective": "B2/N1",
                    "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                    "transferCondition": {
                        "changedDimension": "audience", "superficialTopicSubstitution": True,
                        "baselineCondition": "cafe", "changedCondition": "restaurant",
                    },
                }],
            )
        # Open self_review pool cannot be used as deterministic attainment pool
        with self.assertRaisesRegex(ValueError, "CURRICULUM_ATTAINMENT_POOL_NOT_DETERMINISTIC_INDEPENDENT"):
            foundation_text.reconcile_curriculum_targets(
                self.targets, memberships=self.memberships, ledger=self.ledger,
                attainment_claims=[{
                    "claimId": "open-bad", "pool": "C2/K3:K3-29:speech_response:self_review",
                    "objective": "C2/K3",
                    "components": [{"componentId": "c1", "groupRef": "C2/K3:K3-29:g01", "memberId": None}],
                }],
            )
        # Reserve-only & TEST_ONLY items cannot satisfy base A2F or reassessment
        n1_res = _admit_independent_item(
            "n1-res", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="n1s-res", solution_family="n1sol-res", text="Reserve item.", phase="reserve", slot=0,
        )
        n1_fresh = _admit_independent_item(
            "n1-fresh", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="n1s-fresh", solution_family="n1sol-fresh", text="Fresh reassessment.", slot=0,
        )
        n1_evs = [
            *(self._comp_ev(x, objective="B2/N1", recipe="N1-01", branch="short_text",
                            group_ref="B2/N1:N1-01:g01", member=self.d_lex, support_ref="B2/N1:N1-01:g02",
                            response_target={"kind": "short_text"})
              for x in (n1_a, n1_b, n1_fresh)),
            self._transfer_ev(n1_a, n1_b, objective="B2/N1", recipe="N1-01", branch="short_text",
                              pool=pool_n1, changed_dimension="audience",
                              baseline_condition="internal peer note",
                              changed_condition="formal executive briefing"),
        ]
        report = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[n1_a, n1_b, n1_res, n1_fresh], inventory_scope="GENUINE",
            verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "t-good", "pool": pool_n1, "objective": "B2/N1",
                "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                "transferCondition": {
                    "changedDimension": "audience", "superficialTopicSubstitution": False,
                    "baselineCondition": "internal peer note", "changedCondition": "formal executive briefing",
                },
            }],
            educational_horizon=[{
                "pool": pool_n1, "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"],
                "purpose": "reassessment", "opportunities": 1, "remediationRef": "rem-1",
                "reuseExposed": False, "rationale": "One fresh reassessment check after remediation.",
            }],
            semantic_evidence=n1_evs, verify_semantic_evidence=self._verify_ev,
        )
        self.assertTrue(report["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]["a2fMinimumSatisfied"])
        h_row = report["educationalHorizon"]["requests"][0]
        self.assertEqual(h_row["admittedFreshReuse"], 1)
        self.assertEqual(h_row["missingFreshFamilies"], 0)
        self.assertFalse(report["educationalHorizon"]["reserveSatisfiesHorizon"])
        self.assertEqual(report["policyReconciliation"]["sr0102ScheduledRetrieval"]["additionalInventoryFamiliesFromSrs"], 0)
        self.assertFalse(report["policyReconciliation"]["demandAndStockSummary"]["locks"]["attainmentActivated"])

    def test_d01_packed_shortage_partial_stock_and_genuine_test_only_parity(self):
        pool = "A1/N2:N2-06:fill_blank:independent"
        md1 = self._mdigest("A1/N2:N2-06:g01", "A1/N2:N2-06:g03")
        md2 = self._mdigest("A1/N2:N2-06:g02", "A1/N2:N2-06:g03")
        comps = [
            {"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]},
            {"componentId": "c2", "groupRef": "A1/N2:N2-06:g02", "memberId": self.d2["id"]},
        ]
        packed = [
            {"packingId": "p1", "componentIds": ["c1", "c2"]},
            {"packingId": "p2", "componentIds": ["c1", "c2"]},
        ]

        for scope in ("GENUINE", "TEST_ONLY"):
            c1_a = _admit_independent_item(
                f"c1-a-{scope}", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
                group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
                plan_sha=self.targets.plan_sha256, membership_digest=md1,
                stimulus_family="d01-sa", solution_family="d01-sola", text="He ___ here.", slot=0, scope=scope,
            )
            c1_b = _admit_independent_item(
                f"c1-b-{scope}", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
                group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
                plan_sha=self.targets.plan_sha256, membership_digest=md1,
                stimulus_family="d01-sb", solution_family="d01-solb", text="She ___ ready.", slot=0, scope=scope,
            )
            rep = foundation_text.reconcile_curriculum_targets(
                self.targets, memberships=self.memberships, ledger=self.ledger,
                inventory=[c1_a, c1_b], inventory_scope=scope, verify_inventory=lambda **kw: True,
                attainment_claims=[{"claimId": "d01-packed", "pool": pool, "objective": "A1/N2",
                                    "components": comps, "packingFamilies": packed}],
                semantic_evidence=[
                    self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                                  group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                                  response_target={"kind": "blank", "blankId": "gap"})
                    for x in (c1_a, c1_b)
                ],
                verify_semantic_evidence=self._verify_ev,
            )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
            self.assertEqual(rep["components"][0]["distinctIndependentFamilies"], 2)
            self.assertEqual(rep["components"][0]["missingIndependentFamilies"], 0)
            self.assertEqual(rep["components"][1]["distinctIndependentFamilies"], 0)
            self.assertEqual(rep["components"][1]["missingIndependentFamilies"], 2)
            self.assertFalse(rep["genuineA2FMinimumSatisfied"])
            self.assertFalse(rep["simulatedA2FMinimumSatisfied"])
            if scope == "GENUINE":
                self.assertEqual(rep["genuineRemainingShortage"], 2)
                self.assertIsNone(rep["simulatedRemainingShortage"])
            else:
                self.assertEqual(rep["simulatedRemainingShortage"], 2)
                self.assertEqual(rep["genuineRemainingShortage"], 2)

        # Two genuinely compatible C1+C2 families satisfy both components cleanly
        p_a = _admit_independent_item(
            "p-a", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="pa-s", solution_family="pa-sol", text="He ___ and they ___.", slot=0,
            blanks={"gap1": {"acceptedValues": ["is"]}, "gap2": {"acceptedValues": ["are"]}},
        )
        p_b = _admit_independent_item(
            "p-b", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="pb-s", solution_family="pb-sol", text="She ___ and we ___.", slot=0,
            blanks={"gap1": {"acceptedValues": ["is"]}, "gap2": {"acceptedValues": ["are"]}},
        )
        c1_only = _admit_independent_item(
            "c1-only", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="c1o-s", solution_family="c1o-sol", text="It ___ here.", slot=0,
        )
        c2_only = _admit_independent_item(
            "c2-only", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g02", member_id=self.d2["id"], deps=[self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md2,
            stimulus_family="c2o-s", solution_family="c2o-sol", text="They ___ there.", slot=1,
        )
        c1_extra1 = _admit_independent_item(
            "c1-e1", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="e1-s", solution_family="e1-sol", text="One ___.", slot=0,
        )
        c1_extra2 = _admit_independent_item(
            "c1-e2", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="e2-s", solution_family="e2-sol", text="Two ___.", slot=0,
        )
        c1_0 = _admit_independent_item(
            "c1-0", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="u0-s", solution_family="u0-sol", text="Zero ___.", slot=0,
        )
        d01_evs = [
            *(self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                            group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                            response_target={"kind": "blank", "blankId": "gap1"})
              for x in (p_a, p_b)),
            *(self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                            group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
                            response_target={"kind": "blank", "blankId": "gap2"},
                            operation="Assesses plural agreement in gap2.",
                            criterion="Key 'are' requires plural subject agreement.")
              for x in (p_a, p_b)),
            *(self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                            group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                            response_target={"kind": "blank", "blankId": "gap"})
              for x in (c1_only, c1_extra1, c1_extra2, c1_0)),
            self._comp_ev(c2_only, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap"},
                          operation="Assesses plural agreement.",
                          criterion="Key requires plural subject."),
        ]
        rep_full = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[p_a, p_b], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "packed-ok", "pool": pool, "objective": "A1/N2",
                "components": comps, "packingFamilies": packed,
                "stockComponentCoverage": {"p-a": ["c1", "c2"], "p-b": ["c1", "c2"]},
            }],
            semantic_evidence=d01_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertTrue(rep_full["genuineA2FMinimumSatisfied"])
        self.assertEqual(rep_full["requiredClaimFamilies"], 2)
        self.assertEqual(rep_full["genuineRemainingShortage"], 0)

        rep_part1 = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[p_a, c1_only], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "packed-part-1", "pool": pool, "objective": "A1/N2",
                "components": comps, "packingFamilies": packed,
                "stockComponentCoverage": {"p-a": ["c1", "c2"], "c1-only": ["c1"]},
            }],
            semantic_evidence=d01_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_part1["genuineRemainingShortage"], 1)
        self.assertFalse(rep_part1["genuineA2FMinimumSatisfied"])

        rep_part2 = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[p_a], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "packed-part-2", "pool": pool, "objective": "A1/N2",
                "components": comps, "packingFamilies": packed,
                "stockComponentCoverage": {"p-a": ["c1", "c2"]},
            }],
            semantic_evidence=d01_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_part2["genuineRemainingShortage"], 1)

        rep_part3 = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[c1_only, c2_only], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "packed-part-3", "pool": pool, "objective": "A1/N2",
                "components": comps, "packingFamilies": packed,
                "stockComponentCoverage": {"c1-only": ["c1"], "c2-only": ["c2"]},
            }],
            semantic_evidence=d01_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_part3["genuineRemainingShortage"], 1)

        rep_unpacked_c1 = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[c1_0, c1_only, c1_extra1, c1_extra2], inventory_scope="GENUINE",
            verify_inventory=lambda **kw: True,
            attainment_claims=[{"claimId": "unpacked-4c1", "pool": pool, "objective": "A1/N2", "components": comps}],
            semantic_evidence=d01_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_unpacked_c1["genuineRemainingShortage"], 2)
        self.assertEqual(rep_unpacked_c1["components"][0]["distinctIndependentFamilies"], 2)
        self.assertEqual(rep_unpacked_c1["components"][1]["distinctIndependentFamilies"], 0)

        rep_unpacked_multi = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[p_a, p_b], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "unpacked-multi", "pool": pool, "objective": "A1/N2", "components": comps,
                "stockComponentCoverage": {"p-a": ["c1", "c2"], "p-b": ["c1", "c2"]},
            }],
            semantic_evidence=d01_evs, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_unpacked_multi["genuineRemainingShortage"], 0)
        self.assertTrue(rep_unpacked_multi["genuineA2FMinimumSatisfied"])

        # Shared exposure between C1-only and C2-only cannot supply independent capacity for both simultaneously
        c2_shared = _admit_independent_item(
            "c2-shared", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g02", member_id=self.d2["id"], deps=[self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md2,
            stimulus_family="c2sh-s", solution_family="c1o-sol", text="Shared sol ___.", slot=1,
        )
        c2_sh_ev = self._comp_ev(
            c2_shared, objective="A1/N2", recipe="N2-06", branch="fill_blank",
            group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
            response_target={"kind": "blank", "blankId": "gap"},
        )
        rep_shared_cross = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[c1_only, c2_shared], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "packed-shared-cross", "pool": pool, "objective": "A1/N2",
                "components": comps, "packingFamilies": packed,
                "stockComponentCoverage": {"c1-only": ["c1"], "c2-shared": ["c2"]},
            }],
            semantic_evidence=[*d01_evs, c2_sh_ev], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_shared_cross["genuineRemainingShortage"], 2)

    def test_d02_shared_capacity_between_a2f_reassessment_and_concurrent_claims(self):
        pool = "A1/N2:N2-06:fill_blank:independent"
        md1 = self._mdigest("A1/N2:N2-06:g01", "A1/N2:N2-06:g03")
        for scope in ("GENUINE", "TEST_ONLY"):
            f1 = _admit_independent_item(
                f"d02-1-{scope}", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
                group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
                plan_sha=self.targets.plan_sha256, membership_digest=md1,
                stimulus_family="d02-s1", solution_family="d02-sol1", text="He ___ A.", slot=0, scope=scope,
            )
            f2 = _admit_independent_item(
                f"d02-2-{scope}", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
                group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
                plan_sha=self.targets.plan_sha256, membership_digest=md1,
                stimulus_family="d02-s2", solution_family="d02-sol2", text="She ___ B.", slot=0, scope=scope,
            )
            rep = foundation_text.reconcile_curriculum_targets(
                self.targets, memberships=self.memberships, ledger=self.ledger,
                inventory=[f1, f2], inventory_scope=scope, verify_inventory=lambda **kw: True,
                attainment_claims=[{"claimId": "d02-claim", "pool": pool, "objective": "A1/N2",
                                    "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]}],
                educational_horizon=[{
                    "pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                    "purpose": "reassessment", "opportunities": 1, "reuseExposed": False,
                    "rationale": "Exact D02 reassessment check.",
                }],
                semantic_evidence=[
                    self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                                  group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                                  response_target={"kind": "blank", "blankId": "gap"})
                    for x in (f1, f2)
                ],
                verify_semantic_evidence=self._verify_ev,
            )
            c_rep = rep["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
            h_row = rep["educationalHorizon"]["requests"][0]
            self.assertEqual(c_rep["components"][0]["distinctIndependentFamilies"], 2)
            self.assertEqual(h_row["freshCompatibleCapacity"], 0)
            self.assertEqual(h_row["admittedFreshReuse"], 0)
            self.assertEqual(h_row["genuineAdmittedFreshReuse"], 0)
            self.assertEqual(h_row["simulatedAdmittedFreshReuse"], 0)
            self.assertEqual(h_row["missingFreshFamilies"], 1)
            self.assertEqual(h_row["simulatedMissingFreshFamilies"], 1)

        # 3rd genuinely independent family satisfies reassessment
        f1 = _admit_independent_item(
            "d02g-1", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="g-s1", solution_family="g-sol1", text="One ___.", slot=0,
        )
        f2 = _admit_independent_item(
            "d02g-2", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="g-s2", solution_family="g-sol2", text="Two ___.", slot=0,
        )
        f3 = _admit_independent_item(
            "d02g-3", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="g-s3", solution_family="g-sol3", text="Three ___.", slot=0,
        )
        d02g_evs = [
            self._comp_ev(x, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap"})
            for x in (f1, f2, f3)
        ]
        rep_3 = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2, f3], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{"claimId": "c-3", "pool": pool, "objective": "A1/N2",
                                "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]}],
            educational_horizon=[{
                "pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                "purpose": "reassessment", "opportunities": 1, "reuseExposed": False,
                "rationale": "3rd family satisfies reassessment.",
            }],
            semantic_evidence=d02g_evs, verify_semantic_evidence=self._verify_ev,
        )
        c_3 = rep_3["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        h_3 = rep_3["educationalHorizon"]["requests"][0]
        self.assertEqual(h_3["freshCompatibleCapacity"], 1)
        self.assertEqual(h_3["admittedFreshReuse"], 1)
        self.assertEqual(h_3["missingFreshFamilies"], 0)
        self.assertTrue(set(h_3["admittedFreshFamilyIds"]).isdisjoint(set(c_3["components"][0]["distinctCapacityComponentIds"])))

        # 3rd family sharing solutionFamily with f2 cannot supply reassessment
        f3_shared = _admit_independent_item(
            "d02g-3-sh", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="g-s4", solution_family="g-sol2", text="Four ___.", slot=0,
        )
        f3_sh_ev = self._comp_ev(
            f3_shared, objective="A1/N2", recipe="N2-06", branch="fill_blank",
            group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
            response_target={"kind": "blank", "blankId": "gap"},
        )
        rep_3_sh = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2, f3_shared], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{"claimId": "c-3sh", "pool": pool, "objective": "A1/N2",
                                "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]}],
            educational_horizon=[{
                "pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                "purpose": "reassessment", "opportunities": 1, "reuseExposed": False,
                "rationale": "Shared exposure cannot satisfy reassessment.",
            }],
            semantic_evidence=[*d02g_evs[:2], f3_sh_ev], verify_semantic_evidence=self._verify_ev,
        )
        self.assertEqual(rep_3_sh["educationalHorizon"]["requests"][0]["admittedFreshReuse"], 0)
        self.assertEqual(rep_3_sh["educationalHorizon"]["requests"][0]["missingFreshFamilies"], 1)

        # Two concurrent claims cannot double-count the same 2 compatible families
        rep_concurrent = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[
                {"claimId": "conc-1", "pool": pool, "objective": "A1/N2",
                 "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]},
                {"claimId": "conc-2", "pool": pool, "objective": "A1/N2",
                 "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]},
            ],
            semantic_evidence=d02g_evs[:2], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"]
        self.assertTrue(rep_concurrent[0]["genuineA2FMinimumSatisfied"])
        self.assertFalse(rep_concurrent[1]["genuineA2FMinimumSatisfied"])
        self.assertEqual(rep_concurrent[1]["genuineRemainingShortage"], 2)

        # A2F (2) + reassessment (1) + delayed (1) with 3 families -> reassessment=1, delayed missing=1
        rep_multi_h = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2, f3], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{"claimId": "c-mh", "pool": pool, "objective": "A1/N2",
                                "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]}],
            educational_horizon=[
                {"pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                 "purpose": "reassessment", "opportunities": 1, "reuseExposed": False, "rationale": "Fresh check."},
                {"pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                 "purpose": "delayed", "opportunities": 1, "delayWindowDays": 7, "rationale": "Delayed check."},
            ],
            semantic_evidence=d02g_evs, verify_semantic_evidence=self._verify_ev,
        )
        self.assertEqual(rep_multi_h["educationalHorizon"]["requests"][0]["admittedFreshReuse"], 1)
        self.assertEqual(rep_multi_h["educationalHorizon"]["requests"][1]["admittedFreshReuse"], 0)
        self.assertEqual(rep_multi_h["educationalHorizon"]["requests"][1]["missingFreshFamilies"], 1)

        # Unrelated pool B2/N1 with its own separate stock is not blocked by A1/N2
        pool_n1 = "B2/N1:N1-01:short_text:independent"
        md_n1 = self._mdigest("B2/N1:N1-01:g01", "B2/N1:N1-01:g02")
        n1_base = _admit_independent_item(
            "n1-unrel-base", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="unrel-sb", solution_family="unrel-solb", text="Unrelated base briefing.", slot=0,
        )
        n1_fresh = _admit_independent_item(
            "n1-unrel", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="unrel-s", solution_family="unrel-sol", text="Unrelated briefing.", slot=0,
        )
        n1_base_ev = self._comp_ev(
            n1_base, objective="B2/N1", recipe="N1-01", branch="short_text",
            group_ref="B2/N1:N1-01:g01", member=self.d_lex, support_ref="B2/N1:N1-01:g02",
            response_target={"kind": "short_text"},
        )
        n1_ev = self._comp_ev(
            n1_fresh, objective="B2/N1", recipe="N1-01", branch="short_text",
            group_ref="B2/N1:N1-01:g01", member=self.d_lex, support_ref="B2/N1:N1-01:g02",
            response_target={"kind": "short_text"},
        )
        rep_unrel = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f1, f2, n1_base, n1_fresh], inventory_scope="GENUINE", verify_inventory=lambda **kw: True,
            attainment_claims=[{"claimId": "c-a1", "pool": pool, "objective": "A1/N2",
                                "components": [{"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}]}],
            educational_horizon=[
                {"pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                 "purpose": "reassessment", "opportunities": 1, "reuseExposed": False, "rationale": "Same pool lacks 3rd."},
                {"pool": pool_n1, "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"],
                 "purpose": "reassessment", "opportunities": 1, "reuseExposed": False, "rationale": "Separate pool has fresh."},
            ],
            semantic_evidence=[*d02g_evs[:2], n1_base_ev, n1_ev], verify_semantic_evidence=self._verify_ev,
        )
        self.assertEqual(rep_unrel["educationalHorizon"]["requests"][0]["missingFreshFamilies"], 1)
        self.assertEqual(rep_unrel["educationalHorizon"]["requests"][1]["admittedFreshReuse"], 1)
        self.assertEqual(rep_unrel["educationalHorizon"]["requests"][1]["missingFreshFamilies"], 0)
        # Combined A2F + horizon reserve calculation check:
        # 4 components => req=8 (pool base 4 -> +4 A2F base, reserve stays 1);
        # +2 horizon => total base 10 -> ceil(10/0.9)=12 (reserve=2 => +1 additional reserve).
        rep_res = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            attainment_claims=[{
                "claimId": "res-comb", "pool": pool, "objective": "A1/N2",
                "components": [
                    {"componentId": "c1", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]},
                    {"componentId": "c2", "groupRef": "A1/N2:N2-06:g02", "memberId": self.d2["id"]},
                    {"componentId": "c3", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]},
                    {"componentId": "c4", "groupRef": "A1/N2:N2-06:g02", "memberId": self.d2["id"]},
                ],
            }],
            educational_horizon=[{
                "pool": pool, "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"],
                "purpose": "reassessment", "opportunities": 2, "reuseExposed": False, "rationale": "Reserve check.",
            }],
        )
        comb_claim = rep_res["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        base_slots_total = rep_res["expandedQuantities"]["all"]["familySlots"]
        self.assertEqual(comb_claim["exactFinalRequiredFamilies"], 8)
        self.assertEqual(comb_claim["exactFinalAdditionalFamilies"], 4)
        self.assertEqual(comb_claim["exactFinalAdditionalReserveFamilies"], 0)
        self.assertEqual(rep_res["educationalHorizon"]["additionalBaseFamilies"], 2)
        self.assertEqual(rep_res["educationalHorizon"]["additionalReserveFamilies"], 1)
        self.assertEqual(rep_res["educationalHorizon"]["conditionalTotalFamilySlots"], base_slots_total + 4 + 2 + 1)

    def _comp_ev(self, admission, *, objective, recipe, branch, group_ref, member, support_ref,
                 response_target, operation="Assesses target subject-verb agreement form.",
                 criterion="Key 'is' requires third-person singular subject agreement.",
                 reasoning="Subject noun phrase requires exact third-person singular copula.",
                 scope=None, status="supported", **extra):
        claim_info = foundation_text.component_assessment_claim(
            admission["snapshot"],
            objective=objective, recipe=recipe, branch=branch,
            group_ref=group_ref, member=member,
            membership_digest=self._mdigest(group_ref, support_ref),
            elicited_operation=operation, response_target=response_target, criterion=criterion,
        )
        cid = admission["snapshot"]["draft"]["candidateId"]
        return {
            "kind": "component_assessment_review/v1",
            "evidenceId": f"ev-comp:{cid}:{member['id']}:{status}",
            "qaRunId": f"qa-comp:{cid}",
            "reviewerId": "reviewer:independent-1",
            "independence": "separate_run",
            "status": status,
            "uncertain": False,
            "verifiedAt": "2020-01-02T00:00:00Z",
            "scope": scope or admission["scope"],
            "candidateId": cid,
            "objective": objective,
            "recipe": recipe,
            "branch": branch,
            "groupRef": group_ref,
            "memberId": member["id"],
            "membershipDigest": self._mdigest(group_ref, support_ref),
            "elicitedOperation": operation,
            "responseTarget": response_target,
            "criterion": criterion,
            "reasoning": reasoning,
            "claimDigest": claim_info["claimDigest"],
            **extra,
        }

    def _transfer_ev(self, baseline, changed, *, objective, recipe, branch, pool,
                     changed_dimension, baseline_condition, changed_condition,
                     adaptation_summary="Shifts from internal engineering memo to formal client advisory stakes.",
                     reasoning="Changed register and audience constraints require distinct communicative framing.",
                     scope=None, status="supported", genuine=True, **extra):
        claim_info = foundation_text.transfer_evidence_claim(
            baseline["snapshot"], changed["snapshot"],
            objective=objective, recipe=recipe, branch=branch, pool=pool,
            changed_dimension=changed_dimension, baseline_condition=baseline_condition,
            changed_condition=changed_condition, adaptation_summary=adaptation_summary,
        )
        b_id = baseline["snapshot"]["draft"]["candidateId"]
        c_id = changed["snapshot"]["draft"]["candidateId"]
        return {
            "kind": "transfer_review/v1",
            "evidenceId": f"ev-tr:{b_id}:{c_id}",
            "qaRunId": f"qa-tr:{b_id}:{c_id}",
            "reviewerId": "reviewer:transfer-1",
            "independence": "separate_run",
            "status": status,
            "uncertain": False,
            "verifiedAt": "2020-01-02T00:00:00Z",
            "scope": scope or changed["scope"],
            "objective": objective,
            "recipe": recipe,
            "branch": branch,
            "pool": pool,
            "baselineCandidateId": b_id,
            "changedCandidateId": c_id,
            "changedDimension": changed_dimension,
            "superficialTopicSubstitution": False,
            "baselineCondition": baseline_condition,
            "changedCondition": changed_condition,
            "genuineAdaptationEstablished": genuine,
            "adaptationSummary": adaptation_summary,
            "reasoning": reasoning,
            "claimDigest": claim_info["claimDigest"],
            **extra,
        }

    def test_d03_component_assessment_requires_authenticated_response_key_evidence(self):
        pool = "A1/N2:N2-06:fill_blank:independent"
        md1 = self._mdigest("A1/N2:N2-06:g01", "A1/N2:N2-06:g03")
        f_boy = _admit_independent_item(
            "d03-boy", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="d03-s1", solution_family="d03-sol1",
            text="The boy ___ at school.", slot=0, scope="TEST_ONLY",
        )
        f_girl = _admit_independent_item(
            "d03-girl", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="d03-s2", solution_family="d03-sol2",
            text="The girl ___ at home.", slot=0, scope="TEST_ONLY",
        )
        ev_boy_sing = self._comp_ev(
            f_boy, objective="A1/N2", recipe="N2-06", branch="fill_blank",
            group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
            response_target={"kind": "blank", "blankId": "gap"},
        )
        ev_girl_sing = self._comp_ev(
            f_girl, objective="A1/N2", recipe="N2-06", branch="fill_blank",
            group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
            response_target={"kind": "blank", "blankId": "gap"},
        )
        claims = [{
            "claimId": "d03-packed", "pool": pool, "objective": "A1/N2",
            "components": [
                {"componentId": "singular", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]},
                {"componentId": "plural", "groupRef": "A1/N2:N2-06:g02", "memberId": self.d2["id"]},
            ],
            "packingFamilies": [
                {"packingId": "p1", "componentIds": ["singular", "plural"]},
                {"packingId": "p2", "componentIds": ["singular", "plural"]},
            ],
            "stockComponentCoverage": {"d03-boy": ["singular", "plural"], "d03-girl": ["singular", "plural"]},
        }]
        rep = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f_boy, f_girl], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=claims,
            semantic_evidence=[ev_boy_sing, ev_girl_sing],
            verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep["components"][0]["distinctIndependentFamilies"], 2)
        self.assertEqual(rep["components"][1]["distinctIndependentFamilies"], 0)
        self.assertEqual(rep["simulatedRemainingShortage"], 2)
        self.assertFalse(rep["simulatedA2FMinimumSatisfied"])

        # Ordinary single-component attribution without semantic_evidence cannot credit
        rep_no_ev = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f_boy, f_girl], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "ord-no-ev", "pool": pool, "objective": "A1/N2",
                "components": [{"componentId": "singular", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}],
            }],
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_no_ev["components"][0]["distinctIndependentFamilies"], 0)
        self.assertEqual(rep_no_ev["simulatedRemainingShortage"], 2)

        # Genuine 2-blank multi-component exercise credits exact reviewed components only
        multi_1 = _admit_independent_item(
            "d03-m1", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="m1-s", solution_family="m1-sol",
            text="He ___ and they ___.", slot=0, scope="TEST_ONLY",
            blanks={"gap1": {"acceptedValues": ["is"]}, "gap2": {"acceptedValues": ["are"]}},
        )
        multi_2 = _admit_independent_item(
            "d03-m2", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=md1,
            stimulus_family="m2-s", solution_family="m2-sol",
            text="She ___ and we ___.", slot=0, scope="TEST_ONLY",
            blanks={"gap1": {"acceptedValues": ["is"]}, "gap2": {"acceptedValues": ["are"]}},
        )
        evs_multi = [
            self._comp_ev(multi_1, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap1"}),
            self._comp_ev(multi_1, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap2"},
                          operation="Assesses plural agreement in gap2.",
                          criterion="Key 'are' requires plural subject agreement."),
            self._comp_ev(multi_2, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap1"}),
            self._comp_ev(multi_2, objective="A1/N2", recipe="N2-06", branch="fill_blank",
                          group_ref="A1/N2:N2-06:g02", member=self.d2, support_ref="A1/N2:N2-06:g03",
                          response_target={"kind": "blank", "blankId": "gap2"},
                          operation="Assesses plural agreement in gap2.",
                          criterion="Key 'are' requires plural subject agreement."),
        ]
        rep_multi = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[multi_1, multi_2], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "d03-multi-ok", "pool": pool, "objective": "A1/N2",
                "components": [
                    {"componentId": "singular", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]},
                    {"componentId": "plural", "groupRef": "A1/N2:N2-06:g02", "memberId": self.d2["id"]},
                ],
                "packingFamilies": [
                    {"packingId": "p1", "componentIds": ["singular", "plural"]},
                    {"packingId": "p2", "componentIds": ["singular", "plural"]},
                ],
                "stockComponentCoverage": {"d03-m1": ["singular", "plural"], "d03-m2": ["singular", "plural"]},
            }],
            semantic_evidence=evs_multi, verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_multi["simulatedRemainingShortage"], 0)
        self.assertTrue(rep_multi["simulatedA2FMinimumSatisfied"])

        # Rejected, revoked, rubber-stamp, and unauthenticated semantic evidence fail closed without poisoning intact items
        ev_rejected = self._comp_ev(
            f_boy, objective="A1/N2", recipe="N2-06", branch="fill_blank",
            group_ref="A1/N2:N2-06:g01", member=self.d1, support_ref="A1/N2:N2-06:g03",
            response_target={"kind": "blank", "blankId": "gap"}, status="rejected",
        )
        ev_revoked = {**ev_girl_sing, "revokedAt": "2020-02-01T00:00:00Z"}
        ev_stamp = {**ev_boy_sing, "reasoning": "pass"}
        rep_bad = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f_boy, f_girl], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "d03-bad", "pool": pool, "objective": "A1/N2",
                "components": [{"componentId": "singular", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}],
            }],
            semantic_evidence=[ev_rejected, ev_revoked, ev_stamp],
            verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_bad["components"][0]["distinctIndependentFamilies"], 0)

        # Unauthenticated callback fails closed even with well-formed digest
        rep_unauth = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[f_boy, f_girl], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "d03-unauth", "pool": pool, "objective": "A1/N2",
                "components": [{"componentId": "singular", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}],
            }],
            semantic_evidence=[ev_boy_sing, ev_girl_sing],
            verify_semantic_evidence=lambda **kw: False,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_unauth["components"][0]["distinctIndependentFamilies"], 0)

        # Mutating candidate answer key, source text, or membership invalidates existing claimDigest
        mutated_memberships = deepcopy(self.memberships)
        mutated_memberships["A1/N2:N2-06:g01"]["selectionRationale"] = "mutated rationale"
        mut_md = _hash({"A1/N2:N2-06:g01": mutated_memberships["A1/N2:N2-06:g01"],
                        "A1/N2:N2-06:g03": mutated_memberships["A1/N2:N2-06:g03"]})
        f_boy_mut = _admit_independent_item(
            "d03-boy", recipe="N2-06", branch="fill_blank", objective="A1/N2", pool=pool,
            group_ref="A1/N2:N2-06:g01", member_id=self.d1["id"], deps=[self.d1, self.d2, self.d3],
            plan_sha=self.targets.plan_sha256, membership_digest=mut_md,
            stimulus_family="d03-s1", solution_family="d03-sol1",
            text="The boy ___ near school.", slot=0, scope="TEST_ONLY",
        )
        rep_stale = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=mutated_memberships, ledger=self.ledger,
            inventory=[f_boy_mut], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "d03-stale", "pool": pool, "objective": "A1/N2",
                "components": [{"componentId": "singular", "groupRef": "A1/N2:N2-06:g01", "memberId": self.d1["id"]}],
            }],
            semantic_evidence=[ev_boy_sing],
            verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertEqual(rep_stale["components"][0]["distinctIndependentFamilies"], 0)

    def test_d04_transfer_requires_authenticated_evidence_and_allocated_capacity(self):
        pool_n1 = "B2/N1:N1-01:short_text:independent"
        md_n1 = self._mdigest("B2/N1:N1-01:g01", "B2/N1:N1-01:g02")
        t1 = _admit_independent_item(
            "d04-1", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="d04-s1", solution_family="d04-sol1", text="Office topic cue.", slot=0, scope="TEST_ONLY",
        )
        t2 = _admit_independent_item(
            "d04-2", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="d04-s2", solution_family="d04-sol2", text="Hotel topic cue.", slot=0, scope="TEST_ONLY",
        )
        evs_comp = [
            self._comp_ev(t1, objective="B2/N1", recipe="N1-01", branch="short_text",
                          group_ref="B2/N1:N1-01:g01", member=self.d_lex, support_ref="B2/N1:N1-01:g02",
                          response_target={"kind": "short_text"}),
            self._comp_ev(t2, objective="B2/N1", recipe="N1-01", branch="short_text",
                          group_ref="B2/N1:N1-01:g01", member=self.d_lex, support_ref="B2/N1:N1-01:g02",
                          response_target={"kind": "short_text"}),
        ]
        # D04 reproducer: office/hotel declaration alone has no transfer review -> fails closed
        rep = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[t1, t2], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "d04-office-hotel", "pool": pool_n1, "objective": "B2/N1",
                "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                "transferCondition": {
                    "changedDimension": "audience", "superficialTopicSubstitution": False,
                    "baselineCondition": "office", "changedCondition": "hotel",
                },
            }],
            semantic_evidence=evs_comp, verify_semantic_evidence=lambda **kw: True,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertTrue(rep["transferProposalStructurallyValid"])
        self.assertFalse(rep["transferConditionVerified"])
        self.assertFalse(rep["simulatedTransferConditionVerified"])
        self.assertFalse(rep["simulatedA2FMinimumSatisfied"])

        # Verified transfer binding with the 2 allocated A2F families succeeds (no extra 3rd family needed)
        tr_ev = self._transfer_ev(
            t1, t2, objective="B2/N1", recipe="N1-01", branch="short_text", pool=pool_n1,
            changed_dimension="audience", baseline_condition="internal peer note", changed_condition="executive advisory",
        )
        rep_ok = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[t1, t2], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "d04-verified", "pool": pool_n1, "objective": "B2/N1",
                "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                "transferCondition": {
                    "changedDimension": "audience", "superficialTopicSubstitution": False,
                    "baselineCondition": "internal peer note", "changedCondition": "executive advisory",
                },
            }],
            semantic_evidence=[*evs_comp, tr_ev], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"][0]
        self.assertTrue(rep_ok["simulatedTransferConditionVerified"])
        self.assertTrue(rep_ok["simulatedTransferCapacityVerified"])
        self.assertFalse(rep_ok["genuineTransferConditionVerified"])
        self.assertTrue(rep_ok["simulatedA2FMinimumSatisfied"])

        # Transfer receipt bound to unrelated candidates / unallocated concurrent claim cannot verify transfer
        t3 = _admit_independent_item(
            "d04-3", recipe="N1-01", branch="short_text", objective="B2/N1", pool=pool_n1,
            group_ref="B2/N1:N1-01:g01", member_id=self.d_lex["id"], deps=[self.d_lex, self.d_lex_sup],
            plan_sha=self.targets.plan_sha256, membership_digest=md_n1,
            stimulus_family="d04-s3", solution_family="d04-sol3", text="Fresh board presentation cue.", slot=0, scope="TEST_ONLY",
        )
        t3_ev = self._comp_ev(t3, objective="B2/N1", recipe="N1-01", branch="short_text",
                              group_ref="B2/N1:N1-01:g01", member=self.d_lex, support_ref="B2/N1:N1-01:g02",
                              response_target={"kind": "short_text"})
        rep_conc_tr = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[t1, t2], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[
                {"claimId": "tr-c1", "pool": pool_n1, "objective": "B2/N1",
                 "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                 "transferCondition": {"changedDimension": "audience", "superficialTopicSubstitution": False,
                                       "baselineCondition": "internal peer note", "changedCondition": "executive advisory"}},
                {"claimId": "tr-c2", "pool": pool_n1, "objective": "B2/N1",
                 "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                 "transferCondition": {"changedDimension": "audience", "superficialTopicSubstitution": False,
                                       "baselineCondition": "internal peer note", "changedCondition": "executive advisory"}},
            ],
            semantic_evidence=[*evs_comp, tr_ev], verify_semantic_evidence=self._verify_ev,
        )["policyReconciliation"]["mc02DeterministicAttainment"]["claims"]
        self.assertTrue(rep_conc_tr[0]["simulatedTransferConditionVerified"])
        self.assertFalse(rep_conc_tr[1]["simulatedTransferConditionVerified"])

        # Horizon transfer request: fails closed without 3rd fresh family, succeeds with verified 3rd family
        tr_h_ev = self._transfer_ev(
            t1, t3, objective="B2/N1", recipe="N1-01", branch="short_text", pool=pool_n1,
            changed_dimension="audience", baseline_condition="internal peer note", changed_condition="board presentation",
        )
        rep_h_miss = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[t1, t2], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "tr-main", "pool": pool_n1, "objective": "B2/N1",
                "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                "transferCondition": {"changedDimension": "audience", "superficialTopicSubstitution": False,
                                      "baselineCondition": "internal peer note", "changedCondition": "executive advisory"},
            }],
            educational_horizon=[{
                "pool": pool_n1, "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"],
                "purpose": "transfer", "opportunities": 1,
                "transferCondition": {"changedDimension": "audience", "superficialTopicSubstitution": False,
                                      "baselineCondition": "internal peer note", "changedCondition": "board presentation"},
                "rationale": "Horizon transfer requires 3rd fresh family + verified evidence.",
            }],
            semantic_evidence=[*evs_comp, tr_ev], verify_semantic_evidence=self._verify_ev,
        )
        self.assertFalse(rep_h_miss["educationalHorizon"]["requests"][0]["simulatedTransferConditionVerified"])
        self.assertEqual(rep_h_miss["educationalHorizon"]["requests"][0]["simulatedMissingFreshFamilies"], 1)

        rep_h_ok = foundation_text.reconcile_curriculum_targets(
            self.targets, memberships=self.memberships, ledger=self.ledger,
            inventory=[t1, t2, t3], inventory_scope="TEST_ONLY", verify_inventory=lambda **kw: True,
            attainment_claims=[{
                "claimId": "tr-main", "pool": pool_n1, "objective": "B2/N1",
                "components": [{"componentId": "c1", "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"]}],
                "transferCondition": {"changedDimension": "audience", "superficialTopicSubstitution": False,
                                      "baselineCondition": "internal peer note", "changedCondition": "executive advisory"},
            }],
            educational_horizon=[{
                "pool": pool_n1, "groupRef": "B2/N1:N1-01:g01", "memberId": self.d_lex["id"],
                "purpose": "transfer", "opportunities": 1,
                "transferCondition": {"changedDimension": "audience", "superficialTopicSubstitution": False,
                                      "baselineCondition": "internal peer note", "changedCondition": "board presentation"},
                "rationale": "Horizon transfer satisfied by 3rd fresh reviewed family.",
            }],
            semantic_evidence=[*evs_comp, t3_ev, tr_ev, tr_h_ev], verify_semantic_evidence=self._verify_ev,
        )
        h_tr = rep_h_ok["educationalHorizon"]["requests"][0]
        self.assertTrue(h_tr["simulatedTransferConditionVerified"])
        self.assertEqual(h_tr["simulatedAdmittedFreshReuse"], 1)
        self.assertEqual(h_tr["missingFreshFamilies"], 1)
        self.assertEqual(h_tr["transferClassification"], "VERIFIED_CHANGED_COMMUNICATIVE_CONDITION")
