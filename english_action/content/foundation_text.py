"""Bounded text Foundation authoring; proposed keys are not learner grades.

Product authority and canonical ledger are independently resolved by the caller.
Every draft remains HOLD until actual editorial and rights evidence is admitted.
"""
from collections import Counter, deque
from copy import deepcopy
from difflib import SequenceMatcher
from math import ceil

from .contracts import validate_dataset
from .ledger import state_valid
from .spawn import _hash
from .whole_app import validate_whole_app
from .whole_app_semantics import reviewed_blank_sets

# Frozen legacy materialization surface; expanded drafts use reviewed authority.
TEXT_BRANCHES = frozenset({
    ("N1-01", "short_text"), ("N1-01", "fill_blank"),
    ("N2-06", "fill_blank"), ("N2-06", "choice"),
    ("N2-10", "matching_ordering"), ("K2-21", "choice"),
    ("K4-32", "short_text"), ("T2-43", "choice"),
})
_LEGACY_VARIANTS = {"choice": {"single", "multiple"}, "fill_blank": {"typed"},
                    "short_text": {"typed"}, "matching_ordering": {"ordering"}}
_VARIANTS = {"choice": {"single", "multiple", "position_set"},
             "fill_blank": {"typed", "dropdown", "drag_drop"},
             "short_text": {"typed"}, "matching_ordering": {"ordering", "matching"},
             "extended_text": {"open"}, "speech_response": {"recorded"}}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _strings(values):
    return isinstance(values, list) and bool(values) and all(
        isinstance(v, str) and v.strip() for v in values)


def _dictation_words(text):
    text = text.strip()
    # Only sentence-initial case and sentence-terminal punctuation are exempt.
    return (text[:1].lower() + text[1:]).rstrip(".!?").rstrip()


def _dictation_diff(reference, actual):
    """One descriptive alignment, never fractional or exam credit."""
    left, right = reference.split(), actual.split()
    return [{"operation": tag, "expected": left[a:b], "actual": right[c:d]}
            for tag, a, b, c, d in SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
            if tag != "equal"]


def compare_text_response(answer, response):
    """Compare to the authored key only; no claim of correctness or eligibility."""
    unavailable = {"status": "unavailable"}
    if not isinstance(answer, dict):
        return unavailable
    kind, mode = answer.get("kind"), answer.get("mode")
    if mode not in _VARIANTS.get(kind, set()):
        return unavailable
    if kind == "extended_text" or (kind == "short_text" and answer.get("reviewMode") == "self_review"):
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
        elif normalization == "dictation_words":
            normalize = _dictation_words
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
            if (not isinstance(options, dict) or not _strings(keys)
                    or not set(keys) <= options.keys() or len(set(keys)) != len(keys)
                    or not answer["minSelections"] <= len(keys) <= answer["maxSelections"]):
                return unavailable
            if mode == "position_set":
                positions = answer["positions"]
                expected = {p["key"]: p["correctOptionKey"] for p in positions}
                if (len(expected) != len(positions) or len(positions) != len(keys)
                        or set(expected.values()) != set(keys)
                        or not isinstance(response, dict) or response.keys() != expected.keys()
                        or not set(response.values()) <= options.keys()
                        or (answer["optionReuse"] == "forbidden"
                            and len(set(response.values())) != len(response))):
                    return unavailable
                matched = response == expected
            else:
                if (not _strings(response) or len(set(response)) != len(response)
                        or not set(response) <= options.keys()
                        or not answer["minSelections"] <= len(response) <= answer["maxSelections"]
                        or (mode == "single" and (len(response) != 1 or len(keys) != 1))):
                    return unavailable
                matched = set(response) == set(keys)
        elif kind == "fill_blank":
            blanks = answer["blanks"]
            if (not isinstance(blanks, dict) or not blanks or not isinstance(response, dict)
                    or response.keys() != blanks.keys() or answer.get("ambiguity") != "none"):
                # Natural-language conditions have no deterministic resolution
                # contract. Authoring may retain them; keyed comparison cannot.
                return unavailable
            if "acceptedResponseSets" in answer:
                sets = reviewed_blank_sets(answer)
                if sets is None:
                    return unavailable
                if mode == "typed":
                    matched = any(all([matches(response[k], [row[k]]) for k in blanks]) for row in sets)
                else:
                    if (not set(response.values()) <= answer["options"].keys()
                            or (answer["optionReuse"] == "forbidden" and len(set(response.values())) != len(response))):
                        return unavailable
                    matched = response in sets
            elif any(b.get("contextAlternatives") for b in blanks.values()):
                return unavailable
            elif mode == "typed":
                matched = all([matches(response[k], b["acceptedValues"]) for k, b in blanks.items()])
            else:
                options = answer["options"]
                if (not isinstance(options, dict) or not set(response.values()) <= options.keys()
                        or any(not _strings(b["acceptedOptionIds"])
                               or not set(b["acceptedOptionIds"]) <= options.keys() for b in blanks.values())
                        or (answer["optionReuse"] == "forbidden"
                            and len(set(response.values())) != len(response))):
                    return unavailable
                matched = all(response[k] in b["acceptedOptionIds"] for k, b in blanks.items())
        elif kind == "short_text":
            if answer.get("spelling") != "strict" or not isinstance(response, str):
                return unavailable
            if "wordCount" in answer:
                bounds = answer["wordCount"]
                if not bounds.get("minimum", 0) <= len(response.split()) <= bounds["maximum"]:
                    return unavailable
            matched = matches(response, answer["acceptedValues"])
            if normalization == "dictation_words":
                actual = _dictation_words(response)
                reference = actual if matched else _dictation_words(answer["acceptedValues"][0])
                return {"status": "key_match" if matched else "key_mismatch",
                        "wordDiff": _dictation_diff(reference, actual),
                        "reference": reference, "actual": actual,
                        "limitation": "Text alignment only; no acoustic, semantic or partial-credit judgment."}
        elif kind == "matching_ordering":
            tokens = answer["tokens"]
            relation = answer.get("relationMode")
            if not isinstance(tokens, dict):
                return unavailable
            if mode == "matching" and relation == "pairing":
                rows = answer["relations"]
                expected = {row["from"]: row["to"] for row in rows}
                if (not expected or len(expected) != len(rows)
                        or not (expected.keys() | set(expected.values())) <= tokens.keys()
                        or not isinstance(response, dict) or response.keys() != expected.keys()
                        or not set(response.values()) <= tokens.keys()
                        or (answer["optionReuse"] == "forbidden" and
                            (len(set(expected.values())) != len(expected)
                             or len(set(response.values())) != len(response)))):
                    return unavailable
                matched = response == expected
            elif mode == "ordering" and relation == "complete_order":
                sequences = [answer["sequence"], *answer.get("alternativeSequences", [])]
                if (not _strings(response) or Counter(response) != Counter(tokens.keys())
                        or any(not _strings(seq) or Counter(seq) != Counter(tokens.keys()) for seq in sequences)):
                    return unavailable
                matched = any([tokens[k] for k in response] == [tokens[k] for k in seq] for seq in sequences)
            else:
                # A policy reference is not proof of an authorized partial-credit rule.
                return unavailable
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
            and answer.get("kind") not in ("extended_text", "speech_response")
            and not (answer.get("kind") == "fill_blank" and
                     (answer.get("ambiguity") != "none" or ((any(b.get("contextAlternatives") for b in answer.get("blanks", {}).values())
                       or "acceptedResponseSets" in answer) and reviewed_blank_sets(answer) is None)))
            and answer.get("relationMode") != "adjacency"
            and not (recipe == "N1-01" and answer.get("kind") == "fill_blank"))


