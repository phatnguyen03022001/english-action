"""Bounded text Foundation authoring; proposed keys are not learner grades.

Product authority and canonical ledger are independently resolved by the caller.
Every draft remains HOLD until actual editorial and rights evidence is admitted.
"""
from collections import Counter, deque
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
        elif normalization == "sentence_form":
            def normalize(v):
                # Approved only for explicitly unassessed orthographic formatting:
                # no punctuation stripping inside the sentence or spelling edits.
                v = " ".join(v.split()).replace("’", "'").casefold()
                return v[:-1].rstrip() if v.endswith(".") else v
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


# Roles are for direct educational use only. Lexical entry identities, source
# observations and evidence records remain technical references.
_INSTRUCTIONAL = frozenset(("sns", "frm", "fam", "mrf", "ety", "top", "con", "col", "eqv", "rel", "mwe"))
_ROLES = frozenset(("Required", "Strongly Recommended", "Receptive Exposure", "Optional Enrichment"))


def independent_family_valid(recipe, answer, family):
    return (isinstance(family, dict) and
            all(isinstance(family.get(k), str) and family[k].strip()
                for k in ("solutionFamily", "stimulusFamily"))
            and family.get("conditions") == "unassisted_closed"
            and answer.get("reviewMode") != "self_review"
            and not (recipe == "N1-01" and answer.get("kind") == "fill_blank"))


def produce_text_cohort(briefs, *, ledger, lexical_schemas, schemas, authority, historical=False):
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
        _require(b["answer"].get("normalization") != "sentence_form" or
                 (recipe=="K4-32" and kind=="short_text" and b["answer"].get("reviewMode")!="self_review"),
                 "NORMALIZATION_SCOPE_INVALID")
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
        _require(historical or b["role"] != "independent" or
                 independent_family_valid(recipe, b["answer"], b.get("family")), "INDEPENDENT_FAMILY_INVALID")
        bindings, seen, closure = [], set(), []
        for dep in [*b["knowledge"], *([] if historical else b.get("technicalDependencies", []))]:
            identifier = dep["id"]
            target = index.get(identifier)
            _require(target is not None and identifier not in seen
                     and target.get("lifecycleStatus") == "active"
                     and target["revision"] == dep["revision"] and _hash(target) == dep["recordDigest"],
                     "STALE_KNOWLEDGE_BINDING")
            seen.add(identifier)
            prefix = identifier.split("_",1)[0]
            ref = {"scope": "canonical", "targetKind": prefix, "id": identifier, "revision": dep["revision"]}
            entry = {"ref": ref, "recordDigest": dep["recordDigest"]}
            direct = historical or (dep in b["knowledge"] and prefix in _INSTRUCTIONAL)
            if direct:
                _require(dep.get("role") in _ROLES, "INSTRUCTIONAL_ROLE_INVALID")
                bindings.append({**entry, "role": dep["role"]})
            closure.append({**entry, **({"role": dep["role"]} if direct else {})})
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
                entry = {"ref": {"scope": "canonical", "targetKind": target_id.split("_",1)[0],
                                 "id": target_id, "revision": target["revision"]},
                         "recordDigest": _hash(target)}
                if historical:
                    entry["role"] = "Optional Enrichment"
                    bindings.append(entry)
                closure.append(entry)
        _require(bool(bindings), "EMPTY_INSTRUCTIONAL_KNOWLEDGE")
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
                "dependencies": [d["ref"] for d in closure]}
        if not historical:
            item["knowledgeBindingVersion"] = 2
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
                                   "recordDigest": x["recordDigest"],
                                   **({"role":x["role"]} if "role" in x else {})} for x in closure],
                 "correctionRoundsUsed": b["correctionRoundsUsed"], "validation": validation,
                 "status": "HOLD", "publicationEligible": False}
        if not historical:
            draft["contractVersion"] = "foundation-text/v2"
            if "family" in b:
                draft["family"] = deepcopy(b["family"])
        draft["snapshotDigest"] = _hash(draft)
        drafts.append(draft)
    return drafts


def group_exposure_families(admitted_families):
    """Group independently admitted family equivalences, including transitive overlap.

    This is capacity accounting, not a semantic equivalence classifier. Input
    must already be use-eligible and group membership independently reviewed.
    Unknown grouping cannot contribute supply.
    """
    parent, seen = {}, {}
    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    for row in admitted_families:
        fid = row["familyId"]
        _require(isinstance(fid,str) and fid and fid not in parent, "FAMILY_ID_CONFLICT")
        parent[fid] = fid
        for field in ("solutionFamily","stimulusFamily"):
            value = row[field]
            _require(isinstance(value,str) and value.strip(), "FAMILY_EQUIVALENCE_UNVERIFIED")
            key=(field,value)
            if key in seen:
                a,b=sorted((root(fid),root(seen[key])))
                parent[b]=a
            else:
                seen[key]=fid
    return {key:root(key) for key in sorted(parent)}


def allocate_demand(pools, *, capacity_groups=None):
    """Maximum compatible reusable capacity, with deterministic priority tie-breaks.

    Input eligibleFamilyIds are independently admitted *capacity* identities,
    not item IDs, and already filtered for role, rights, exposure and scheduling.
    Optional trusted capacity_groups maps equivalent item/family IDs to their
    shared solution/stimulus exposure component. Missing mappings are excluded.
    """
    limits, options, priorities = {}, {}, {}
    for pool in pools:
        name, demand, per_family = pool["pool"], pool["opportunities"], pool["opportunitiesPerFamily"]
        _require(isinstance(name, str) and name and name not in limits
                 and type(demand) is int and demand >= 0
                 and type(per_family) is int and per_family > 0
                 and (pool.get("role") != "independent" or per_family == 1), "INVALID_DEMAND")
        priority = pool.get("priority", 0)
        _require(type(priority) is int, "INVALID_PRIORITY")
        priorities[name] = priority
        ids = pool["eligibleFamilyIds"]
        _require(isinstance(ids, list) and all(isinstance(v, str) and v for v in ids), "INVALID_SUPPLY")
        limits[name] = ceil(demand / per_family)
        options[name] = sorted(set(ids if capacity_groups is None else
                                   (capacity_groups[v] for v in ids if v in capacity_groups)))
    # Capacitated bipartite augmenting paths. Reassignment preserves already
    # allocated slots in earlier (higher priority) pools, so no greedy shortfall.
    owner = {}
    assigned = {name: set() for name in limits}
    for start in sorted(limits, key=lambda n: (priorities[n], n)):
        while len(assigned[start]) < limits[start]:
            pending, visited, parent = deque([start]), {start}, {}
            seen_families = set()
            free = None
            while pending and free is None:
                pool = pending.popleft()
                for family in options[pool]:
                    if family in seen_families or owner.get(family) == pool:
                        continue
                    seen_families.add(family)
                    parent[family] = pool
                    previous = owner.get(family)
                    if previous is None:
                        free = family
                        break
                    if previous not in visited:
                        visited.add(previous)
                        parent[previous] = family
                        pending.append(previous)
            if free is None:
                break
            family = free
            while True:
                pool = parent[family]
                owner[family] = pool
                assigned[pool].add(family)
                if pool == start:
                    break
                displaced = parent[pool]
                assigned[pool].remove(displaced)
                family = displaced
    return [{"pool": p["pool"], "targetFamilies": limits[p["pool"]],
             "reusedFamilyIds": sorted(assigned[p["pool"]]),
             "missingFamilies": limits[p["pool"]]-len(assigned[p["pool"]])} for p in pools]
