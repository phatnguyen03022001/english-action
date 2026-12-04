"""Bounded text Foundation authoring; proposed keys are not learner grades.

Product authority and canonical ledger are independently resolved by the caller.
Every draft remains HOLD until actual editorial and rights evidence is admitted.
"""
from collections import Counter
from copy import deepcopy
from math import ceil

from .contracts import validate_dataset
from .ledger import state_valid
from .spawn import _hash
from .whole_app import validate_whole_app

TEXT_BRANCHES = frozenset({
    ("N1-01", "short_text"), ("N1-01", "fill_blank"),
    ("N2-06", "fill_blank"), ("N2-06", "choice"),
    ("N2-10", "matching_ordering"), ("K2-21", "choice"),
    ("K4-32", "short_text"), ("T2-43", "choice"),
})
_VARIANTS = {"choice": {"single", "multiple"}, "fill_blank": {"typed"},
             "short_text": {"typed"}, "matching_ordering": {"ordering"}}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _strings(values):
    return isinstance(values, list) and bool(values) and all(
        isinstance(v, str) and v.strip() for v in values)


def compare_text_response(answer, response):
    """Compare to the authored key only; no claim of correctness or eligibility."""
    unavailable = {"status": "unavailable"}
    if not isinstance(answer, dict):
        return unavailable
    kind, mode = answer.get("kind"), answer.get("mode")
    if mode not in _VARIANTS.get(kind, set()):
        return unavailable
    if kind == "short_text" and answer.get("reviewMode") == "self_review":
        if (not isinstance(response, str) or not response.strip()
                or not _strings(answer.get("checklist")) or "acceptedValues" in answer):
            return unavailable
        return {"status": "self_review", "checklist": deepcopy(answer["checklist"])}
    normalization = answer.get("normalization")
    def matches(value, accepted):
        if not isinstance(value, str) or not value.strip() or not _strings(accepted):
            raise ValueError
        if normalization == "exact":
            normalize = lambda v: v
        elif normalization == "case_fold":
            normalize = str.casefold
        elif normalization == "trim_case_fold":
            normalize = lambda v: v.strip().casefold()
        else:
            raise ValueError
        return normalize(value) in {normalize(v) for v in accepted}
    try:
        if kind == "choice":
            options, keys = answer["options"], answer["correctKeys"]
            if (not isinstance(options, dict) or not _strings(keys) or not _strings(response)
                    or len(set(response)) != len(response) or not set(response) <= options.keys()
                    or not set(keys) <= options.keys() or len(set(keys)) != len(keys)
                    or not answer["minSelections"] <= len(response) <= answer["maxSelections"]
                    or (mode == "single" and (len(response) != 1 or len(keys) != 1))):
                return unavailable
            matched = set(response) == set(keys)
        elif kind == "fill_blank":
            blanks = answer["blanks"]
            if (not isinstance(blanks, dict) or not blanks or not isinstance(response, dict)
                    or response.keys() != blanks.keys() or answer.get("ambiguity") != "none"
                    or any(b.get("contextAlternatives") for b in blanks.values())):
                return unavailable
            matched = all([matches(response[k], b["acceptedValues"]) for k, b in blanks.items()])
        elif kind == "short_text":
            if answer.get("spelling") != "strict":
                return unavailable
            matched = matches(response, answer["acceptedValues"])
        elif kind == "matching_ordering":
            tokens = answer["tokens"]
            sequences = [answer["sequence"], *answer.get("alternativeSequences", [])]
            if (answer.get("relationMode") != "complete_order" or not isinstance(tokens, dict)
                    or not _strings(response) or Counter(response) != Counter(tokens.keys())
                    or any(not _strings(seq) or Counter(seq) != Counter(tokens.keys()) for seq in sequences)):
                return unavailable
            matched = any([tokens[k] for k in response] == [tokens[k] for k in seq] for seq in sequences)
        else:
            return unavailable
    except (KeyError, TypeError, ValueError, AttributeError):
        return unavailable
    return {"status": "key_match" if matched else "key_mismatch"}