def _materialize_sources(brief, recipe_contract, kind, item_ref, shared_index):
    """Prepare sources and not-generated media specs using existing DATA-03/04."""
    inputs = brief["sourceInputs"]
    _require(isinstance(inputs, list) and bool(inputs), "SOURCE_INPUTS_REQUIRED")
    modes, sources, bindings, extra = [], [], [], []
    for n, source in enumerate(inputs):
        _require(isinstance(source, dict) and
                 set(source) <= {"modality", "content", "sourceRef", "sharedId", "sharedRevision", "mediaSpec"},
                 "SOURCE_INPUT_INVALID")
        modality, content, source_ref = source["modality"], source["content"], source["sourceRef"]
        _require(modality in recipe_contract.source_modes and isinstance(content, dict)
                 and isinstance(source_ref, str) and source_ref.strip(), "SOURCE_MODALITY_MISMATCH")
        content_kinds = {"text": {"text", "segments", "transcript"},
                         "structured_text": {"table", "chart_facts", "diagram_facts"},
                         "audio": {"text", "transcript", "segments"},
                         "image": {"scene", "table", "chart_facts", "diagram_facts"}}
        _require(content.get("kind") in content_kinds[modality], "SOURCE_CONSTRUCT_MISMATCH")
        modes.append(modality)
        provenance = {"sourceRef": source_ref}
        if "sharedId" in source or "sharedRevision" in source:
            _require("sharedId" in source and type(source.get("sharedRevision")) is int
                     and source["sharedRevision"] >= 1, "SHARED_SOURCE_IDENTITY_INVALID")
            ref = {"scope": "canonical", "targetKind": "stimulus",
                   "id": source["sharedId"], "revision": source["sharedRevision"]}
            record = {"kind": "stimulus", "schemaVersion": 1, "id": ref["id"],
                      "revision": ref["revision"], "lifecycle": {"state": "current"},
                      "provenance": provenance, "content": content}
            identity = (ref["id"], ref["revision"])
            _require(identity not in shared_index or shared_index[identity] == record,
                     "SHARED_SOURCE_REVISION_CONFLICT")
            shared_index[identity] = record
            if record not in extra:
                extra.append(record)
            binding = {"binding": "shared", "ref": ref}
            _require(binding not in sources, "DUPLICATE_SHARED_SOURCE")
            sources.append(binding)
            bindings.append(deepcopy(binding))
            media_binding = deepcopy(binding)
        else:
            sources.append({"binding": "embedded", "content": content, "provenance": provenance})
            bindings.append({"binding": "embedded", "itemRevision": item_ref["revision"]})
            media_binding = {"binding": "embedded", "itemRef": item_ref, "sourceIndex": n}
        if modality in ("audio", "image"):
            spec = source.get("mediaSpec")
            _require(isinstance(spec, dict) and not set(spec) & {
                "kind", "schemaVersion", "sourceBinding", "provenance", "assetState",
                "generation", "sourceFacts"}, "MEDIA_SPECIFICATION_REQUIRED_OR_INVALID")
            record = {**deepcopy(spec), "kind": modality + "_source", "schemaVersion": 1,
                      "sourceBinding": media_binding, "provenance": provenance,
                      "assetState": "not_generated"}
            if modality == "audio":
                record["generation"] = "local_edge_tts_authoring_only"
                if brief["recipe"].startswith("N3-"):
                    _require(_strings(record.get("sourceCriticalCues"))
                             and isinstance(record.get("speakers"), list)
                             and bool(record["speakers"])
                             and all(isinstance(s, dict) and isinstance(s.get("accent"), str)
                                     and s["accent"].strip() for s in record["speakers"]),
                             "ACOUSTIC_TARGET_OR_VARIETY_REQUIRED")
            else:
                record["sourceFacts"] = content
            extra.append(record)
        else:
            _require("mediaSpec" not in source, "UNDECLARED_MEDIA_SPECIFICATION")
    recipe = brief["recipe"]
    if recipe == "T1-40":
        _require(len(inputs) >= 2 and "text" in modes
                 and len({source["sourceRef"] for source in inputs}) == len(inputs)
                 and len({_hash(source["content"]) for source in inputs}) == len(inputs),
                 "DISTINCT_SYNTHESIS_SOURCES_REQUIRED")
    elif recipe == "K3-27":
        _require("text" in modes, "READ_ALOUD_TEXT_REQUIRED")
        # A reference model is optional and must reproduce the supplied text.
        texts = [source["content"] for source in inputs if source["modality"] == "text"]
        _require(len(texts) == 1 and all(source["content"] == texts[0]
                 for source in inputs if source["modality"] == "audio"),
                 "READ_ALOUD_MODEL_SOURCE_MISMATCH")
    elif recipe not in ("N3-11", "N3-12", "K3-31"):
        _require(len(inputs) == 1, "RECIPE_SOURCE_CARDINALITY_INVALID")
    if recipe == "N3-12" and kind == "matching_ordering":
        _require(len(inputs) >= 2, "IPA_MATCHING_SOURCES_REQUIRED")
    scope = ("text_source_preparation" if kind == "speech_response" or
             any(mode in ("audio", "image") for mode in modes) else "text_activity")
    _require(brief.get("qualificationScope", scope) == scope, "QUALIFICATION_SCOPE_MISMATCH")
    return sources, bindings, extra, modes, scope


def produce_text_cohort(briefs, *, ledger, lexical_schemas, schemas, authority, historical=False):
    """Materialize exact revision-bound core/AnswerSpec drafts, never publish."""
    _require(state_valid(ledger) and validate_dataset(
        ledger["records"], lexical_schemas, publication=False, publication_issue_limit=0)["valid"],
        "INVALID_LEDGER")
    index = {r["_id"]: {**r, "revision": r.get("revision", 1)} for r in ledger["records"]}
    _require(isinstance(briefs, list) and bool(briefs), "EMPTY_COHORT")
    drafts, ids, shared_index = [], set(), {}
    for brief in briefs:
        b = deepcopy(brief)
        recipe, objective, response = b["recipe"], b["objective"], b["response"]
        kind, mode = response["interactionKind"], response["variant"]
        expanded = "sourceInputs" in b
        recipe_contract = authority.recipes.get(recipe)
        _require(recipe_contract is not None and kind in recipe_contract.branches
                 and mode in _VARIANTS.get(kind, ()), "PRODUCT_RECIPE_RESPONSE_MISMATCH")
        if expanded:
            _require(not historical and bool(recipe_contract.source_modes), "SOURCE_AUTHORITY_UNVERIFIED")
        else:
            _require((recipe, kind) in TEXT_BRANCHES and mode in _LEGACY_VARIANTS[kind]
                     and "qualificationScope" not in b, "DEFERRED_BRANCH")
        _require(b["answer"].get("normalization") != "sentence_form" or
                 (recipe=="K4-32" and kind=="short_text" and b["answer"].get("reviewMode")!="self_review"),
                 "NORMALIZATION_SCOPE_INVALID")
        _require(b["answer"].get("normalization") != "dictation_words" or
                 (recipe == "K1-16" and kind == "short_text" and expanded),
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
        item_ref = {"scope": "canonical", "targetKind": "foundation_item", "id": b["itemId"], "revision": rev}
        if expanded:
            sources, source_bindings, extra, modes, scope = _materialize_sources(
                b, recipe_contract, kind, item_ref, shared_index)
            _require(b["role"] != "independent" or scope == "text_activity", "INDEPENDENT_MEDIA_USE_INVALID")
            if recipe == "K1-16" and kind == "short_text" and b["answer"].get("normalization") == "dictation_words":
                transcript = next(record["transcript"] for record in extra if record["kind"] == "audio_source")
                _require(_dictation_words(b["answer"]["acceptedValues"][0]) == _dictation_words(transcript),
                         "DICTATION_REFERENCE_TRANSCRIPT_MISMATCH")
        else:
            sources = [{"binding": "embedded", "content": b["stimulus"], "provenance": provenance}]
            source_bindings, extra = [{"binding": "embedded", "itemRevision": rev}], []
        item = {"kind": "foundation_item", "schemaVersion": 1, "id": b["itemId"], "revision": rev,
                "lifecycle": {"state": "current"}, "provenance": provenance,
                "prompt": b["prompt"], "sources": sources,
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
                "itemRef": item_ref,
                "response": response, "sourceBindings": source_bindings,
                "provenance": provenance, "answer": b["answer"], "explanationVi": b["explanationVi"]}
        records = [item, spec, *extra]
        validation = validate_whole_app(records, schemas=schemas,
            canonical_records=tuple(index[k] for k in sorted(seen)), trusted_foundation_authorities=(authority,))
        _require(validation["status"] == "PASS", str(validation["diagnostics"]))
        draft = {"candidateId": b["candidateId"], "revision": rev, "recipe": recipe,
                 "objective": objective, "construct": b["construct"], "role": b["role"],
                 "records": records, "provenance": b["provenance"],
                 "dependencies": [{"id": x["ref"]["id"], "revision": x["ref"]["revision"],
                                   "recordDigest": x["recordDigest"],
                                   **({"role":x["role"]} if "role" in x else {})} for x in closure],
                 "correctionRoundsUsed": b["correctionRoundsUsed"], "validation": validation,
                 "status": "HOLD", "publicationEligible": False}
        if not historical:
            draft["contractVersion"] = "foundation-text/v2"
            if "family" in b:
                draft["family"] = deepcopy(b["family"])
        if expanded:
            draft["qualificationScope"] = scope
            draft["sourceModalities"] = modes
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


def allocate_multimodal_targets(plan, *, authority):
    """Project conditional media *requirements*, not unique assets, from TASK 03.

    The caller supplies independently resolved Product authority. No source
    identity, acoustic realization, image classification or eligibility is
    invented by this projection.
    """
    from .foundation_authority import index_foundation_authorities

    _require(index_foundation_authorities((authority,)).get(authority.source_commit) is not None
             and plan["sourceAuthority"]["productCommit"] == authority.source_commit,
             "MULTIMODAL_AUTHORITY_UNVERIFIED")
    pairs = {(r, b) for r, c in authority.recipes.items() for b in c.branches}
    catalog = {(b["recipe"], b["branch"]): b for b in plan["recipeBranches"]}
    _require(len(catalog) == len(plan["recipeBranches"]) and set(catalog) == pairs,
             "MULTIMODAL_CATALOG_MISMATCH")
    supported = {pair: {o for o, c in authority.objectives.items()
                       if pair in c.supported - c.incompatible} for pair in pairs}

    def modes_valid(pair, mode):
        modes = mode.split("+")
        recipe, branch = pair
        if not set(modes) <= authority.recipes[recipe].source_modes:
            return False
        if recipe == "T1-40":
            return len(modes) >= 2 and "text" in modes
        if recipe == "K3-27":
            return modes.count("text") == 1 and set(modes) <= {"text", "audio"}
        if recipe == "N3-12" and branch == "matching_ordering":
            return len(modes) >= 2 and set(modes) == {"audio"}
        return len(modes) == 1 or (recipe in ("N3-11", "N3-12", "K3-31")
                                   and all(m == "audio" for m in modes))

    def modality(modes, medium):
        has = [medium in mode.split("+") for mode in modes]
        return ("REQUIRED" if has and all(has) else "OPTIONAL" if any(has)
                else "NOT_APPLICABLE")

    branches, path_modes = [], {}
    for pair, row in sorted(catalog.items()):
        _require(set(row["positiveObjectiveRefs"]) == supported[pair]
                 and (row["disposition"] == "PRODUCT_AUTHORITY_BLOCKED") == (not supported[pair]),
                 "MULTIMODAL_BRANCH_AUTHORITY_MISMATCH")
        paths = []
        for path in row["technicalPaths"]:
            mode = path["sourceMode"]
            _require(modes_valid(pair, mode), "MULTIMODAL_SOURCE_MODE_MISMATCH")
            if path["technicalDisposition"].startswith("BLOCKED"):
                _require(path["representativeObjective"] not in supported[pair],
                         "MULTIMODAL_BLOCKED_PATH_MISMATCH")
                continue
            _require(path["representativeObjective"] in supported[pair]
                     and path["technicalDisposition"] in (
                         "text_activity: PASS; HOLD", "text_source_preparation: PASS; HOLD"),
                     "MULTIMODAL_PATH_AUTHORITY_MISMATCH")
            paths.append({"objective": path["representativeObjective"], "sourceMode": mode,
                          "audio": "REQUIRED" if "audio" in mode.split("+") else "NOT_APPLICABLE",
                          "image": "REQUIRED" if "image" in mode.split("+") else "NOT_APPLICABLE"})
        _require(bool(paths) == bool(supported[pair]), "MULTIMODAL_PATH_MISSING")
        modes = sorted({p["sourceMode"] for p in paths})
        path_modes[pair] = set(modes)
        recording = ("NOT_APPLICABLE" if not paths or pair[1] != "speech_response"
                     else "OPTIONAL" if pair[0] == "K3-27" else "REQUIRED")
        branches.append({"recipe": pair[0], "branch": pair[1], "blocked": not paths,
                         "positiveObjectiveRefs": sorted(supported[pair]),
                         "modalities": {"text": "REQUIRED" if paths else "NOT_APPLICABLE",
                                        "audio": modality(modes, "audio"),
                                        "image": modality(modes, "image")},
                         "learnerRecording": recording, "paths": paths})

    operations = {o["operationId"]: o for o in plan["operations"]}
    _require(len(operations) == len(plan["operations"]), "MULTIMODAL_OPERATION_DUPLICATE")
    knowledge = plan["knowledgeRequirements"]
    types = {
        "lexical": ("OPTIONAL", "OPTIONAL", "Reviewed form/pronunciation or sense-specific visual meaning; contextual anchor where needed."),
        "collocation": ("OPTIONAL", "OPTIONAL", "Only a reviewed actual phrase or meaning-bearing situation, not a pattern template."),
        "contextual": ("OPTIONAL", "OPTIONAL", "Use a reviewed situation or spoken example if it conveys the selected operation."),
        "discourse": ("OPTIONAL", "OPTIONAL", "Use a reviewed passage/dialogue or meaningful relationship; audible/visual construct requires its actual stimulus."),
        "grammatical": ("OPTIONAL", "OPTIONAL", "Use a concrete reviewed example or useful relationship illustration, not every abstract rule."),
        "morphological": ("OPTIONAL", "OPTIONAL", "Select a real form or meaningful contrast; no synthetic pronunciation of a template."),
        "numerical": ("OPTIONAL", "OPTIONAL", "Reviewed spoken values or factual graphics when meaningful; keep units and values exact."),
        "orthographic": ("OPTIONAL", "NOT_APPLICABLE", "Only use audio for a separately justified sound/spelling operation; no image as spelling answer cue."),
        "phonological": ("OPTIONAL", "NOT_APPLICABLE", "Actual audio REQUIRED for audible contrast, stress, prosody or model use; IPA alone is not acoustic evidence."),
        "pragmatic": ("OPTIONAL", "OPTIONAL", "Reviewed situation, dialogue or contrast where the intended function remains identifiable."),
        "semantic": ("OPTIONAL", "OPTIONAL", "Sense-specific illustration only if useful and reliable; abstract/nonvisual meanings may be NONE."),
    }
    _require({k["type"] for k in knowledge.values()} <= set(types), "MULTIMODAL_KNOWLEDGE_TYPE_UNKNOWN")
    dimensions = ("byLevel", "byCompetency", "byRecipe", "byBranch", "bySourceMode", "byCohort")
    amounts = ("exerciseFamilySlots", "textSourceBindingSlots", "requiredAudioSourceBindings",
               "requiredImageSourceBindings", "familiesWithRequiredAudio", "familiesWithRequiredImage",
               "learnerSpeechFamilySlots", "optionalReferenceAudioFamilySlots",
               "audioAlternativeFamilySlots", "imageAlternativeFamilySlots")
    sums = {d: {} for d in dimensions}
    sums["all"] = dict.fromkeys(amounts, 0)
    knowledge_groups = {d: {} for d in dimensions if d != "bySourceMode"}
    operation_rows = []

    def keys_for(op):
        return (op["objective"].split("/")[0], authority.objectives[op["objective"]].competency,
                op["recipe"], op["recipe"] + "/" + op["branch"], op["sourceMode"], op["cohort"])

    for key, op in operations.items():
        pair = (op["recipe"], op["branch"])
        _require(pair in pairs and op["objective"] in supported[pair]
                 and op["sourceMode"] in path_modes[pair] and modes_valid(pair, op["sourceMode"]),
                 "MULTIMODAL_OPERATION_AUTHORITY_MISMATCH")
        refs = {u["knowledgeRef"] for u in op["knowledgeUses"]}
        _require(bool(refs) and refs <= set(knowledge), "MULTIMODAL_KNOWLEDGE_TARGET_MISMATCH")
        for dimension, value in zip(dimensions, keys_for(op), strict=True):
            if dimension in knowledge_groups:
                knowledge_groups[dimension].setdefault(value, set()).update(refs)

    for pair, row in catalog.items():
        _require(set(row["selectedOperationIds"]) == {k for k, o in operations.items()
                 if (o["recipe"], o["branch"]) == pair}, "MULTIMODAL_OPERATION_INDEX_MISMATCH")
    seen_pools = set()
    for pool in plan["pools"]:
        _require(pool["pool"] not in seen_pools and pool["operationId"] in operations,
                 "MULTIMODAL_POOL_MISMATCH")
        seen_pools.add(pool["pool"])
        op = operations[pool["operationId"]]
        pair = (op["recipe"], op["branch"])
        modes = op["sourceMode"].split("+")
        n = pool["targetWithReserve"]
        _require(type(n) is int and n >= 0, "MULTIMODAL_POOL_QUANTITY_INVALID")
        # Optional alternative is a possible *replacement* path, not additional
        # demand. Only count alternatives represented at the same objective.
        alternatives = {p["sourceMode"] for b in branches
                        if (b["recipe"], b["branch"]) == pair for p in b["paths"]
                        if p["objective"] == op["objective"]}
        metrics = dict(zip(amounts, (
            n, n * sum(m in ("text", "structured_text") for m in modes),
            n * modes.count("audio"), n * modes.count("image"),
            n if "audio" in modes else 0, n if "image" in modes else 0,
            n if pair[1] == "speech_response" else 0,
            n if pair[0] == "K3-27" and "audio" not in modes else 0,
            n if "audio" not in modes and pair[0] != "K3-27" and
                 any("audio" in m.split("+") for m in alternatives) else 0,
            n if "image" not in modes and any("image" in m.split("+") for m in alternatives) else 0,
        ), strict=True))
        operation_rows.append({"pool": pool["pool"], "operationId": op["operationId"],
                               "sourceMode": op["sourceMode"], **metrics})
        for k, v in metrics.items():
            sums["all"][k] += v
        for dimension, value in zip(dimensions, keys_for(op), strict=True):
            target = sums[dimension].setdefault(value, dict.fromkeys(amounts, 0))
            for k, v in metrics.items():
                target[k] += v
    _require(sums["all"]["exerciseFamilySlots"] == plan["quantities"]["all"]["targetWithReserve"],
             "MULTIMODAL_DEMAND_TOTAL_MISMATCH")

    def summarize(refs):
        records = set()
        for ref in refs:
            bound = knowledge[ref]["draftBindings"]
            for record in ([r for group in bound.values() for r in group]
                           if isinstance(bound, dict) else bound):
                records.add((record["id"], record["revision"]))
        return {"distinctRequirements": len(refs), "byType": dict(sorted(
                    Counter(knowledge[k]["type"] for k in refs).items())),
                "knownDraftRecordRevisions": len(records),
                "canonicalRecordTarget": None,
                "lexicalSensePlanningCandidates": sum(knowledge[k]["type"] == "lexical" for k in refs),
                "lexicalFormPlanningCandidates": sum(len(set(knowledge[k].get("requiredForms", ())))
                                                     for k in refs if knowledge[k]["type"] == "lexical"),
                "imageClassificationCounts": {"DIRECT": None, "CONTEXTUAL": None, "NONE": None}}

    cohort_refs = {c["cohort"]: set(c["knowledgeRefs"]) for c in plan["cohorts"]}
    _require(set(cohort_refs) == set(knowledge_groups["byCohort"])
             and all(refs == knowledge_groups["byCohort"][c] for c, refs in cohort_refs.items()),
             "MULTIMODAL_COHORT_KNOWLEDGE_MISMATCH")
    first = plan["firstCohort"]
    _require(set(first["knowledgeRefs"]) == cohort_refs["01"], "MULTIMODAL_FIRST_COHORT_MISMATCH")
    pools = {p["pool"]: p for p in plan["pools"]}
    result = {
        "status": "CONDITIONAL_REQUIREMENT_PROJECTION_NOT_PRODUCTION_ORDER",
        "productCommit": authority.source_commit, "branches": branches,
        "quantities": sums, "poolRequirements": operation_rows,
        "knowledge": {"all": summarize(set(knowledge)), **{
            d: {key: summarize(refs) for key, refs in sorted(groups.items())}
            for d, groups in knowledge_groups.items()},
            "selectionRules": {k: {"text": "REQUIRED", "audio": a, "image": i, "selection": rule}
                               for k, (a, i, rule) in types.items()}},
        "learningContent": {
            "types": {
                "example": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "OPTIONAL"},
                "passage": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "OPTIONAL"},
                "dialogue": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "OPTIONAL"},
                "explanation": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "OPTIONAL"},
                "scenario": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "OPTIONAL"},
                "structured_facts": {"text": "REQUIRED", "audio": "OPTIONAL", "image": "OPTIONAL"}},
            "selection": "Select actual source type and identity before authoring. Required media derives from selected consumer construct; optional enrichment must not disclose an assessed answer. Shared sources count once by compatible specification, not once per exercise.",
            "uniqueSourceTargets": None,
            "byTypeTargets": None},
        "imageSelection": {"DIRECT": "Clear direct depiction of exact intended sense or facts.",
                           "CONTEXTUAL": "Reviewed context/example and explicit semantic anchor required.",
                           "NONE": "No reliable/useful visual representation; no generation request.",
                           "origin": "AI pre-generated unless reviewed exact factual data graphic qualifies for deterministic static PNG/SVG."},
        "assetDemand": {"uniqueProductionSpecifications": None, "uniqueAudioSpecifications": None,
                        "uniqueImageSpecifications": None, "uniqueAudioUtterances": None,
                        "minimumAudioUtteranceBindingSlotsBeforeReuse": sums["all"]["requiredAudioSourceBindings"],
                        "aiImageTargets": None, "deterministicImageTargets": None,
                        "eligibleReusableAssets": None, "creditedEligibleAssets": 0,
                        "missingSpecifications": None, "missingAssets": None,
                        "countBoundary": "Source binding slots are conditional consumer demands. Audio turns, pronunciation and compatible source membership, image classification and asset evidence must be resolved before unique counts. No asset count inferred from preparation families."},
        "firstCohort": {"knowledge": summarize(cohort_refs["01"]),
                        "knowledgeMediaSelectionTargets": [
                            {"knowledgeRef": key, "knowledgeType": knowledge[key]["type"],
                             "audio": ("OPTIONAL" if knowledge[key]["type"] == "lexical"
                                       else "NOT_APPLICABLE"),
                             "audioFormCandidates": knowledge[key].get("requiredForms", []),
                             "image": ("OPTIONAL" if knowledge[key]["type"] == "lexical"
                                       else "NOT_APPLICABLE"),
                             "imageClassification": "UNRESOLVED" if knowledge[key]["type"] == "lexical" else "NONE",
                             "useBoundary": "Separate learning support only; never a pre-answer cue."}
                            for key in sorted(cohort_refs["01"])],
                        "briefs": [{"briefId": b["briefId"],
                                    "operationId": pools[b["pool"]]["operationId"],
                                    "sourceMode": operations[pools[b["pool"]]["operationId"]]["sourceMode"],
                                    "learningContentType": ("contextual_recall_cue" if operations[pools[b["pool"]]["operationId"]]["recipe"] == "N1-01" else "factual_reading_source"),
                                    "requiredAudio": "audio" in operations[pools[b["pool"]]["operationId"]]["sourceMode"].split("+"),
                                    "requiredImage": "image" in operations[pools[b["pool"]]["operationId"]]["sourceMode"].split("+")}
                                   for b in first["briefs"]],
                        "learningContentBindingSlotsByType": dict(sorted(Counter(
                            "contextual_recall_cue" if operations[pools[b["pool"]]["operationId"]]["recipe"] == "N1-01" else "factual_reading_source"
                            for b in first["briefs"]).items())),
                        "enrichmentRule": "Resolve exact reviewed forms/senses; select useful separate audio/image knowledge uses without exposing recall keys. No additional exercise media demand or cohort authorization."},
    }
    if "targetSelection" in plan:
        _apply_production_target_selections(plan, result, operations, knowledge_groups, keys_for, dimensions)
    return result