def produce_text_cohort(briefs, *, ledger, lexical_schemas, schemas, authority):
    """Materialize exact revision-bound core/AnswerSpec drafts, never publish."""
    _require(state_valid(ledger) and validate_dataset(
        ledger["records"], lexical_schemas, publication=False, publication_issue_limit=0)["valid"],
        "INVALID_LEDGER")
    index = {r["_id"]: {**r, "revision": r.get("revision", 1)} for r in ledger["records"]}
    _require(isinstance(briefs, list) and bool(briefs), "EMPTY_COHORT")
    drafts, ids = [], set()
    for brief in briefs:
        b = deepcopy(brief)
        recipe, objective, response = b["recipe"], b["objective"], b["response"]
        kind, mode = response["interactionKind"], response["variant"]
        _require((recipe, kind) in TEXT_BRANCHES and mode in _VARIANTS[kind], "DEFERRED_BRANCH")
        _require(objective in authority.objectives and
                 (recipe, kind) in authority.objectives[objective].supported and
                 (recipe, kind) not in authority.objectives[objective].incompatible, "OBJECTIVE_MISMATCH")
        _require(type(b["revision"]) is int and b["revision"] >= 1
                 and type(b["correctionRoundsUsed"]) is int and 0 <= b["correctionRoundsUsed"] <= 2
                 and b["role"] in ("practice", "independent"), "INVALID_DRAFT_LINEAGE")
        _require(all(isinstance(b[k], str) and b[k].strip() for k in
                     ("candidateId", "itemId", "answerId", "construct", "explanationVi", "sourceRef")),
                 "INVALID_BRIEF")
        for key in ("candidateId", "itemId", "answerId"):
            _require(b[key] not in ids, "DUPLICATE_COHORT_ID")
            ids.add(b[key])
        _require(isinstance(b["knowledge"], list) and bool(b["knowledge"]), "EMPTY_KNOWLEDGE")
        bindings, seen = [], set()
        for dep in b["knowledge"]:
            identifier = dep["id"]
            target = index.get(identifier)
            _require(target is not None and identifier not in seen
                     and target.get("lifecycleStatus") == "active"
                     and target["revision"] == dep["revision"] and _hash(target) == dep["recordDigest"],
                     "STALE_KNOWLEDGE_BINDING")
            seen.add(identifier)
            bindings.append({"ref": {"scope": "canonical", "targetKind": identifier.split("_",1)[0],
                                     "id": identifier, "revision": dep["revision"]},
                             "recordDigest": dep["recordDigest"], "role": dep["role"]})
        # Include every canonical dependency of an instructional root, including
        # nested evidence links. Only roots carry direct instructional roles.
        def references(value):
            if isinstance(value, dict):
                for v in value.values():
                    yield from references(v)
            elif isinstance(value, list):
                for v in value:
                    yield from references(v)
            elif isinstance(value, str) and value in index:
                yield value
        pending = sorted(seen)
        while pending:
            identifier = pending.pop()
            for target_id in sorted(set(references(index[identifier])) - seen):
                target = index[target_id]
                _require(target.get("lifecycleStatus") == "active", "INACTIVE_KNOWLEDGE_CLOSURE")
                seen.add(target_id)
                pending.append(target_id)
                bindings.append({"ref": {"scope": "canonical", "targetKind": target_id.split("_",1)[0],
                                         "id": target_id, "revision": target["revision"]},
                                 "recordDigest": _hash(target), "role": "Optional Enrichment"})
        rev, provenance = b["revision"], {"sourceRef": b["sourceRef"]}
        item = {"kind": "foundation_item", "schemaVersion": 1, "id": b["itemId"], "revision": rev,
                "lifecycle": {"state": "current"}, "provenance": provenance,
                "prompt": b["prompt"], "sources": [{"binding": "embedded", "content": b["stimulus"],
                                                       "provenance": provenance}],
                "response": response, "answerSpecRef": {"id": b["answerId"], "revision": rev},
                "recipeCode": recipe, "primaryCompetency": recipe[:2],
                "objectiveRefs": [{"competency": recipe[:2], "productRef": {
                    "owner": "english", "sourcePath": authority.objective_path,
                    "sourceCommit": authority.source_commit, "locator": objective}}],
                "knowledgeOperation": b["construct"], "knowledgeBindings": bindings,
                "dependencies": [d["ref"] for d in bindings]}
        spec = {"kind": "answer_spec", "schemaVersion": 1, "id": b["answerId"], "revision": rev,
                "itemRef": {"scope": "canonical", "targetKind": "foundation_item",
                            "id": b["itemId"], "revision": rev},
                "response": response, "sourceBindings": [{"binding": "embedded", "itemRevision": rev}],
                "provenance": provenance, "answer": b["answer"], "explanationVi": b["explanationVi"]}
        validation = validate_whole_app([item, spec], schemas=schemas,
            canonical_records=tuple(index[k] for k in sorted(seen)), trusted_foundation_authorities=(authority,))
        _require(validation["status"] == "PASS", str(validation["diagnostics"]))
        draft = {"candidateId": b["candidateId"], "revision": rev, "recipe": recipe,
                 "objective": objective, "construct": b["construct"], "role": b["role"],
                 "records": [item, spec], "provenance": b["provenance"],
                 "dependencies": [{"id": x["ref"]["id"], "revision": x["ref"]["revision"],
                                   "recordDigest": x["recordDigest"], "role": x["role"]} for x in bindings],
                 "correctionRoundsUsed": b["correctionRoundsUsed"], "validation": validation,
                 "status": "HOLD", "publicationEligible": False}
        draft["snapshotDigest"] = _hash(draft)
        drafts.append(draft)
    return drafts


def allocate_demand(pools):
    """Minimum family slots; reuse only distinct admitted, unexposed identities.

    Caller resolves evidence and curriculum membership. No assumed yield or reserve.
    """
    used, results = set(), []
    for pool in pools:
        demand, per_family = pool["opportunities"], pool["opportunitiesPerFamily"]
        _require(type(demand) is int and demand >= 0 and type(per_family) is int and per_family > 0,
                 "INVALID_DEMAND")
        slots = ceil(demand / per_family)
        available = sorted(set(pool["eligibleFamilyIds"]) - used)[:slots]
        used.update(available)
        results.append({"pool": pool["pool"], "targetFamilies": slots,
                        "reusedFamilyIds": available, "missingFamilies": slots-len(available)})
    return results