def _apply_production_target_selections(plan, result, operations, knowledge_groups, keys_for, dimensions):
    """Resolve explicit Factory planning decisions, without materializing sources/assets.

    Historical plans without targetSelection retain the original projection.
    Planning references are not canonical IDs; producer readiness and use/asset
    verification remain the responsibility of the existing media contracts.
    """
    from collections import defaultdict
    import re

    from .whole_app import select_media_target

    selection = plan["targetSelection"]
    knowledge = plan["knowledgeRequirements"]
    decisions = selection["knowledge"]
    op_decisions = selection["operations"]
    _require(set(decisions) == set(knowledge) and set(op_decisions) == set(operations),
             "TARGET_SELECTION_COVERAGE_MISMATCH")
    _require(selection["status"] == "CONDITIONAL_PLANNING_SPECIFICATIONS_NOT_INVENTORY_OR_PRODUCTION_AUTHORIZATION",
             "TARGET_SELECTION_AUTHORITY_MISMATCH")
    uses = defaultdict(list)
    for op_id, op in operations.items():
        for use in op["knowledgeUses"]:
            uses[use["knowledgeRef"]].append({"operationId": op_id, "role": use["role"]})
    roles = ("Required", "Strongly Recommended", "Receptive Exposure", "Optional Enrichment")
    content_types = set(result["learningContent"]["types"])
    safe_use = "SEPARATE_LEARNING_SUPPORT_NOT_PREANSWER_CUE_OR_HELD_OUT_FAMILY"
    banned_prompt = re.compile(r"\b(vocabulary|flashcard|collection|series|set|batch|sheet|grid|collage|panel)\b",
                               re.IGNORECASE)
    image_demand = {}
    for ref, row in decisions.items():
        target = knowledge[ref]
        _require(row["consumerUses"] == uses[ref] and bool(uses[ref]),
                 "TARGET_SELECTION_CONSUMER_MISMATCH")
        role = min((u["role"] for u in uses[ref]), key=roles.index)
        support = row["support"]
        _require(row["instructionalRole"] == role
                 and row["text"] == {"Receptive Exposure": "NOT_APPLICABLE",
                                     "Optional Enrichment": "OPTIONAL"}.get(role, "REQUIRED")
                 and support["contentType"] in content_types
                 and type(support["conditionalBindingSlots"]) is int
                 and support["conditionalBindingSlots"] == int(role in roles[:2])
                 and all(isinstance(support.get(k), str) and support[k].strip()
                         for k in ("function", "sourceMembership", "acceptance")),
                 "TARGET_SELECTION_KNOWLEDGE_SUPPORT_MISMATCH")
        audio = row["audio"]
        audio_ops = [u["operationId"] for u in uses[ref]
                     if "audio" in operations[u["operationId"]]["sourceMode"].split("+")]
        _require(audio["consumerAudioOperationRefs"] == audio_ops,
                 "TARGET_SELECTION_AUDIO_CONSUMER_MISMATCH")
        forms = target.get("requiredForms", [])
        if forms:
            _require(audio["requirement"] == "OPTIONAL" and audio["selected"] is True
                     and audio["mode"] == "SEPARATE_FORM_REFERENCE"
                     and audio["useBoundary"] == safe_use
                     and [f["form"] for f in audio["formTargets"]] == forms,
                     "TARGET_SELECTION_FORM_MISMATCH")
            form_refs = {(r["id"], r["revision"]) for r in target["draftBindings"]["forms"]}
            for form in audio["formTargets"]:
                _require(form["conditionalSourceRef"] == {"knowledgeRef": ref, "form": form["form"]}
                         and {(r["id"], r["revision"]) for r in form["draftFormRefs"]} <= form_refs
                         and bool(form["preferredLocale"]) and bool(form["missingPrerequisites"])
                         and select_media_target({"consumer": ref, "slot": form["form"], "modality": "audio",
                                                  "requirement": "OPTIONAL", "selected": True})["generationDemand"],
                         "TARGET_SELECTION_PRONUNCIATION_MISMATCH")
        elif audio["mode"] == "VIA_SELECTED_CONSUMER_SOURCE":
            _require(audio["requirement"] == "REQUIRED" and audio["selected"] is True
                     and bool(audio_ops) and audio["acousticTarget"] == target["requirement"]
                     and bool(audio["missingPrerequisites"]),
                     "TARGET_SELECTION_ACOUSTIC_SOURCE_MISMATCH")
        else:
            _require(audio["mode"] == "NO_STANDALONE_AUDIO"
                     and audio["requirement"] == "NOT_APPLICABLE" and audio["selected"] is False
                     and not audio.get("formTargets"),
                     "TARGET_SELECTION_AUDIO_DISPOSITION_INVALID")
        image = row["image"]
        _require(image["consumer"] == ref and image["slot"] == "learning-illustration"
                 and image["modality"] == "image" and image["useBoundary"] == safe_use,
                 "TARGET_SELECTION_IMAGE_USE_MISMATCH")
        checked = select_media_target(image)
        _require(checked["targetValidity"] == "PASS", "TARGET_SELECTION_IMAGE_INVALID")
        image_demand[ref] = checked["generationDemand"]
        if target["type"] == "lexical":
            expected_senses = [{"id": r["id"], "revision": r["revision"]}
                               for r in target["draftBindings"]["senses"]] if forms else []
            _require(image["selected"] is True and image["requirement"] == "OPTIONAL"
                     and image["semanticTarget"] == target["requirement"]
                     and image["senseReference"] == {"planningRef": ref, "draftSenseRefs": expected_senses},
                     "TARGET_SELECTION_SENSE_MISMATCH")
        else:
            _require(image["selected"] is False and image["requirement"] == "NOT_APPLICABLE"
                     and image["classification"] == "NONE", "TARGET_SELECTION_NONLEXICAL_IMAGE_INVALID")
        if image_demand[ref]:
            _require(bool(forms) and image["renderingOrigin"] == "ai_pre_generated"
                     and type(image["requiresPeople"]) is bool
                     and all(isinstance(image.get(k), str) and image[k].strip()
                             for k in ("usageContext", "confusableWith", "decisiveVisualCues",
                                       "sceneDescription", "generationPrompt", "counterfactualContrast"))
                     and not banned_prompt.search(image["generationPrompt"])
                     and image["generationPrompt"].startswith(image["sceneDescription"])
                     and image["generationPrompt"].endswith(
                         "expressive natural pose, distinct character appearance" if image["requiresPeople"]
                         else "object-only scene, no people, no hands")
                     and all(image["acceptance"].get(k) for k in ("semantic", "context", "visual", "source")),
                     "TARGET_SELECTION_IMAGE_BRIEF_INCOMPLETE")
            if image["classification"] == "CONTEXTUAL":
                _require("___" not in image["semanticAnchor"] and "___" in image["maskedAnchor"]
                         and bool(image["contextualAddedValue"]),
                         "TARGET_SELECTION_CONTEXTUAL_ANCHOR_INCOMPLETE")
        else:
            _require(bool(image.get("reason")) and not image.get("generationPrompt"),
                     "TARGET_SELECTION_NONE_HAS_GENERATION_INPUT")

    def summarize_refs(refs, summary):
        typed = [r for r in refs if knowledge[r].get("requiredForms")]
        lexical = [r for r in refs if knowledge[r]["type"] == "lexical"]
        bound, partial, unbound = 0, 0, 0
        for ref in refs:
            target = knowledge[ref]
            bindings = target["draftBindings"]
            if not isinstance(bindings, dict):
                if bindings:
                    bound += 1
                else:
                    unbound += 1
            elif not any(bindings.values()):
                unbound += 1
            elif any(target["missingIdentityOrForm"].values()):
                partial += 1
            else:
                bound += 1
        def classes(keys):
            return {k: sum(decisions[r]["image"]["classification"] == k for r in keys)
                    for k in ("DIRECT", "CONTEXTUAL", "NONE")}
        return {**summary, "imageClassificationCounts": classes(lexical),
                "typedLexicalImageClassificationCounts": classes(typed),
                "contrastOnlyLexicalRequirementKeys": len(lexical) - len(typed),
                "knownCompleteDraftBindingRequirementKeys": bound,
                "partialDraftBindingRequirementKeys": partial,
                "noExactDraftBindingRequirementKeys": unbound,
                "instructionalRoles": dict(sorted(Counter(decisions[r]["instructionalRole"] for r in refs).items())),
                "textDispositions": dict(sorted(Counter(decisions[r]["text"] for r in refs).items())),
                "audioDispositions": dict(sorted(Counter(decisions[r]["audio"]["requirement"] for r in refs).items())),
                "selectedOptionalLexicalAudioFormBindings": sum(
                    len(decisions[r]["audio"].get("formTargets", ())) for r in refs),
                "lexicalAudioFormBindingsWithDraftFormRef": sum(
                    bool(f["draftFormRefs"]) for r in refs for f in decisions[r]["audio"].get("formTargets", ())),
                "lexicalAudioFormBindingsWithoutDraftFormRef": sum(
                    not f["draftFormRefs"] for r in refs for f in decisions[r]["audio"].get("formTargets", ())),
                "sharedAcousticKnowledgeRequirementKeys": sum(
                    decisions[r]["audio"]["mode"] == "VIA_SELECTED_CONSUMER_SOURCE" for r in refs),
                "selectedOptionalAIImageTargets": sum(image_demand[r] for r in refs),
                "conditionalLearningSupportBindingsByType": dict(sorted(Counter(
                    decisions[r]["support"]["contentType"] for r in refs
                    if decisions[r]["support"]["conditionalBindingSlots"]).items()))}

    result["knowledge"]["all"] = summarize_refs(set(knowledge), result["knowledge"]["all"])
    for dimension, groups in knowledge_groups.items():
        for key, refs in groups.items():
            result["knowledge"][dimension][key] = summarize_refs(refs, result["knowledge"][dimension][key])
    result["knowledge"]["canonicalTargetBoundary"] = (
        "Each requirement has an exact planning reference and current admitted draft bindings where available; "
        "resolve embedded claims, missing forms/sense/equivalence, compositional phrases and reviewed identity "
        "reuse before determining distinct canonical record quantities. No new IDs or word-family membership inferred.")

    # Source-binding slots are pre-reuse demand, not a distinct source count.
    totals = defaultdict(Counter)
    groups = {d: defaultdict(Counter) for d in (*dimensions, "byObjective", "byRole")}
    source_counts = result["quantities"]["all"]
    optional_origins = ("ai_pre_generated", "deterministic_static_png_svg")
    for pool, base in zip(plan["pools"], result["poolRequirements"], strict=True):
        op = operations[pool["operationId"]]
        row = op_decisions[pool["operationId"]]
        slots = row["sources"]
        modes = op["sourceMode"].split("+")
        n = pool["targetWithReserve"]
        _require([s["sourceMode"] for s in slots] == modes
                 and [s["slot"] for s in slots] == list(range(1, len(modes) + 1)),
                 "TARGET_SELECTION_SOURCE_SLOT_MISMATCH")
        c = Counter(exerciseFamilySlots=n)
        for s in slots:
            ty, m = s["contentType"], s["sourceMode"]
            units = s["minimumConstituentUnits"]
            _require(ty in content_types and type(units) is int and units > 0
                     and s["text"] == "REQUIRED" and s["image"] == "NOT_APPLICABLE"
                     and s["audio"] == ("REQUIRED" if m == "audio" else "NOT_APPLICABLE")
                     and all(s.get(k) for k in ("sourceRequirement", "membership", "acceptance")),
                     "TARGET_SELECTION_SOURCE_REQUIREMENT_INVALID")
            c["sourceBindings:" + ty] += n
            c["minimumConstituentUnits:" + ty] += n * units
            if m == "audio":
                audio_spec = s["audioSpecification"]
                utterances = s["minimumSynthesisUnits"]
                _require(type(utterances) is int and utterances >= 1
                         and (ty != "dialogue" or utterances >= units)
                         and audio_spec["provider"] == "edge-tts"
                         and audio_spec["execution"] == "LOCAL_AUTHORING_ONLY"
                         and all(audio_spec.get(k) for k in ("assembly", "accentVoice", "requiredInputs")),
                         "TARGET_SELECTION_AUDIO_SPECIFICATION_INVALID")
                c["requiredAudioSourceBindings"] += n
                c["requiredAudioBindings:" + ty] += n
                c["minimumRequiredSynthesisUnitBindings"] += n * utterances
                if utterances > 1:
                    c["minimumRequiredMultiUtteranceAssemblyBindings"] += n
            else:
                c["textSourceBindingSlots"] += n
        _require(c["requiredAudioSourceBindings"] == base["requiredAudioSourceBindings"]
                 and c["textSourceBindingSlots"] == base["textSourceBindingSlots"],
                 "TARGET_SELECTION_SOURCE_DEMAND_MISMATCH")
        if base["optionalReferenceAudioFamilySlots"]:
            a = row["referenceAudio"]
            _require(a["requirement"] == "OPTIONAL" and a["selected"] is True
                     and a["sourceMode"] == "text+audio" and a["minimumSynthesisUnits"] >= 1
                     and bool(a["sourceRequirement"]), "TARGET_SELECTION_REFERENCE_AUDIO_INVALID")
            c["selectedOptionalReferenceAudioBindings"] += n
            c["minimumOptionalReferenceSynthesisUnitBindings"] += n * a["minimumSynthesisUnits"]
        if base["audioAlternativeFamilySlots"]:
            a = row["audioAlternative"]
            _require(a["requirement"] == "OPTIONAL" and a["selected"] is False
                     and a["sourceMode"] == "audio" and bool(a["sourceRequirement"]),
                     "TARGET_SELECTION_AUDIO_ALTERNATIVE_INVALID")
            c["unselectedAudioReplacementSlots"] += n
        if base["imageAlternativeFamilySlots"]:
            v = row["imageAlternative"]
            _require(v["requirement"] == "OPTIONAL" and v["selected"] is False
                     and v["renderingOrigin"] in optional_origins and "image" in v["sourceMode"].split("+")
                     and all(v.get(k) for k in ("semanticTarget", "sourceRequirement", "acceptance")),
                     "TARGET_SELECTION_VISUAL_ALTERNATIVE_INVALID")
            c["unselectedVisualReplacementSlots:" + v["renderingOrigin"]] += n
        feedback = row["feedback"]
        _require(type(feedback["optionalTextModelResponseSelected"]) is bool
                 and bool(feedback["practiceOrIndependent"]) and bool(feedback["selfReview"]),
                 "TARGET_SELECTION_FEEDBACK_INVALID")
        if pool["role"] == "self_review":
            c["selfReviewChecklistBindings"] += n
            if feedback["optionalTextModelResponseSelected"]:
                c["selectedOptionalTextModelResponseBindings"] += n
        else:
            c["postAttemptExplanationBindings"] += n
        totals["all"].update(c)
        for dimension, key in zip(dimensions, keys_for(op), strict=True):
            groups[dimension][key].update(c)
        groups["byObjective"][op["objective"]].update(c)
        groups["byRole"][pool["role"]].update(c)
    total = totals["all"]
    _require(total["exerciseFamilySlots"] == source_counts["exerciseFamilySlots"]
             and total["requiredAudioSourceBindings"] == source_counts["requiredAudioSourceBindings"]
             and total["textSourceBindingSlots"] == source_counts["textSourceBindingSlots"]
             and total["unselectedAudioReplacementSlots"] == source_counts["audioAlternativeFamilySlots"]
             and sum(total["unselectedVisualReplacementSlots:" + k] for k in optional_origins)
                 == source_counts["imageAlternativeFamilySlots"]
             and total["selectedOptionalReferenceAudioBindings"] == source_counts["optionalReferenceAudioFamilySlots"],
             "TARGET_SELECTION_AGGREGATE_MISMATCH")
    for branch in result["branches"]:
        groups["byBranch"][branch["recipe"] + "/" + branch["branch"]]
    def render(c):
        scalar_keys = ("exerciseFamilySlots", "textSourceBindingSlots", "requiredAudioSourceBindings",
                       "minimumRequiredSynthesisUnitBindings", "minimumRequiredMultiUtteranceAssemblyBindings",
                       "selectedOptionalReferenceAudioBindings",
                       "minimumOptionalReferenceSynthesisUnitBindings", "unselectedAudioReplacementSlots",
                       "postAttemptExplanationBindings", "selfReviewChecklistBindings",
                       "selectedOptionalTextModelResponseBindings")
        by_prefix = lambda prefix, keys: {k: c[prefix + ":" + k] for k in sorted(keys)}
        return {**{k: c[k] for k in scalar_keys},
                "exerciseSourceBindingSlotsByType": by_prefix("sourceBindings", content_types),
                "minimumConstituentUnitsByType": by_prefix("minimumConstituentUnits", content_types),
                "requiredAudioSourceBindingSlotsByType": by_prefix("requiredAudioBindings", content_types),
                "unselectedVisualReplacementSlotsByOrigin": by_prefix("unselectedVisualReplacementSlots", optional_origins)}
    allocation = {"all": render(total), **{d: {k: render(c) for k, c in sorted(g.items())}
                                         for d, g in groups.items()}}
    result["targetAllocation"] = allocation
    learning = result["learningContent"]
    learning["byTypeTargets"] = allocation["all"]["exerciseSourceBindingSlotsByType"]
    learning["knowledgeSupportBindingSlotsByType"] = result["knowledge"]["all"]["conditionalLearningSupportBindingsByType"]
    learning["selection"] = (
        "Selected source slots and minimum constituent units are pre-reuse demand; knowledge-support bindings, "
        "post-attempt explanation/checklist bindings and optional textual exemplars may be embedded or satisfied "
        "by compatible sources. Unique sources require exact reviewed membership/revision and role/exposure "
        "compatibility. See targetSelection for the source briefs and conditional assumptions.")
    learning["feedbackBindingSlots"] = {k: total[k] for k in ("postAttemptExplanationBindings",
        "selfReviewChecklistBindings", "selectedOptionalTextModelResponseBindings")}
    summary = result["knowledge"]["all"]
    assets = result["assetDemand"]
    audio_forms = summary["selectedOptionalLexicalAudioFormBindings"]
    images = summary["selectedOptionalAIImageTargets"]
    assets.update(
        minimumAudioUtteranceBindingSlotsBeforeReuse=total["minimumRequiredSynthesisUnitBindings"],
        optionalLexicalFormAudioBindings=audio_forms,
        optionalReferenceAudioBindings=total["selectedOptionalReferenceAudioBindings"],
        minimumSelectedSynthesisUnitBindingsBeforeReuse=total["minimumRequiredSynthesisUnitBindings"]
            + total["minimumOptionalReferenceSynthesisUnitBindings"] + audio_forms,
        aiImageTargets=images, deterministicImageTargets=0,
        unselectedVisualReplacementSlotsByOrigin=allocation["all"]["unselectedVisualReplacementSlotsByOrigin"],
        generationRequirementBindingSlots=total["requiredAudioSourceBindings"]
            + total["selectedOptionalReferenceAudioBindings"] + audio_forms + images,
        readySpecificationsAdmittedByPlan=0,
        conditionalSpecificationBindingsAwaitingReviewedInputs=total["requiredAudioSourceBindings"]
            + total["selectedOptionalReferenceAudioBindings"] + audio_forms + images,
        minimumRequiredMultiUtteranceAssemblyBindings=total["minimumRequiredMultiUtteranceAssemblyBindings"],
        countBoundary="Conditional bindings, not unique missing specifications or assets. Exact canonical/source "
            "membership, reviewed pronunciations, speaker turns, voice/config, semantic/renderer inputs, compatibility "
            "and actual asset evidence must resolve before unique counts. Reconcile reviewed specifications through "
            "prepare_media_specification/reconcile_media_targets and actual outputs through verify_media.")
    first = result["firstCohort"]
    refs = set(plan["firstCohort"]["knowledgeRefs"])
    first["knowledge"] = summarize_refs(refs, first["knowledge"])
    first["targetAllocation"] = allocation["byCohort"]["01"]
    for row in first["knowledgeMediaSelectionTargets"]:
        ref = row["knowledgeRef"]
        decision = decisions[ref]
        image = decision["image"]
        row.update(audio=decision["audio"]["requirement"],
                   image=image["requirement"] if image_demand[ref] else "NOT_APPLICABLE",
                   imageClassification=image["classification"], imageGenerationDemand=image_demand[ref],
                   selectionRef=ref, useBoundary=safe_use)
    for row, brief in zip(first["briefs"], plan["firstCohort"]["briefs"], strict=True):
        _require(row["briefId"] == brief["briefId"], "TARGET_SELECTION_RC01_BRIEF_MISMATCH")
        row.update(conditionalSourceRef=brief["briefId"],
                   knowledgeRefs=[u["knowledgeRef"] for u in brief["knowledgeUses"]],
                   role=next(p["role"] for p in plan["pools"] if p["pool"] == brief["pool"]),
                   optionalAssessmentMediaSelected=False)
    first["enrichmentRule"] = (
        "Selected knowledge references and semantic briefs are separate learning support, never pre-answer "
        "or held-out cues. The exact 24 RC01 exercise briefs remain text-only and PLANNED_NOT_AUTHORED.")
    result["status"] = "CONDITIONAL_TARGET_SELECTION_PROJECTION_NOT_PRODUCTION_ORDER"
