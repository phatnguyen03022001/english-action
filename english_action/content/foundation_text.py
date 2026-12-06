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
from .whole_app import validate_whole_app, prepare_media_specification, reconcile_media_targets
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
                v = " ".join(v.split()).replace("’", "'")
                # Current declared N2 formatting exemption is limited to
                # initial case; preserve case in meaning-bearing proper names,
                # acronyms and internal words. Historical K4 keys replay unchanged.
                v = v[:1].lower() + v[1:] if answer.get("formattingNotAssessed") is True else v.casefold()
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


def _specific_feedback_selector_valid(answer, selector):
    """A reviewed mapping must name an observable, nonaccepted response part."""
    try:
        kind, mode = answer["kind"], answer["mode"]
        selected = selector["kind"]
        fields = {"typed": {"value"}, "option": {"value"}, "blank": {"key", "value"},
                  "position": {"key", "value"}, "sequence": {"index", "value"},
                  "relation": {"key", "value"}, "dictation": {"response", "difference"}}
        if set(selector) != {"kind"} | fields[selected]:
            return False
        value = selector.get("value")
        if any(not isinstance(selector[k], str) or not selector[k].strip()
               for k in ("value", "key", "response") if k in selector):
            return False
        if selected == "typed":
            return (kind == "short_text" and answer.get("normalization") != "dictation_words"
                    and compare_text_response(answer, value)["status"] == "key_mismatch")
        if selected == "option":
            return (kind == "choice" and mode in {"single", "multiple"}
                    and value in answer["options"] and value not in answer["correctKeys"])
        if selected == "position":
            return (kind == "choice" and mode == "position_set" and value in answer["options"]
                    and any(p["key"] == selector["key"] and p["correctOptionKey"] != value
                            for p in answer["positions"]))
        if selected == "blank":
            if kind != "fill_blank" or answer.get("ambiguity") != "none":
                return False
            key = selector["key"]
            blank = answer["blanks"][key]
            if "acceptedResponseSets" in answer:
                sets = reviewed_blank_sets(answer)
                if sets is None:
                    return False
                accepted = [row[key] for row in sets]
            elif any(b.get("contextAlternatives") for b in answer["blanks"].values()):
                return False
            else:
                accepted = blank["acceptedValues" if mode == "typed" else "acceptedOptionIds"]
            # Do not diagnose a locally accepted blank whose combination with
            # other blanks is invalid. Use the original comparison semantics.
            if mode == "typed":
                local = {"kind":"short_text", "mode":"typed", "spelling":"strict",
                         "normalization":answer["normalization"], "acceptedValues":accepted}
                return compare_text_response(local, value)["status"] == "key_mismatch"
            return mode in {"dropdown", "drag_drop"} and value in answer["options"] and value not in accepted
        if selected == "sequence":
            if kind != "matching_ordering" or mode != "ordering" or answer.get("relationMode") != "complete_order":
                return False
            i = selector["index"]
            sequences = [answer["sequence"], *answer.get("alternativeSequences", [])]
            return (type(i) is int and 0 <= i < len(answer["sequence"]) and value in answer["tokens"]
                    and all(answer["tokens"][value] != answer["tokens"][seq[i]] for seq in sequences))
        if selected == "relation":
            return (kind == "matching_ordering" and mode == "matching" and answer.get("relationMode") == "pairing"
                    and value in answer["tokens"] and any(r["from"] == selector["key"] and r["to"] != value
                                                            for r in answer["relations"]))
        if selected == "dictation":
            if kind != "short_text" or answer.get("normalization") != "dictation_words":
                return False
            # The existing descriptive alignment uses the first reference
            # when the response misses every key. With materially different
            # accepted references, that alignment cannot establish a specific
            # error against the learner's intended alternative.
            if len({_dictation_words(v) for v in answer["acceptedValues"]}) != 1:
                return False
            result = compare_text_response(answer, selector["response"])
            return (result["status"] == "key_mismatch"
                    and selector["difference"] in result.get("wordDiff", ()))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return False
    return False


def _feedback_mappings_valid(answer, rows, *, self_review, construct=None):
    """Disjoint exact selectors; a single generic fallback is mandatory."""
    if not isinstance(rows, list) or not rows:
        return False
    if self_review:
        return (all(r["trigger"] == "self_review" and "selector" not in r for r in rows)
                and Counter(r["criterion"] for r in rows) == Counter(answer["checklist"]))
    if any(r["trigger"] != "key_mismatch" for r in rows):
        return False
    fallback = [r for r in rows if "selector" not in r]
    if len(fallback) != 1 or (construct is not None and fallback[0]["criterion"] != construct):
        return False
    selectors = [r["selector"] for r in rows if "selector" in r]
    if not all(_specific_feedback_selector_valid(answer, s) for s in selectors):
        return False
    # For dictation the example response is an authoring witness, not the
    # observed mismatch identity. Two witnesses for the same diff overlap.
    identities = [_hash({"kind": "dictation", "difference": s["difference"]})
                  if s["kind"] == "dictation" else _hash(s) for s in selectors]
    return len(set(identities)) == len(identities)


def select_response_feedback(answer, response, feedback, *, evaluation=None, declared_criteria=()):
    """Offline selection contract, not grading, eligibility or a runtime diagnosis.

    The caller must independently admit the exact key/evaluation and actual
    source conditions before using any selected row with a learner. A local
    key comparison cannot establish those facts. Missing or contradictory
    evaluation withholds correction. Self-review is explicitly learner-declared.
    """
    unavailable = {"status":"unavailable", "feedback":[]}
    try:
        kind = answer["kind"]
        self_review = kind in {"extended_text", "speech_response"} or answer.get("reviewMode") == "self_review"
        if not _feedback_mappings_valid(answer, feedback, self_review=self_review):
            return unavailable
        if self_review:
            if (not isinstance(declared_criteria, (list, tuple))
                    or not all(c in answer["checklist"] for c in declared_criteria)
                    or len(set(declared_criteria)) != len(declared_criteria)):
                return unavailable
            # No objective error attribution, including for recorded speech.
            if (evaluation is not None and evaluation != {"status":"unavailable"}
                    and evaluation != compare_text_response(answer, response)):
                return unavailable
            return {"status":"self_review", "feedback":deepcopy(
                [r for r in feedback if r["criterion"] in declared_criteria])}
        result = compare_text_response(answer, response)
        if evaluation != result or result["status"] not in {"key_match", "key_mismatch"}:
            return unavailable
        if result["status"] == "key_match":
            return {"status":"key_match", "feedback":[]}
        def observed(s):
            kind = s["kind"]
            if kind == "typed":
                return response == s["value"]
            if kind == "option":
                return s["value"] in response
            if kind in {"blank", "position", "relation"}:
                return response.get(s["key"]) == s["value"]
            if kind == "sequence":
                return response[s["index"]] == s["value"]
            if kind == "dictation":
                return s["difference"] in result.get("wordDiff", ())
            return False
        specific = [r for r in feedback if "selector" in r and observed(r["selector"])]
        return {"status":"key_mismatch", "feedback":deepcopy(specific or [r for r in feedback if "selector" not in r])}
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return unavailable


# Roles are for direct educational use only. Lexical entry identities, source
# observations and evidence records remain technical references.
_INSTRUCTIONAL = frozenset(("sns", "frm", "fam", "mrf", "ety", "top", "con", "col", "eqv", "rel"))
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


def _curriculum_member(dep, index, group=None):
    record = index.get(dep.get("id"))
    _require(record is not None and record.get("lifecycleStatus") == "active"
             and record["revision"] == dep.get("revision")
             and _hash(record) == dep.get("recordDigest"),
             "CURRICULUM_MEMBER_REVISION_MISMATCH")
    _require(dep.get("role") in _ROLES, "CURRICULUM_MEMBER_ROLE_INVALID")
    if group is not None:
        kind = group["knowledgeType"]
        prefix = dep["id"].split("_", 1)[0]
        operation = record.get("operationKind")
        if prefix == "con":
            sense_id = record.get("senseId")
            if operation is None:
                sense = index.get(sense_id) if isinstance(sense_id, str) else None
                _require(isinstance(sense_id, str) and sense_id.startswith("sns_")
                         and sense is not None and sense.get("_id") == sense_id
                         and sense.get("lifecycleStatus") == "active"
                         and type(sense.get("revision")) is int and sense["revision"] >= 1,
                         "CURRICULUM_MEMBER_SENSE_INVALID")
            else:
                _require("senseId" not in record and record.get("constructionType") == "other",
                         "CURRICULUM_MEMBER_TYPE_MISMATCH")
        sense_bound_grammar = (prefix == "con" and operation is None
                               and record.get("constructionType") in {
                                   "valency", "prepositional", "phrasal_particle",
                                   "clausal_complement", "infinitival_complement", "gerund_complement"})
        compatible = {
            "lexical": prefix in {"sns", "frm"},
            "semantic": prefix in {"sns", "rel", "eqv"},
            "collocation": prefix == "col",
            "grammatical": sense_bound_grammar or (prefix == "con" and operation == "grammar"),
            "morphological": prefix in {"mrf", "frm", "fam"},
            "phonological": prefix == "frm" or (prefix == "con" and operation == "phonological"),
            "orthographic": prefix == "frm" or (prefix == "con" and operation == "orthographic"),
            "numerical": prefix == "sns" or (prefix == "con" and operation == "numerical"),
            "discourse": prefix == "con" and operation == "discourse",
            "pragmatic": prefix == "con" and operation == "pragmatic",
            "contextual": prefix == "sns" or (prefix == "con" and operation == "contextual"),
        }
        _require(compatible.get(kind, False), "CURRICULUM_MEMBER_TYPE_MISMATCH")
    return record


def _frozen_curriculum_members(group, memberships, index):
    row = memberships.get(group["targetRef"], {})
    _require(isinstance(row, dict) and row.get("status") == "FROZEN"
             and isinstance(row.get("members"), list) and row["members"]
             and isinstance(row.get("prerequisites"), list)
             and isinstance(row.get("selectionRationale"), str) and row["selectionRationale"].strip(),
             "CURRICULUM_REQUIRED_MEMBERSHIP_UNRESOLVED")
    members = {}
    for dep in row["members"]:
        _curriculum_member(dep, index, group)
        _require(dep["role"] == "Required" and dep["id"] not in members,
                 "CURRICULUM_REQUIRED_MEMBER_INVALID")
        members[dep["id"]] = dep
    prior = set()
    for dep in row["prerequisites"]:
        _curriculum_member(dep, index)
        _require(dep["role"] == "Required", "CURRICULUM_PREREQUISITE_ROLE_INVALID")
        _require(dep["id"] not in members and dep["id"] not in prior,
                 "CURRICULUM_PREREQUISITE_IDENTITY_INVALID")
        prior.add(dep["id"])
    return members


def _expanded_curriculum_pool(pool, spec, groups, memberships, index):
    """Expand primary observations before assigning the independent role horizon.

    Unresolved groups retain their conditional floor; no invented member IDs.
    One exact required member per family is the conservative default until
    compatible packing is independently admitted. Representative independent
    groups keep one required observation rather than claiming every member.
    """
    role = pool["role"]
    representative = set(spec["representativeIndependentGroupRefs"]) if role == "independent" else set()
    templates = {}
    for slot in pool["baseSlots"]:
        templates.setdefault(slot["focusRef"], slot)
    slots = []
    for ref, template in templates.items():
        members = (_frozen_curriculum_members(groups[ref], memberships, index)
                   if ref in memberships and memberships[ref].get("status") == "FROZEN" else {})
        if not members or ref in representative:
            slots.append({**template, "memberId": None})
        else:
            slots.extend({**template, "memberId": member} for member in sorted(members))
    if len(slots) <= len(pool["baseSlots"]):
        # Preserve the approved group-floor ordering/source choices when there
        # is no membership pressure beyond that floor.
        pending = list(slots)
        base_slots = []
        for template in pool["baseSlots"]:
            match = next((i for i, slot in enumerate(pending)
                          if slot["focusRef"] == template["focusRef"]), None)
            if match is None:
                base_slots.append({**template, "memberId": None})
            else:
                base_slots.append({**template, "memberId": pending.pop(match)["memberId"]})
        # A floor with spare capacity in another group may be reassigned to a
        # required member in the expanded group, not count both.
        for i in reversed(range(len(base_slots))):
            if not pending:
                break
            slot = base_slots[i]
            if slot["memberId"] is None and sum(
                    (s["focusRef"], s["sourceMode"]) == (slot["focusRef"], slot["sourceMode"])
                    for s in base_slots) > 1:
                compatible = next((j for j, required in enumerate(pending)
                                   if required["sourceMode"] == slot["sourceMode"]), None)
                if compatible is not None:
                    base_slots[i] = pending.pop(compatible)
        # A spare in an incompatible source mode is not interchangeable.
        base_slots.extend(pending)
    else:
        base_slots = slots
    reserve_count = ceil(len(base_slots) / .9) - len(base_slots)
    # Preserve the immutable reserve floor. Additional reserve follows actual
    # expanded demand, not a repetition of the historical visual focus.
    reserve_slots = [{**slot, "memberId": None} for slot in pool["reserveSlots"]]
    base_modes = Counter(slot["sourceMode"] for slot in base_slots)
    base_focuses = Counter((slot["sourceMode"], slot["focusRef"]) for slot in base_slots)
    reserve_modes = Counter(slot["sourceMode"] for slot in reserve_slots)
    reserve_focuses = Counter((slot["sourceMode"], slot["focusRef"]) for slot in reserve_slots)
    while len(reserve_slots) < reserve_count:
        mode = max(base_modes, key=lambda m: (base_modes[m] / (reserve_modes[m] + 1), m))
        key = max((k for k in base_focuses if k[0] == mode),
                  key=lambda k: (base_focuses[k] / (reserve_focuses[k] + 1), k))
        reserve_slots.append({"focusRef": key[1], "sourceMode": mode, "memberId": None})
        reserve_modes[mode] += 1
        reserve_focuses[key] += 1
    return {**pool, "opportunities": len(base_slots) * pool["opportunitiesPerFamily"],
            "targetFamilies": len(base_slots), "missingFamilies": len(base_slots),
            "reserveFamilies": reserve_count, "targetWithReserve": len(base_slots) + reserve_count,
            "missingWithReserve": len(base_slots) + reserve_count,
            "baseSlots": base_slots, "reserveSlots": reserve_slots}


def _consumer_metadata(brief, schemas, index, member, instruction):
    """Check content-side conditions; semantic review, not schema, establishes suitability."""
    metadata = brief.get("consumerMetadata")
    _require(isinstance(metadata, dict), "CURRICULUM_CONSUMER_METADATA_REQUIRED")
    _require(not schemas.consumer_metadata_errors(metadata), "CURRICULUM_CONSUMER_METADATA_INVALID")
    _require(metadata["difficulty"]["level"] == brief["objective"][:2],
             "CURRICULUM_DIFFICULTY_TARGET_MISMATCH")
    conditions = metadata["assistance"]
    if brief["role"] == "independent":
        _require(not any(h["answerBearing"] for h in conditions["hints"]),
                 "CURRICULUM_INDEPENDENT_ASSISTANCE_INVALID")
    listening = metadata["listening"]
    has_audio = any(source["modality"] == "audio" for source in brief["sourceInputs"])
    _require((listening is not None) == has_audio, "CURRICULUM_LISTENING_CONDITION_INVALID")
    if has_audio:
        mode, plays = listening["mode"], listening["maxPlays"]
        _require((mode != "first_listen" or plays == 1)
                 and (mode != "repeatable" or plays is None or plays >= 2)
                 and (mode != "model_practice" or brief["role"] != "independent"),
                 "CURRICULUM_LISTENING_CONDITION_INVALID")
    answer = brief["answer"]
    self_review = brief["role"] == "self_review"
    targets = {(row["groupRef"], row["memberId"], row["sourceDigest"], row["use"]) for row in instruction}
    for feedback in metadata["feedback"]:
        repair = feedback["remediation"]
        _require((repair["groupRef"], repair["memberId"], repair["sourceDigest"], repair["operation"]) in targets,
                 "CURRICULUM_REMEDIATION_BINDING_INVALID")
    _require(_feedback_mappings_valid(answer, metadata["feedback"], self_review=self_review,
                                     construct=brief["construct"]),
             "CURRICULUM_FEEDBACK_CRITERION_INVALID")
    for source in brief["sourceInputs"]:
        content = source["content"]
        if source["modality"] == "text" and content["kind"] == "text":
            _require(" ".join(content["text"].split()).casefold() !=
                     " ".join(brief["prompt"].split()).casefold(),
                     "CURRICULUM_CUE_INSTRUCTION_DUPLICATE")
    retrieval = metadata["retrieval"]
    binding = None
    if retrieval is not None:
        sense = index.get(retrieval["senseId"])
        _require(brief["recipe"] == "N1-01" and answer["kind"] == "short_text"
                 and answer["mode"] == "typed" and not self_review
                 and not conditions["hints"]
                 and brief["family"].get("conditions") == "unassisted_closed"
                 and sense is not None and retrieval["senseId"] == member["id"]
                 and all(source["modality"] == "text" for source in brief["sourceInputs"]),
                 "CURRICULUM_RETRIEVAL_INVALID")
        # Stable semantic unit across compatible item revisions. Changed
        # accepted answer conditions require compatibility review, not a
        # fabricated scheduler event or a new lexical identity.
        answer_conditions = {k: deepcopy(v) for k,v in answer.items()}
        answer_conditions["acceptedValues"] = sorted(set(answer_conditions["acceptedValues"]))
        binding = {"unitKey": _hash(retrieval), "unit": deepcopy(retrieval),
                   "target": deepcopy(member),
                   "answerConditionDigest": _hash({"answer": answer_conditions,
                                                   "assistance": conditions}),
                   "status": "REVIEW_REQUIRED"}
    return deepcopy(metadata), binding


def _curriculum_brief(b, targets, memberships, index, schemas, authority):
    from .foundation_authority import CurriculumTargets
    _require(isinstance(targets, CurriculumTargets) and targets.authority == authority
             and isinstance(memberships, dict), "CURRICULUM_AUTHORITY_REQUIRED")
    closure = targets.closure
    recipe, objective, branch = b["recipe"], b["objective"], b["response"]["interactionKind"]
    selected = next((x for x in closure["positiveBranchObjectiveDispositions"]
                     if (x["objective"], x["recipe"], x["branch"]) ==
                     (objective, recipe, branch)), None)
    _require(selected is not None, "CURRICULUM_BRANCH_UNSUPPORTED")
    spec = selected["targetSpecification"]
    _require(spec["recommended"], "CURRICULUM_BRANCH_NOT_SELECTED")
    binding = b.get("curriculumBinding")
    _require(isinstance(binding, dict) and set(binding) ==
             {"groupRef", "pool", "phase", "slot", "memberId"}, "CURRICULUM_SLOT_BINDING_REQUIRED")
    pool = next((p for p in spec["rolePools"] if p["pool"] == binding["pool"]), None)
    _require(pool is not None and pool["role"] == b["role"], "CURRICULUM_ROLE_MISMATCH")
    pair = next(x for x in closure["recipeObjectiveDispositions"]
                if (x["objective"], x["recipe"]) == (objective, recipe))
    groups = {g["targetRef"]: g for g in pair["targetGroups"]}
    pool = _expanded_curriculum_pool(pool, spec, groups, memberships, index)
    phase, slot = binding["phase"], binding["slot"]
    _require(phase in {"base", "reserve"} and type(slot) is int and
             0 <= slot < len(pool[phase + "Slots"]), "CURRICULUM_SLOT_INVALID")
    target = pool[phase + "Slots"][slot]
    ref = binding["groupRef"]
    _require(target["focusRef"] == ref, "CURRICULUM_SLOT_TARGET_MISMATCH")
    _require(isinstance(b.get("sourceInputs"), list) and
             [s.get("modality") for s in b["sourceInputs"]] == target["sourceMode"].split("+"),
             "CURRICULUM_SLOT_SOURCE_MISMATCH")
    answer = b["answer"]
    is_open = (branch in {"extended_text", "speech_response"}
               or answer.get("reviewMode") == "self_review")
    _require(is_open == (spec["mode"] == "self_review"), "CURRICULUM_RESPONSE_MODE_MISMATCH")
    if answer.get("relationMode") == "adjacency":
        raise ValueError("CURRICULUM_PARTIAL_CREDIT_UNVERIFIED")
    _require(target["memberId"] in (None, binding["memberId"]), "CURRICULUM_MEMBER_SLOT_MISMATCH")
    members = _frozen_curriculum_members(groups[ref], memberships, index)
    member = members.get(binding["memberId"])
    _require(member is not None and member in b["knowledge"], "CURRICULUM_MEMBER_BINDING_MISMATCH")
    prerequisites = memberships[ref]["prerequisites"]
    _require(all(dep in b["knowledge"] for dep in prerequisites), "CURRICULUM_PREREQUISITE_MISSING")
    required_knowledge = {member["id"], *(d["id"] for d in prerequisites)}
    for support in spec["supportGroupRefs"]:
        support_members = _frozen_curriculum_members(groups[support], memberships, index)
        _require(all(dep in b["knowledge"] for dep in support_members.values())
                 and all(dep in b["knowledge"] for dep in memberships[support]["prerequisites"]),
                 "CURRICULUM_SUPPORT_MEMBER_MISSING")
        required_knowledge.update(support_members)
        required_knowledge.update(d["id"] for d in memberships[support]["prerequisites"])
    _require(all(dep["role"] != "Required" or dep["id"] in required_knowledge for dep in b["knowledge"]),
             "CURRICULUM_REQUIRED_KNOWLEDGE_UNATTRIBUTED")
    family = b.get("family")
    _require(isinstance(family, dict) and all(isinstance(family.get(k), str) and family[k].strip()
             for k in ("familyId", "solutionFamily", "stimulusFamily")),
             "CURRICULUM_FAMILY_EQUIVALENCE_REQUIRED")
    if b["role"] == "independent":
        _require(independent_family_valid(recipe, answer, family), "INDEPENDENT_FAMILY_INVALID")
    if b["role"] == "self_review":
        _require(family.get("conditions") == "self_review", "CURRICULUM_RESPONSE_MODE_MISMATCH")
    instruction = b.get("learningContent")
    _require(isinstance(instruction, list) and bool(instruction), "CURRICULUM_INSTRUCTION_MISSING")
    covered, contrasts = set(), set()
    for row in instruction:
        group_ref, member_id = row.get("groupRef"), row.get("memberId")
        _require(group_ref in {ref, *spec["supportGroupRefs"]},
                 "CURRICULUM_INSTRUCTION_TARGET_MISMATCH")
        group_members = _frozen_curriculum_members(groups[group_ref], memberships, index)
        _require(member_id in group_members and group_members[member_id] in b["knowledge"],
                 "CURRICULUM_INSTRUCTION_TARGET_MISMATCH")
        source = row.get("source")
        _require(row.get("use") in {"explanation", "contextual_example", "contrastive_example",
                                    "teaching_passage", "teaching_dialogue", "model_response", "remediation"}
                 and isinstance(source, dict) and source.get("kind") == "stimulus"
                 and source.get("lifecycle", {}).get("state") == "current"
                 and row.get("sourceDigest") == _hash(source)
                 and validate_whole_app([source], schemas=schemas, canonical_records=tuple(index.values()))["status"] == "PASS",
                 "CURRICULUM_INSTRUCTION_SOURCE_INVALID")
        if b["role"] == "independent":
            teaching = row.get("family")
            _require(isinstance(teaching, dict) and all(isinstance(teaching.get(k), str) and teaching[k].strip()
                     for k in ("solutionFamily", "stimulusFamily")), "CURRICULUM_INSTRUCTION_EXPOSURE_UNVERIFIED")
            _require(all(teaching[k] != family[k] for k in ("solutionFamily", "stimulusFamily")),
                     "CURRICULUM_INDEPENDENT_SOLUTION_EXPOSED")
            _require(all(source["content"] != x["content"] and
                         source["provenance"]["sourceRef"] != x.get("sourceRef") for x in b["sourceInputs"]),
                     "CURRICULUM_INDEPENDENT_SOURCE_EXPOSED")
        covered.add((group_ref, member_id))
        if row["use"] == "contrastive_example":
            contrasts.add((group_ref, member_id))
    _require((ref, member["id"]) in covered, "CURRICULUM_INSTRUCTION_MISSING")
    _require(all((support, dep["id"]) in covered
                 for support in spec["supportGroupRefs"] for dep in memberships[support]["members"]),
             "CURRICULUM_SUPPORT_INSTRUCTION_MISSING")
    # A contrastive teaching use is an explicit preparation obligation for
    # these distinction types; its actual semantics still require review.
    contrast_types = {"semantic", "grammatical", "morphological", "phonological", "orthographic"}
    _require(all((g, m) in contrasts for g, m in covered if groups[g]["knowledgeType"] in contrast_types),
             "CURRICULUM_CONTRASTIVE_INSTRUCTION_MISSING")
    exposure = b.get("exposureHistory", {"status": "UNRESOLVED"})
    _require(isinstance(exposure, dict) and exposure.get("status") in {"UNRESOLVED", "UNSEEN", "EXPOSED"},
             "CURRICULUM_EXPOSURE_HISTORY_INVALID")
    if b["role"] == "independent" and exposure["status"] == "EXPOSED":
        raise ValueError("CURRICULUM_INDEPENDENT_SOLUTION_EXPOSED")
    if exposure["status"] == "UNSEEN":
        import re
        _require(all(exposure.get(k) == family[k] for k in ("stimulusFamily", "solutionFamily"))
                 and isinstance(exposure.get("historyDigest"), str)
                 and re.fullmatch(r"[0-9a-f]{64}", exposure["historyDigest"]),
                 "CURRICULUM_EXPOSURE_HISTORY_INVALID")
    metadata, retrieval = _consumer_metadata(b, schemas, index, member, instruction)
    reviewed_membership = {k: deepcopy(memberships[k]) for k in [ref, *spec["supportGroupRefs"]]}
    return {"authority": {"productRevision": targets.product_revision,
                          "factoryRevision": targets.factory_revision, "planSHA256": targets.plan_sha256},
            "binding": binding, "member": member, "prerequisites": prerequisites,
            "semanticTarget": deepcopy(groups[ref]),
            "supportTargets": [deepcopy(groups[k]) for k in spec["supportGroupRefs"]],
            "membership": reviewed_membership, "membershipDigest": _hash(reviewed_membership),
            "evaluationCriteria": {k: deepcopy(spec[k]) for k in
                ("branchConstraint", "inputConstraint", "evaluation", "independence", "remediation",
                 "learningContent", "modalities", "mode")},
            "curriculumContext": deepcopy(pair["curriculumTarget"]),
            "learningContent": instruction, "exposureHistory": deepcopy(exposure),
            "consumerMetadata": metadata, "retrievalBinding": retrieval, "semanticReview": "REQUIRED",
            "productionAuthorized": False, "evidenceScope": "TEST_ONLY"}


def _curriculum_media_requirement(group, learning, scope, modality):
    """One authoritative interpretation for preparation and sizing.

    Audio may be required for a branch's instructional models even when the
    knowledge itself is text-only. Visual requirements remain focus-specific.
    """
    requirement = group["modalityRequirements"][modality]
    if scope == "learningContent":
        if modality == "audio" and learning[modality] == "REQUIRED":
            return "REQUIRED"
        if modality == "audio" and learning[modality] == "OPTIONAL" and requirement != "REQUIRED":
            return "OPTIONAL"
        if requirement != "REQUIRED" and learning[modality] == "NOT_APPLICABLE":
            return "NOT_APPLICABLE"
    return requirement


def _exercise_media_requirements(modes, requirements):
    """Selected exercise sources are fixed slots; optional paths stay unselected."""
    for i, mode in enumerate(modes):
        if mode in ("audio", "image"):
            yield i, mode, "REQUIRED"
    for modality in ("audio", "image"):
        if modality not in modes:
            yield -1, modality, ("OPTIONAL" if requirements[modality] == "OPTIONAL" else "NOT_APPLICABLE")


def _curriculum_media(b, contract, item, answer, extras, canonical, schemas, *, inventory):
    """Resolve required/selected uses against exact DATA-04 inputs, not assets."""
    from .whole_app import _key
    from .whole_app_semantics import IMAGE_WORKFLOW_REVISION, none_image_claims, lexical_image_context

    sources = [r for r in extras if r["kind"] == "stimulus"]
    instruction = contract["learningContent"]
    canonical_by_key = {}
    for record in [*canonical, item, answer, *sources, *(r["source"] for r in instruction)]:
        key = _key(record)
        _require(key not in canonical_by_key or canonical_by_key[key] == record,
                 "SHARED_SOURCE_REVISION_CONFLICT")
        canonical_by_key[key] = record
    current = tuple(canonical_by_key.values())
    consumer = b["candidateId"] + "@" + str(b["revision"])
    targets, preparations = [], []
    image_claims = {}
    lexical = {r["_id"]: r for r in canonical if "_id" in r}
    groups = {g["targetRef"]: g for g in [contract["semanticTarget"], *contract["supportTargets"]]}
    def add(slot, modality, requirement, selected, binding, record, selection=None,
            *, layer, group_ref, member_id, source_index=None):
        target = {"consumer": consumer, "slot": slot, "modality": modality,
                  "requirement": requirement, "selected": selected,
                  "layer": layer, "groupRef": group_ref, "memberId": member_id}
        member = next(d for d in contract["membership"][group_ref]["members"] if d["id"] == member_id)
        target["useContext"] = {"authority": contract["authority"], "member": member,
            "membershipDigest": contract["membershipDigest"], "recipe": b["recipe"],
            "objective": b["objective"], "role": b["role"], "branch": b["response"]["interactionKind"],
            "binding": contract["binding"], "exposureHistory": contract["exposureHistory"],
            "instructionDigests": sorted(r["sourceDigest"] for r in instruction
                if (r["groupRef"], r["memberId"]) == (group_ref, member_id))}
        if source_index is not None:
            target["sourceIndex"] = source_index
        if binding is not None:
            target["sourceBinding"] = binding
        if modality == "image" and selected:
            selected_image = selection if selection is not None else (
                record.get("production", {}) if record is not None else {})
            _require(isinstance(selected_image, dict), "CURRICULUM_MEDIA_SELECTION_INVALID")
            target.update({k: selected_image[k] for k in ("classification", "semanticTarget", "semanticAnchor")
                           if k in selected_image})
            if target.get("classification") == "NONE":
                _require(record is None and not any(k in selected_image for k in
                    ("prompt", "generationPrompt", "sceneDescription", "imageSemantic")),
                    "CURRICULUM_MEDIA_NONE_HAS_GENERATION_INPUT")
            if record is not None and record.get("renderingOrigin") == "ai_pre_generated":
                production = record.get("production", {})
                _require(selection is None or all(production.get(k) == selected_image.get(k)
                    for k in ("classification", "semanticTarget", "semanticAnchor")),
                    "CURRICULUM_MEDIA_SELECTION_MISMATCH")
                mapping = production.get("imageSemantic", {})
                if isinstance(mapping, dict):
                    mapped_ref = mapping.get("targetRef")
                    if isinstance(mapped_ref, dict) and member_id.startswith("sns_"):
                        _require(mapped_ref.get("id") in (None, member_id),
                                 "CURRICULUM_MEDIA_IMAGE_SENSE_MISMATCH")
            if (layer == "knowledge" and member_id.startswith("sns_") and record is None
                    and target.get("classification") in {"DIRECT", "CONTEXTUAL"}):
                _require(target.get("semanticTarget") == lexical[member_id]["definition"],
                         "CURRICULUM_MEDIA_IMAGE_SENSE_MISMATCH")
                if target["classification"] == "CONTEXTUAL":
                    _require(any(target.get("semanticAnchor") == e["english"]
                                 for e in lexical[member_id].get("examples", [])),
                             "CURRICULUM_MEDIA_IMAGE_ANCHOR_MISMATCH")
            if (layer == "learningContent" and member_id.startswith("sns_")
                    and binding and binding.get("binding") == "shared"):
                # Do not pool lexical teaching pictures of different senses
                # merely because their scene text/labels happen to coincide.
                _require(target.get("semanticTarget") == lexical[member_id]["definition"],
                         "CURRICULUM_MEDIA_IMAGE_SENSE_MISMATCH")
                target["compatibilityContext"] = {"sense": member}
            if (record is None or record.get("renderingOrigin") == "ai_pre_generated"):
                sense = lexical.get(member_id) if member_id.startswith("sns_") else None
                semantic_context = {"workflowRevision": IMAGE_WORKFLOW_REVISION,
                    "targetRef": {k: member[k] for k in ("id", "revision", "recordDigest")},
                    "semanticTarget": (sense["definition"] if sense is not None else
                        b["construct"] if layer == "exercise" else groups[group_ref]["focus"]),
                    "groupRef": group_ref, "layer": layer}
                if sense is not None:
                    # Semantic context is derived from the authoritative inventory;
                    # it does not add instructional knowledge dependencies.
                    semantic_context.update(lexical_image_context(sense, inventory,
                        contextual=target.get("classification") == "CONTEXTUAL"))
                target["imageSemanticContext"] = semantic_context
                if record is None and target.get("classification") == "NONE":
                    target["imageSemanticSelection"] = deepcopy(selected_image)
                    claims = none_image_claims(selected_image, semantic_context)
                    if claims is not None:
                        image_claims[slot] = claims
        targets.append((target, record))
        if record is not None:
            prepared = prepare_media_specification(record, schemas=schemas, canonical_records=current,
                image_context=target.get("imageSemanticContext"))
            preparations.append({"slot": slot, **prepared})
            if "semanticClaims" in prepared:
                image_claims[slot] = prepared["semanticClaims"]
    # Existing producer has already materialized exact embedded/shared source
    # bindings and the not-generated media specifications for these slots.
    media = iter(r for r in extras if r["kind"] in {"audio_source", "image_source"})
    for n, modality, requirement in _exercise_media_requirements(
            [r["modality"] for r in b["sourceInputs"]], contract["evaluationCriteria"]["modalities"]["exercise"]):
        record = next(media) if n >= 0 else None
        if record is not None:
            if modality == "image":
                origin = "ai_pre_generated" if b["recipe"] == "K3-30" else "deterministic_static_png_svg"
                _require(record["renderingOrigin"] == origin, "CURRICULUM_IMAGE_ORIGIN_MISMATCH")
            elif b["recipe"] == "K1-19":
                _require(len(record["turns"]) >= 2, "CURRICULUM_AUDIO_TURN_DEFICIT")
        add("exercise:" + (str(n) if n >= 0 else "unselected:" + modality),
            modality, requirement, n >= 0, record["sourceBinding"] if record else None, record,
            layer="exercise", group_ref=contract["binding"]["groupRef"],
            member_id=contract["binding"]["memberId"], source_index=n)

    # Knowledge references and instructional uses are separate consumer uses.
    # They may share a compatible DATA-04 specification, but never inflate the
    # exercise-source counts or imply a generated/verified asset.
    selected_inputs = {}
    for row in b.get("mediaInputs", []):
        _require(isinstance(row, dict) and row.get("scope") in {"knowledge", "learningContent"}
                 and row.get("modality") in {"audio", "image"}
                 and row.get("groupRef") in groups and isinstance(row.get("memberId"), str),
                 "CURRICULUM_MEDIA_INPUT_INVALID")
        key = (row["groupRef"], row["memberId"], row["scope"], row["modality"])
        _require(key not in selected_inputs, "CURRICULUM_MEDIA_INPUT_DUPLICATE")
        selected_inputs[key] = row
    uses = {(r["groupRef"], r["memberId"]) for r in instruction}
    for ref, member in sorted(uses):
        group = groups[ref]
        for scope in ("knowledge", "learningContent"):
            for modality in ("audio", "image"):
                requirement = _curriculum_media_requirement(group,
                    contract["evaluationCriteria"]["modalities"]["learningContent"], scope, modality)
                key = (ref, member, scope, modality)
                row = selected_inputs.pop(key, None)
                if requirement == "NOT_APPLICABLE":
                    _require(row is None, "CURRICULUM_MEDIA_NOT_APPLICABLE")
                record = row.get("specification") if row else None
                selection = row.get("selection") if row else None
                selected = requirement == "REQUIRED" or row is not None
                binding = record.get("sourceBinding") if isinstance(record, dict) else None
                if record is not None:
                    _require(isinstance(record, dict) and record.get("kind") == modality + "_source"
                             and record.get("assetState") == "not_generated" and isinstance(binding, dict),
                             "CURRICULUM_MEDIA_INPUT_INVALID")
                    # The selected member and its exact reviewed source must
                    # be present in the current dependency closure.
                    if binding.get("binding") == "knowledge" and scope == "knowledge":
                        members = {d["id"]: d for d in contract["membership"][ref]["members"] +
                                   contract["membership"][ref]["prerequisites"]}
                        target_ref = binding.get("ref", {})
                        exact = members.get(target_ref.get("id"))
                        _require(exact is not None and target_ref.get("revision") == exact["revision"],
                                 "CURRICULUM_MEDIA_MEMBER_BINDING_MISMATCH")
                        selected_member = lexical.get(member, {})
                        selected_source = lexical.get(exact["id"], {})
                        if modality == "image":
                            # Entry identity is not sense identity. DATA-04
                            # separately checks the exact definition and example.
                            _require(member.startswith("sns_") and exact["id"] == member,
                                     "CURRICULUM_MEDIA_IMAGE_SENSE_MISMATCH")
                        else:
                            # A different sense is never a pronunciation
                            # substitute. An explicitly bound prerequisite form
                            # may be used for a sense; DATA-04 checks its actual
                            # form/IPA/variety and exact entry. Contextual
                            # applicability is still an independently reviewed claim.
                            same_member = exact["id"] == member
                            prerequisite_form = (member.startswith("sns_")
                                and exact["id"].startswith("frm_")
                                and exact in contract["membership"][ref]["prerequisites"])
                            _require(same_member or prerequisite_form,
                                     "CURRICULUM_MEDIA_AUDIO_FORM_MISMATCH")
                        if selected_member.get("entryId") is not None:
                            _require(selected_source.get("entryId") == selected_member["entryId"],
                                     "CURRICULUM_MEDIA_MEMBER_BINDING_MISMATCH")
                    elif binding.get("binding") == "shared":
                        if scope == "knowledge" and member.startswith(("sns_", "frm_")):
                            raise ValueError("CURRICULUM_MEDIA_IMAGE_SENSE_MISMATCH" if modality == "image"
                                             else "CURRICULUM_MEDIA_AUDIO_FORM_MISMATCH")
                        target_ref = binding.get("ref", {})
                        _require(any(r["groupRef"] == ref and r["memberId"] == member
                                     and r["source"]["id"] == target_ref.get("id")
                                     and r["source"]["revision"] == target_ref.get("revision")
                                     for r in instruction), "CURRICULUM_MEDIA_INSTRUCTION_BINDING_MISMATCH")
                    else:
                        raise ValueError("CURRICULUM_MEDIA_MEMBER_BINDING_MISMATCH")
                    if modality == "image":
                        if record.get("sourceFacts", {}).get("kind") in {"table", "chart_facts", "diagram_facts"}:
                            _require(record["renderingOrigin"] == "deterministic_static_png_svg",
                                     "CURRICULUM_IMAGE_ORIGIN_MISMATCH")
                        else:
                            _require(record["renderingOrigin"] == "ai_pre_generated",
                                     "CURRICULUM_IMAGE_ORIGIN_MISMATCH")
                add(":".join(key), modality, requirement, selected, binding, record, selection,
                    layer=scope, group_ref=ref, member_id=member)
    _require(not selected_inputs, "CURRICULUM_MEDIA_INPUT_UNATTRIBUTED")
    result = reconcile_media_targets(targets, schemas=schemas, canonical_records=current)
    if image_claims:
        contract["imageSemanticClaims"] = image_claims
    return preparations, {"inputs": deepcopy(b.get("mediaInputs", [])),
                          "targets": [t for t, _ in targets], **result}


def _bind_image_cohort_context(drafts):
    """Bind the available selected scenes across an immutable cohort.

    Separate producer batches from this cohort see the same review context.
    No fabricated prior images or unrelated inventory-wide comparisons.
    """
    scenes = []
    for draft in drafts:
        contract = draft["curriculumContract"]
        for slot, claims in contract.get("imageSemanticClaims", {}).items():
            if "scene" not in claims:
                continue
            context = claims["identity"]["context"]
            scenes.append((draft, slot, claims, context))
    for draft, slot, claims, context in scenes:
        peers = {}
        target = context["targetRef"]["id"]
        related = {target, *(r["_id"] for key in ("siblingSenses", "homographSenses", "relatedSenses")
                             for r in context.get(key, []))}
        actor = claims["actorGate"]
        for _, _, other, other_context in scenes:
            other_target = other_context["targetRef"]["id"]
            if (other_target == target and other["prompt"] == claims["prompt"]):
                # Compatible reuse of the same scene is not a second mascot.
                continue
            if other_target not in related and not (actor["requiresPeople"] and other["actorGate"]["requiresPeople"]):
                continue
            appearance = other["actorGate"]["characterAppearance"]
            if actor["requiresPeople"] and other["actorGate"]["requiresPeople"]:
                own = {tuple(c[k].strip().casefold() for k in ("age", "hair", "clothing"))
                       for c in actor["characterAppearance"]}
                theirs = {tuple(c[k].strip().casefold() for k in ("age", "hair", "clothing"))
                          for c in appearance}
                _require(not own.intersection(theirs), "CURRICULUM_IMAGE_ACTOR_APPEARANCE_REUSED")
            peer = {"targetRef": other_context["targetRef"], "scene": other["scene"],
                    "promptDigest": _hash(other["prompt"]), "contrast": other["contrast"],
                    "counterfactual": other["counterfactual"], "actorGate": other["actorGate"]}
            peers[_hash(peer)] = peer
        claims["peerScenes"] = {"coverage": "AVAILABLE_IMMUTABLE_COHORT_SCENES_ONLY",
            "scenes": [peers[k] for k in sorted(peers)],
            "reviewCriterion": "Preserve semantic distinctions and vary actor appearance across distinct scenes; do not claim comparison with unavailable earlier scenes."}
        contract = draft["curriculumContract"]
        preparation = next(p for p in contract["mediaPreparation"] if p["slot"] == slot)
        preparation["semanticClaims"]["peerScenes"] = claims["peerScenes"]
        reconciliation = contract["mediaReconciliation"]
        row = next(r for t,r in zip(reconciliation["targets"], reconciliation["requirements"], strict=True)
                   if t["slot"] == slot)
        row["useBindingDigest"] = _hash({"use": row["useBindingDigest"], "peerScenes": claims["peerScenes"]})
    for draft in drafts:
        draft["snapshotDigest"] = _hash({k:v for k,v in draft.items() if k != "snapshotDigest"})


def produce_text_cohort(briefs, *, ledger, lexical_schemas, schemas, authority, historical=False,
                        curriculum_targets=None, memberships=None, test_only=False, verify_replay=None):
    """Materialize exact revision-bound drafts, never publish.

    Historical serialization is not a permission to bypass the active targets.
    Only the trusted immutable Factory replay adapter may reproduce old briefs.
    Synthetic pre-R02 contract tests use an explicit, isolated fixture mode.
    """
    from .eligibility import _trusted

    _require(isinstance(briefs, list) and bool(briefs), "EMPTY_COHORT")
    if curriculum_targets is None:
        _require((test_only is True and not historical
                  and all(b.get("provenance", {}).get("currentAuthoring", {}).get("method") == "test-only"
                          for b in briefs))
                 or _trusted(verify_replay, briefs=deepcopy(briefs), authority=authority),
                 "CURRICULUM_AUTHORITY_REQUIRED")
    _require(state_valid(ledger) and validate_dataset(
        ledger["records"], lexical_schemas, publication=False, publication_issue_limit=0)["valid"],
        "INVALID_LEDGER")
    index = {r["_id"]: {**r, "revision": r.get("revision", 1)} for r in ledger["records"]}
    drafts, ids, shared_index = [], set(), {}
    curriculum_slots = set()
    for brief in briefs:
        b = deepcopy(brief)
        recipe, objective, response = b["recipe"], b["objective"], b["response"]
        kind, mode = response["interactionKind"], response["variant"]
        expanded = "sourceInputs" in b
        curriculum = None
        if curriculum_targets is not None or "curriculumBinding" in b or "learningContent" in b:
            _require(not historical, "CURRICULUM_HISTORICAL_MODE_INVALID")
            curriculum = _curriculum_brief(b, curriculum_targets, memberships, index, schemas, authority)
            binding = curriculum["binding"]
            key = (binding["pool"], binding["phase"], binding["slot"])
            _require(key not in curriculum_slots, "CURRICULUM_DUPLICATE_SLOT")
            curriculum_slots.add(key)
            for use in curriculum["learningContent"]:
                source = use["source"]
                identity = (source["id"], source["revision"])
                _require(identity not in shared_index or shared_index[identity] == source,
                         "SHARED_SOURCE_REVISION_CONFLICT")
                shared_index[identity] = source
            curriculum["evidenceScope"] = "TEST_ONLY" if test_only is True else "UNAUTHORIZED_PREPARATION"
        recipe_contract = authority.recipes.get(recipe)
        _require(recipe_contract is not None and kind in recipe_contract.branches
                 and mode in _VARIANTS.get(kind, ()), "PRODUCT_RECIPE_RESPONSE_MISMATCH")
        if expanded:
            _require(not historical and bool(recipe_contract.source_modes), "SOURCE_AUTHORITY_UNVERIFIED")
        else:
            _require((recipe, kind) in TEXT_BRANCHES and mode in _LEGACY_VARIANTS[kind]
                     and "qualificationScope" not in b, "DEFERRED_BRANCH")
        answer = b["answer"]
        declared_sentence_format = (recipe in {"N2-08", "N2-09"} and curriculum is not None
                                    and kind == "short_text"
                                    and answer.get("formattingNotAssessed") is True
                                    and answer.get("normalization") == "sentence_form")
        _require(answer.get("normalization") != "sentence_form" or
                 (recipe == "K4-32" and kind == "short_text" and answer.get("reviewMode") != "self_review")
                 or declared_sentence_format, "NORMALIZATION_SCOPE_INVALID")
        _require("formattingNotAssessed" not in answer or declared_sentence_format,
                 "NORMALIZATION_SCOPE_INVALID")
        _require(b["answer"].get("normalization") != "dictation_words" or
                 (recipe == "K1-16" and kind == "short_text" and expanded),
                 "NORMALIZATION_SCOPE_INVALID")
        _require(objective in authority.objectives and
                 (recipe, kind) in authority.objectives[objective].supported and
                 (recipe, kind) not in authority.objectives[objective].incompatible, "OBJECTIVE_MISMATCH")
        _require(type(b["revision"]) is int and b["revision"] >= 1
                 and type(b["correctionRoundsUsed"]) is int and 0 <= b["correctionRoundsUsed"] <= 2
                 and b["role"] in (("practice", "independent", "self_review") if curriculum else ("practice", "independent")), "INVALID_DRAFT_LINEAGE")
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
            _require(curriculum is not None or b["role"] != "independent" or scope == "text_activity", "INDEPENDENT_MEDIA_USE_INVALID")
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
        media_blocked = (curriculum is not None and validation["status"] == "BLOCKED"
                         and not validation["truncated"] and bool(validation["diagnostics"])
                         and all(d["status"] == "BLOCKED" and d["code"] in {
                             "MEDIA_ACOUSTIC_CONTROL_UNSUPPORTED", "MEDIA_SINGLE_UTTERANCE_UNSUPPORTED",
                             "MEDIA_DIALOGUE_CONFIGURATION_UNSUPPORTED", "MEDIA_DIALOGUE_SPEAKERS_REQUIRED",
                             "MEDIA_TRANSCRIPT_UNVERIFIED"} for d in validation["diagnostics"]))
        _require(validation["status"] == "PASS" or media_blocked, str(validation["diagnostics"]))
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
        if curriculum is not None:
            prepared, reconciliation = _curriculum_media(b, curriculum, item, spec, extra,
                tuple(index[k] for k in sorted(seen)), schemas, inventory=index)
            curriculum["mediaPreparation"] = prepared
            curriculum["mediaReconciliation"] = reconciliation
            draft["curriculumContract"] = curriculum
        if test_only is True:
            draft["evidenceScope"] = "TEST_ONLY"
        draft["snapshotDigest"] = _hash(draft)
        drafts.append(draft)
    if curriculum_targets is not None:
        _bind_image_cohort_context(drafts)
        # Mechanical exact-content and reviewed-equivalence collision checks.
        # Different text/UUID alone does not establish unseen status; the
        # independent reviewer must additionally authenticate exposure history.
        rows, independent = [], set()
        for b in briefs:
            fid = b["candidateId"]
            rows.append({**b["family"], "reviewedFamilyId": b["family"]["familyId"],
                         "familyId": fid, "sourceContentDigest": _hash([r["content"] for r in b["sourceInputs"]]),
                         "sourceContentDigests": [_hash(r["content"]) for r in b["sourceInputs"]]})
            if b["role"] == "independent":
                independent.add(fid)
            for n, use in enumerate(b["learningContent"]):
                ident = f"{fid}:instruction:{n}"
                values = use.get("family", {})
                rows.append({"familyId": ident,
                             "solutionFamily": values.get("solutionFamily", ident),
                             "stimulusFamily": values.get("stimulusFamily", ident),
                             "sourceContentDigest": _hash([use["source"]["content"]]),
                             "sourceContentDigests": [_hash(use["source"]["content"])]})
        components = group_exposure_families(rows)
        for fid in independent:
            _require(not any(other != fid and components[other] == components[fid]
                             for other in components), "CURRICULUM_COHORT_EXPOSURE_CONFLICT")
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
        for field in ("solutionFamily", "stimulusFamily", "reviewedFamilyId", "sourceContentDigest"):
            if field not in row and field in {"reviewedFamilyId", "sourceContentDigest"}:
                continue
            value = row[field]
            _require(isinstance(value,str) and value.strip(), "FAMILY_EQUIVALENCE_UNVERIFIED")
            key=(field,value)
            if key in seen:
                a,b=sorted((root(fid),root(seen[key])))
                parent[b]=a
            else:
                seen[key]=fid
        source_digests = row.get("sourceContentDigests", [])
        _require(isinstance(source_digests, list) and all(isinstance(d, str) and d for d in source_digests),
                 "FAMILY_EQUIVALENCE_UNVERIFIED")
        for digest in source_digests:
            key = ("sourceContentDigests", digest)
            if key in seen:
                a, b = sorted((root(fid), root(seen[key])))
                parent[b] = a
            else:
                seen[key] = fid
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


def allocate_multimodal_targets(plan, *, authority, historical=False):
    """Project conditional media *requirements*, not unique assets, from TASK 03.

    The caller supplies independently resolved Product authority. No source
    identity, acoustic realization, image classification or eligibility is
    invented by this projection.
    """
    from .foundation_authority import index_foundation_authorities

    closure = plan.get("targetSelection", {}).get("curriculumClosure")
    _require(historical is True and (closure is None or
             closure.get("task") == "FOUNDATION-44-TASK-05-R01"),
             "CURRICULUM_HISTORICAL_REPLAY_REQUIRED")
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



def _reconcile_curriculum_capacity_detailed(targets, pools, contexts, groups, memberships, frozen,
                                            index, inventory, scope, verify_inventory):
    """Match independently authenticated, current eligible families to exact slots.

    Use the existing maximum-compatible-capacity allocator, including its
    transitive source/solution equivalence grouping. An admission authenticates
    the existing quality decision, current snapshot, exact use compatibility,
    and exposure history. It does not turn a proposed draft into eligible stock.
    TEST_ONLY admissions can never affect the genuine allocation.
    """
    from datetime import datetime, timezone
    from .eligibility import _fresh, _trusted, prepare_foundation_text_review

    _require(scope in {"GENUINE", "TEST_ONLY"} and isinstance(inventory, (list, tuple)),
             "CURRICULUM_INVENTORY_SCOPE_INVALID")
    now = datetime.now(timezone.utc)
    slots = {}
    for pool in pools:
        entry, spec = contexts[pool["pool"]]
        for phase in ("base", "reserve"):
            for n, slot in enumerate(pool[phase + "Slots"]):
                ref = slot["focusRef"]
                required = {ref, *spec["supportGroupRefs"]}
                resolved = required <= set(frozen)
                key = (pool["pool"], phase, n)
                slots[key] = {"pool": pool["pool"], "phase": phase, "slot": n,
                    "groupRef": ref, "memberId": slot["memberId"],
                    "sourceMode": slot["sourceMode"], "role": pool["role"],
                    "objective": entry["objective"], "recipe": entry["recipe"],
                    "branch": entry["branch"], "cohort": spec["cohort"],
                    "membershipDigest": _hash({r: memberships[r] for r in required}) if resolved else None,
                    "supportRefs": spec["supportGroupRefs"], "resolved": resolved,
                    "eligibleFamilyIds": [], "compatibleMemberIds": {}, "admittedMembers": []}
    diagnostics = {}
    admitted = {}
    equivalences = []
    exposed = {"solutionFamily": set(), "stimulusFamily": set()}
    for n, admission in enumerate(inventory):
        cid = f"unresolved:{n}"
        try:
            snapshot = admission["snapshot"]
            draft = snapshot["draft"]
            cid = draft["candidateId"]
            _require(admission["scope"] == scope, "CURRICULUM_INVENTORY_SCOPE_MISMATCH")
            _require(_trusted(verify_inventory, admission=deepcopy(admission)),
                     "CURRICULUM_INVENTORY_ADMISSION_UNVERIFIED")
            synthetic = (draft.get("evidenceScope") == "TEST_ONLY"
                         or draft.get("curriculumContract", {}).get("evidenceScope") == "TEST_ONLY"
                         or draft.get("provenance", {}).get("currentAuthoring", {}).get("method") == "test-only")
            _require(synthetic == (scope == "TEST_ONLY"), "CURRICULUM_INVENTORY_SCOPE_MISMATCH")
            family = draft["family"]
            _require(isinstance(family, dict) and all(isinstance(family.get(k), str) and family[k].strip()
                     for k in ("solutionFamily", "stimulusFamily"))
                     and ("familyId" not in family or isinstance(family["familyId"], str) and family["familyId"].strip()),
                     "CURRICULUM_FAMILY_EQUIVALENCE_UNVERIFIED")
            exposure = admission["exposure"]
            _require(exposure["state"] in {"UNSEEN", "EXPOSED", "UNKNOWN"}
                     and all(isinstance(exposure.get(k), list) and
                             all(isinstance(v, str) and v for v in exposure[k])
                             for k in ("solutionFamilies", "stimulusFamilies")),
                     "CURRICULUM_EXPOSURE_UNVERIFIED")
            exposed["solutionFamily"].update(exposure["solutionFamilies"])
            exposed["stimulusFamily"].update(exposure["stimulusFamilies"])
            if exposure["state"] == "EXPOSED":
                for field in exposed:
                    exposed[field].add(family[field])
            # Source payload identity is independent of UUID and provenance.
            core, answer, *extra = draft["records"]
            shared = {(r["id"], r["revision"]): r["content"] for r in extra if r["kind"] == "stimulus"}
            source_payload = [r["content"] if r["binding"] == "embedded"
                              else shared[r["ref"]["id"], r["ref"]["revision"]] for r in core["sources"]]
            equivalences.append({"familyId": cid, "solutionFamily": family["solutionFamily"],
                                 "stimulusFamily": family["stimulusFamily"],
                                 "reviewedFamilyId": family.get("familyId", cid),
                                 "sourceContentDigest": _hash(source_payload),
                                 "sourceContentDigests": [_hash(s) for s in source_payload]})
            _require(cid not in admitted, "CURRICULUM_INVENTORY_DUPLICATE")
            _require(admission.get("status") == "verified" and _fresh(admission, now),
                     "CURRICULUM_INVENTORY_INACTIVE")
            assessment = admission["assessment"]
            _require(assessment.get("outcome") == "ELIGIBLE" and not assessment.get("reasons")
                     and isinstance(assessment.get("consumerSnapshot"), dict),
                     "CURRICULUM_INVENTORY_NOT_ELIGIBLE")
            consumer = assessment["consumerSnapshot"]
            _require((consumer.get("evidenceScope") == "TEST_ONLY") == (scope == "TEST_ONLY"),
                     "CURRICULUM_INVENTORY_SCOPE_MISMATCH")
            # The existing handoff verifies source/AnswerSpec shape and digest.
            handoff = prepare_foundation_text_review(snapshot,
                verify_snapshot=lambda *, snapshot: snapshot == admission["snapshot"])
            binding = assessment["binding"]
            _require(all(binding.get(k) == v for k, v in handoff["binding"].items())
                     and consumer["binding"] == binding
                     and consumer["content"] == handoff["candidate"]["content"]
                     and consumer["dependencies"] == handoff["dependencies"]
                     and consumer.get("contractVersion") == "content-quality-02/foundation-text/v1"
                     and consumer.get("qaRunId") == assessment.get("qaRunId") and consumer.get("qaRunId")
                     and consumer.get("evidenceIds") == assessment.get("evidenceIds")
                     and consumer.get("evidenceIds") and consumer.get("rightsEvidenceId")
                     and consumer.get("family") == family and consumer.get("familyEquivalenceVerified") is True,
                     "CURRICULUM_INVENTORY_DECISION_STALE")
            _require(all(dep["id"] in index
                         and index[dep["id"]]["revision"] == dep["revision"]
                         and _hash(index[dep["id"]]) == dep["recordDigest"]
                         and index[dep["id"]].get("lifecycleStatus") == "active"
                         for dep in handoff["dependencies"]), "CURRICULUM_INVENTORY_DEPENDENCY_STALE")
            _require(draft.get("contractVersion") == "foundation-text/v2",
                     "CURRICULUM_INVENTORY_CONTRACT_INVALID")
            _require(isinstance(admission["compatibilities"], list)
                     and isinstance(admission.get("instructionalUses", []), list),
                     "CURRICULUM_CAPACITY_INCOMPATIBLE")
            admitted[cid] = (admission, family, core, answer["answer"], source_payload)
        except (KeyError, TypeError, AttributeError, IndexError):
            diagnostics.setdefault(cid, []).append("CURRICULUM_INVENTORY_INVALID")
        except ValueError as exc:
            diagnostics.setdefault(cid, []).append(str(exc))
    # Conflicting duplicate admissions fail closed for that identity, not
    # last-writer-wins. Keep independently reviewed exposed families in scope.
    ids = Counter(r["familyId"] for r in equivalences)
    for cid, count in ids.items():
        if count > 1:
            admitted.pop(cid, None)
            diagnostics.setdefault(cid, []).append("CURRICULUM_INVENTORY_DUPLICATE")
    equivalents = []
    for n, row in enumerate(equivalences):
        if ids[row["familyId"]] > 1:
            equivalents.append({**row, "familyId": "conflict:" + str(n) + ":" + row["familyId"],
                                "reviewedFamilyId": "conflict:" + row["familyId"]})
        else:
            equivalents.append(row)
    components = group_exposure_families(equivalents)
    exposed_components = {components[r["familyId"]] for r in equivalents
                          if any(r[k] in values for k, values in exposed.items())}
    from .contracts import value_at, MISSING
    instruction_refs = {ref for _, spec in contexts.values() for ref in spec["instructionalGroupRefs"]}
    instruction_media = {ref for ref in instruction_refs if any(
        groups[ref]["modalityRequirements"][m] == "REQUIRED" for m in ("audio", "image"))}
    instruction_media.update(ref for _, spec in contexts.values()
        if spec["modalities"]["learningContent"]["audio"] == "REQUIRED"
        for ref in spec["instructionalGroupRefs"])
    instruction_uses = {}
    for cid, (admission, family, core, answer, sources) in admitted.items():
        draft = admission["snapshot"]["draft"]
        consumer = admission["assessment"]["consumerSnapshot"]
        known = {b["ref"]["id"]: b for b in core["knowledgeBindings"]}
        deps = {d["id"]: d for d in draft["dependencies"]}
        for use in admission.get("instructionalUses", []):
            try:
                ref, member_id = use["groupRef"], use["memberId"]
                member = frozen.get(ref, {}).get(member_id)
                path = use["sourcePath"]
                value = value_at(consumer["content"], path)
                _require(ref in instruction_refs and member is not None
                         and draft["role"] in {"practice", "self_review"}
                         and use["planSHA256"] == targets.plan_sha256
                         and use["membershipDigest"] == _hash({ref: memberships[ref]})
                         and use["use"] in {"contrastive_example", "contextual_example", "explanation",
                                           "teaching_passage", "teaching_dialogue", "model_response", "remediation"}
                         and value is not MISSING
                         and (path == "/answerSpec/explanationVi"
                              or (path.startswith("/item/sources/") and isinstance(value, dict)
                                  and value.get("binding") == "embedded")
                              or (path.startswith("/sharedSources/") and isinstance(value, dict)
                                  and value.get("kind") == "stimulus"))
                         and use["sourceDigest"] == _hash(value)
                         and use["sourceRevision"] == (value["revision"] if isinstance(value, dict)
                                                      and value.get("kind") == "stimulus" else draft["revision"]),
                         "CURRICULUM_INSTRUCTION_CAPACITY_INCOMPATIBLE")
                required = [member, *memberships[ref]["prerequisites"]]
                _require(all(deps.get(d["id"]) == d and known.get(d["id"], {}).get("role") == "Required"
                             for d in required), "CURRICULUM_INSTRUCTION_CAPACITY_KNOWLEDGE_MISMATCH")
                _require(ref not in instruction_media, "CURRICULUM_INSTRUCTION_MEDIA_UNVERIFIED")
                if groups[ref]["knowledgeType"] in {"semantic", "grammatical", "morphological", "phonological", "orthographic"}:
                    _require(use["use"] == "contrastive_example", "CURRICULUM_CONTRASTIVE_INSTRUCTION_MISSING")
                instruction_uses.setdefault((ref, member_id), set()).add((cid, use["sourceDigest"]))
                # Planned teaching exposure is incompatible with an unseen use
                # of the same reviewed family component in this allocation.
                exposed_components.add(components[cid])
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "CURRICULUM_INSTRUCTION_CAPACITY_INCOMPATIBLE"
                diagnostics.setdefault(cid, []).append(reason)
    for cid, (admission, family, core, answer, sources) in admitted.items():
        draft = admission["snapshot"]["draft"]
        known = {b["ref"]["id"]: b for b in core["knowledgeBindings"]}
        deps = {d["id"]: d for d in draft["dependencies"]}
        role = draft["role"]
        modes = draft.get("sourceModalities")
        if modes is None:
            modes = ["text"] * len(sources)
        if role == "independent" and (admission["exposure"]["state"] != "UNSEEN"
                or components[cid] in exposed_components
                or not independent_family_valid(draft["recipe"], answer, family)):
            diagnostics.setdefault(cid, []).append("CURRICULUM_INDEPENDENT_EXPOSED")
            continue
        for use in admission["compatibilities"]:
            try:
                target = slots[use["pool"], use["phase"], use["slot"]]
                ref = target["groupRef"]
                member = frozen.get(ref, {}).get(use["memberId"])
                _require(target["resolved"] and member is not None
                         and target["memberId"] in (None, member["id"])
                         and target["groupRef"] == use["groupRef"]
                         and target["membershipDigest"] == use["membershipDigest"]
                         and use["planSHA256"] == targets.plan_sha256
                         and role == target["role"]
                         and core["response"]["interactionKind"] == target["branch"]
                         and draft["recipe"] == target["recipe"]
                         and use["sourceMode"] == target["sourceMode"] == "+".join(modes),
                         "CURRICULUM_CAPACITY_INCOMPATIBLE")
                required = [member, *memberships[ref]["prerequisites"]]
                for support in target["supportRefs"]:
                    required.extend(frozen[support].values())
                    required.extend(memberships[support]["prerequisites"])
                _require(all(deps.get(d["id"]) == d and known.get(d["id"], {}).get("role") == "Required"
                             for d in required), "CURRICULUM_CAPACITY_KNOWLEDGE_MISMATCH")
                if cid in target["compatibleMemberIds"]:
                    _require(target["compatibleMemberIds"][cid] == member["id"],
                             "CURRICULUM_CAPACITY_MEMBER_CONFLICT")
                target["compatibleMemberIds"][cid] = member["id"]
                if cid not in target["eligibleFamilyIds"]:
                    target["eligibleFamilyIds"].append(cid)
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "CURRICULUM_CAPACITY_INCOMPATIBLE"
                diagnostics.setdefault(cid, []).append(reason)
    slot_list = list(slots.values())
    requests = [{"pool": str(n), "role": slot["role"], "priority": 0 if slot["phase"] == "base" else 1,
                 "opportunities": 1, "opportunitiesPerFamily": 1, "eligibleFamilyIds": slot["eligibleFamilyIds"]}
                for n, slot in enumerate(slot_list)]
    allocation = allocate_demand(requests, capacity_groups=components)
    dimensions = {k: {} for k in ("byLevel", "byCompetency", "byRecipe", "byObjective", "byBranch",
                                  "byCohort", "byRole", "byGroup", "byMember", "byModality", "byPool")}
    total = Counter()
    available, consumed = set(), set()
    for slot, row in zip(slot_list, allocation, strict=True):
        phase = slot["phase"]
        options = {components[x] for x in slot["eligibleFamilyIds"]}
        reused = set(row["reusedFamilyIds"])
        slot["availableCompatibleCapacity"] = len(options)
        slot["admittedReuse"] = len(reused)
        slot["admittedFamilyIds"] = sorted(reused)
        for component in sorted(reused):
            candidate = min(x for x in slot["eligibleFamilyIds"] if components[x] == component)
            slot["admittedMembers"].append({"candidateId": candidate, "capacityId": component,
                "memberId": slot["compatibleMemberIds"][candidate]})
        slot["missingCoverage"] = row["missingFamilies"]
        slot["unresolvedEvidence"] = not bool(reused)
        available.update(options)
        consumed.update(reused)
        values = Counter(requiredCoverage=1, resolvedMembership=int(slot["resolved"]),
                         availableCompatibleCoverage=int(bool(options)), admittedReuse=len(reused),
                         missingCoverage=row["missingFamilies"], unresolvedEvidence=int(not reused))
        values["required" + phase.title() + "Families"] = 1
        values["missing" + phase.title() + "Families"] = row["missingFamilies"]
        total.update(values)
        keys = [("byLevel", slot["objective"][:2]), ("byCompetency", slot["recipe"][:2]),
                ("byRecipe", slot["recipe"]), ("byObjective", slot["objective"]),
                ("byBranch", slot["recipe"] + ":" + slot["branch"]), ("byCohort", slot["cohort"]),
                ("byRole", slot["role"]), ("byGroup", slot["groupRef"]), ("byPool", slot["pool"])]
        if slot["memberId"] is not None:
            keys.append(("byMember", slot["memberId"]))
        elif slot["admittedMembers"]:
            # A representative observation belongs to its actual member;
            # it must never imply assessment of every member of the group.
            keys.extend(("byMember", r["memberId"]) for r in slot["admittedMembers"])
        keys.extend(("byModality", m) for m in sorted(set(slot["sourceMode"].split("+"))))
        for dim, key in keys:
            acc = dimensions[dim].setdefault(key, {"counts": Counter(), "available": set(), "used": set()})
            acc["counts"].update(values)
            acc["available"].update(options)
            acc["used"].update(reused)
    total["availableCompatibleCapacity"] = len(available)
    total["excessCapacity"] = len(available - consumed)
    instruction_by_group = {}
    for ref in sorted(instruction_refs):
        members = frozen.get(ref, {})
        uses = {m: sorted(instruction_uses.get((ref, m), ())) for m in members}
        admitted_uses = sum(bool(v) for v in uses.values())
        instruction_by_group[ref] = {"requiredCoverage": len(members) or 1,
            "resolvedMembership": len(members), "availableCompatibleCoverage": admitted_uses,
            "admittedReuse": admitted_uses, "missingCoverage": (len(members) or 1) - admitted_uses,
            "unresolvedEvidence": (len(members) or 1) - admitted_uses,
            "missingMemberIds": sorted(m for m in members if not uses[m]),
            "compatibleSourceUses": uses}
    def instruction_counts(refs):
        counts = Counter(requiredCoverage=0, resolvedMembership=0, availableCompatibleCoverage=0,
                         admittedReuse=0, missingCoverage=0, unresolvedEvidence=0)
        for ref in refs:
            counts.update({k: v for k, v in instruction_by_group[ref].items() if type(v) is int})
        return dict(counts)
    instruction_dims = {k: {} for k in ("byLevel", "byCompetency", "byRecipe", "byObjective",
                                       "byBranch", "byCohort")}
    for entry, spec in contexts.values():
        refs = set(spec["instructionalGroupRefs"])
        for dim, key in (("byLevel", entry["objective"][:2]), ("byCompetency", entry["recipe"][:2]),
                         ("byRecipe", entry["recipe"]), ("byObjective", entry["objective"]),
                         ("byBranch", entry["recipe"] + ":" + entry["branch"]), ("byCohort", spec["cohort"])):
            instruction_dims[dim].setdefault(key, set()).update(refs)
    instruction_report = {"all": instruction_counts(instruction_refs),
                          "byGroup": instruction_by_group,
                          **{dim: {k: instruction_counts(refs) for k,refs in rows.items()}
                             for dim,rows in instruction_dims.items()}}
    base_consumed = {c for slot in slot_list if slot["phase"] == "base" for c in slot["admittedFamilyIds"]}
    report = {"scope": scope, "all": dict(total), "instructionalCoverage": instruction_report,
              "qualifiedFamilyCount": len(admitted),
              "qualifiedCapacityComponents": len({components[cid] for cid in admitted}),
              "unresolvedInventoryEvidence": len(diagnostics),
              **{dim: {key: {**dict(v["counts"]), "availableCompatibleCapacity": len(v["available"]),
                             "excessCapacity": len(v["available"] - consumed)} for key, v in rows.items()}
                 for dim, rows in dimensions.items()},
              "slots": slot_list, "diagnostics": {k: sorted(set(v)) for k,v in diagnostics.items()},
              "productionAuthorized": False, "publicationEligible": False}
    capacity_index = {"scope": scope, "admitted": admitted, "components": components,
                      "exposed_components": exposed_components, "base_consumed_components": base_consumed,
                      "slots": slot_list}
    return report, capacity_index


def _reconcile_curriculum_capacity(targets, pools, contexts, groups, memberships, frozen,
                                   index, inventory, scope, verify_inventory):
    """Match independently authenticated, current eligible families to exact slots."""
    return _reconcile_curriculum_capacity_detailed(
        targets, pools, contexts, groups, memberships, frozen,
        index, inventory, scope, verify_inventory)[0]


def _curriculum_media_counts(rows):
    """Count use bindings and union the existing DATA-04 material keys.

    Subtotals sharing a group, branch or compatible specification are not
    additive. A ready specification is not a verified asset.
    """
    counts = Counter(dict.fromkeys((
        "consumerRequirementBindings", "requiredBindings", "optionalBindings", "notApplicableBindings",
        "requiredAudioBindings", "requiredImageBindings", "selectedOptionalBindings",
        "unselectedOptionalBindings", "noneImageBindings", "unresolvedMembershipBindings",
        "unresolvedSelectionBindings", "demandBindings", "selectedGenerationBindings",
        "missingSpecifications", "blockedSpecifications", "readyBindings", "pendingSemanticReviewBindings",
        "selectedAudioBindings", "selectedImageBindings", "minimumAudioUtteranceBindings",
        "knownAudioUtteranceBindings", "unknownAudioUtteranceBindings", "knownAudioAssemblyBindings",
        "minimumAudioAssemblyBindings", "aiSceneRequirementBindings", "deterministicGraphicRequirementBindings",
        "unresolvedImageOriginBindings", "verifiedReuseBindings", "simulatedReuseBindings"), 0))
    ready, assets, simulated, pending, genuine_pending = {}, set(), set(), set(), set()
    classifications = Counter(dict.fromkeys(("DIRECT", "CONTEXTUAL", "NONE", "UNRESOLVED"), 0))
    for row in rows:
        requirement, modality = row["requirement"], row["modality"]
        required = requirement == "REQUIRED"
        optional = requirement == "OPTIONAL"
        demand = required or (optional and row["selected"] and row.get("classification") != "NONE")
        counts["consumerRequirementBindings"] += 1
        counts["requiredBindings"] += required
        counts["optionalBindings"] += optional
        counts["notApplicableBindings"] += requirement == "NOT_APPLICABLE"
        if required:
            counts["required" + modality.title() + "Bindings"] += 1
        counts["selectedOptionalBindings"] += optional and row["selected"]
        counts["unselectedOptionalBindings"] += optional and not row["selected"]
        counts["noneImageBindings"] += modality == "image" and row.get("classification") == "NONE"
        if modality == "image" and row["selected"]:
            classifications[row.get("classification") or "UNRESOLVED"] += 1
        counts["unresolvedMembershipBindings"] += demand and row["unresolvedMembership"]
        counts["demandBindings"] += demand
        counts["selectedGenerationBindings"] += row["generationDemand"]
        counts["unresolvedSelectionBindings"] += demand and not row["generationDemand"]
        if row["generationDemand"]:
            counts["selected" + modality.title() + "Bindings"] += 1
        status = row["specificationReadiness"]
        counts["missingSpecifications"] += demand and status not in ("READY", "REVIEW_REQUIRED")
        counts["pendingSemanticReviewBindings"] += status == "REVIEW_REQUIRED"
        counts["blockedSpecifications"] += demand and status == "BLOCKED"
        if modality == "audio" and demand:
            minimum = row.get("minimumTurns", 1)
            counts["minimumAudioUtteranceBindings"] += minimum
            counts["minimumAudioAssemblyBindings"] += minimum > 1
            if row.get("audioUtterances") is None:
                counts["unknownAudioUtteranceBindings"] += 1
            else:
                counts["knownAudioUtteranceBindings"] += row["audioUtterances"]
                counts["knownAudioAssemblyBindings"] += row["audioUtterances"] > 1
        if modality == "image" and demand:
            origin = row.get("renderingOrigin") or row.get("plannedOrigin")
            counts[{"ai_pre_generated": "aiSceneRequirementBindings",
                    "deterministic_static_png_svg": "deterministicGraphicRequirementBindings"}.get(
                       origin, "unresolvedImageOriginBindings")] += 1
        if status == "READY":
            key = row["compatibilityKey"]
            ready.setdefault(key, row)
            counts["readyBindings"] += 1
            if not row.get("verifiedAssets"):
                genuine_pending.add(key)
            if row.get("verifiedAssets"):
                assets.update(row["verifiedAssets"])
                counts["verifiedReuseBindings"] += 1
            elif row.get("simulatedAssets"):
                simulated.update(row["simulatedAssets"])
                counts["simulatedReuseBindings"] += 1
            else:
                pending.add(key)
    audio = [r for r in ready.values() if r["modality"] == "audio"]
    image = [r for r in ready.values() if r["modality"] == "image"]
    return {**counts, "imageClassifications": dict(classifications),
            "uniqueReadySpecifications": len(ready),
            "uniqueReadyAudioSpecifications": len(audio),
            "uniqueReadyImageSpecifications": len(image),
            "compatibleRepeatedSpecificationBindings": counts["readyBindings"] - len(ready),
            "audioUtterancesAcrossUniqueReadySpecs": sum(r["audioUtterances"] for r in audio),
            "audioAssembliesAcrossUniqueReadySpecs": sum(r["audioUtterances"] > 1 for r in audio),
            "aiImageSpecifications": sum(r["renderingOrigin"] == "ai_pre_generated" for r in image),
            "deterministicImageSpecifications": sum(r["renderingOrigin"] == "deterministic_static_png_svg" for r in image),
            "actualGeneratedAssets": None, "eligibleReusableAssets": None,
            "verifiedReusableAssetsCredited": len(assets), "simulatedReusableAssetsCredited": len(simulated),
            "remainingDemandBindings": counts["demandBindings"] - counts["verifiedReuseBindings"] - counts["simulatedReuseBindings"],
            "remainingGenuineDemandBindings": counts["demandBindings"] - counts["verifiedReuseBindings"],
            "remainingReadySpecificationDemand": len(pending),
            "remainingGenuineReadySpecificationDemand": len(genuine_pending),
            "remainingProductionDemand": None}


def _curriculum_media_summary(rows):
    dimensions = {name: {} for name in ("byLayer", "byModality", "byLevel", "byCompetency",
        "byObjective", "byRecipe", "byBranch", "byCohort", "byGroup", "byMember", "byRole")}
    for row in rows:
        keys = [("byLayer", row["layer"]), ("byModality", row["modality"]),
                ("byLevel", row["objective"][:2]), ("byCompetency", row["recipe"][:2]),
                ("byObjective", row["objective"]), ("byRecipe", row["recipe"]), ("byGroup", row["groupRef"])]
        if row["memberId"] is not None:
            keys.append(("byMember", row["memberId"]))
        for dim, field in (("byBranch", "branches"), ("byCohort", "cohorts"), ("byRole", "roles")):
            keys.extend((dim, value) for value in row[field])
        for dim, key in keys:
            dimensions[dim].setdefault(key, []).append(row)
    result = {"all": _curriculum_media_counts(rows)}
    for dim, buckets in dimensions.items():
        result[dim] = {key: _curriculum_media_counts(bucket) for key, bucket in sorted(buckets.items())}
        if dim == "byGroup":
            for key, bucket in buckets.items():
                result[dim][key]["byLayer"] = {layer: _curriculum_media_counts(
                    [r for r in bucket if r["layer"] == layer])
                    for layer in ("knowledge", "learningContent", "exercise")}
    return result


def _curriculum_media_demand(branches, groups, pools, frozen, drafts=(), *,
                             asset_admissions=(), verify_asset_use=None, test_only=False):
    """Overlay actual producer requirements on the selected conditional floor.

    A group/member has one baseline use per layer, modality and requirement
    class. Branch and cohort views attribute equal obligations without multiplying
    them; differing branch requirement classes remain distinct.
    Distinct material/instructional uses in prepared briefs remain distinct.
    Exercise uses bind the exact expanded pool slot and source index.
    """
    from .whole_app import select_media_target
    from .eligibility import _fresh, _trusted
    from datetime import datetime, timezone

    recommended = [entry for entry in branches if entry["targetSpecification"]["recommended"]]
    by_pool = {p["pool"]: (entry, entry["targetSpecification"])
               for entry in recommended for p in entry["targetSpecification"]["rolePools"]}
    by_branch = {(e["objective"], e["recipe"], e["branch"]): e["targetSpecification"] for e in recommended}
    planned = {}
    def row_for(key, layer, modality, requirement, entry, spec, ref, member, minimum=1, origin=None,
                role=None):
        # Conditional rows use the same selection contract as real producer
        # rows, with no invented classification or source specification.
        target = {"consumer": "conditional:" + _hash(key), "slot": layer, "modality": modality,
                  "requirement": requirement, "selected": requirement == "REQUIRED"}
        row = {**select_media_target(target), **target, "compatibilityKey": None,
               "layer": layer, "groupRef": ref, "memberId": member,
               "objective": entry["objective"], "recipe": entry["recipe"],
               "branches": [entry["recipe"] + ":" + entry["branch"]],
               "cohorts": [spec["cohort"]], "roles": [role] if role else sorted(p["role"] for p in spec["rolePools"]),
               "minimumTurns": minimum, "plannedOrigin": origin,
               "unresolvedMembership": member is None, "planningKey": list(key)}
        previous = planned.get(key)
        if previous is not None:
            for field in ("branches", "cohorts", "roles"):
                row[field] = sorted(set(row[field] + previous[field]))
        planned[key] = row

    for entry in recommended:
        spec = entry["targetSpecification"]
        for ref in spec["instructionalGroupRefs"]:
            group = groups[ref]
            for member in sorted(frozen.get(ref, {})) or [None]:
                for layer in ("knowledge", "learningContent"):
                    for modality in ("audio", "image"):
                        req = _curriculum_media_requirement(group, spec["modalities"]["learningContent"], layer, modality)
                        origin = None
                        if modality == "image" and req == "REQUIRED" and entry["recipe"] in {"K3-30", "T1-38", "T1-40"}:
                            origin = "ai_pre_generated" if entry["recipe"] == "K3-30" else "deterministic_static_png_svg"
                        row_for((layer, ref, member, modality, req), layer, modality, req, entry, spec, ref, member,
                                origin=origin)
    for pool in pools:
        entry, spec = by_pool[pool["pool"]]
        for phase in ("base", "reserve"):
            for n, slot in enumerate(pool[phase + "Slots"]):
                ref, member = slot["focusRef"], slot.get("memberId")
                modes = slot["sourceMode"].split("+")
                for i, modality, requirement in _exercise_media_requirements(modes, spec["modalities"]["exercise"]):
                    origin = (("ai_pre_generated" if entry["recipe"] == "K3-30" else "deterministic_static_png_svg")
                              if modality == "image" and i >= 0 else None)
                    row_for(("exercise", pool["pool"], phase, n, i, modality), "exercise", modality,
                            requirement, entry, spec, ref, member,
                            minimum=spec["audioSpecification"]["minimumTurnsPerAudioSourceBinding"]
                                if modality == "audio" and i >= 0 else 1,
                            origin=origin, role=pool["role"])

    actual, matched = [], {}
    for draft in drafts:
        contract = draft["curriculumContract"]
        binding = contract["binding"]
        spec = by_branch[draft["objective"], draft["recipe"], draft["records"][0]["response"]["interactionKind"]]
        media = contract["mediaReconciliation"]
        for target, result in zip(media["targets"], media["requirements"], strict=True):
            layer, ref, member, modality = (target[k] for k in ("layer", "groupRef", "memberId", "modality"))
            key = ((layer, binding["pool"], binding["phase"], binding["slot"], target["sourceIndex"], modality)
                   if layer == "exercise" else (layer, ref, member, modality, result["requirement"]))
            _require(key in planned, "CURRICULUM_MEDIA_REPORT_TARGET_MISMATCH")
            baseline = planned[key]
            _require(baseline["requirement"] == result["requirement"]
                     and draft["recipe"] + ":" + draft["records"][0]["response"]["interactionKind"] in baseline["branches"],
                     "CURRICULUM_MEDIA_REPORT_REQUIREMENT_MISMATCH")
            row = {**baseline, **result, "memberId": member, "unresolvedMembership": False,
                   "consumer": target["consumer"], "slot": target["slot"],
                   "branches": [draft["recipe"] + ":" + draft["records"][0]["response"]["interactionKind"]],
                   "cohorts": [spec["cohort"]], "roles": [draft["role"]],
                   "evidenceScope": ("TEST_ONLY" if (test_only
                       or contract["evidenceScope"] == "TEST_ONLY"
                       or draft.get("evidenceScope") == "TEST_ONLY"
                       or draft.get("provenance", {}).get("currentAuthoring", {}).get("method") == "test-only")
                       else contract["evidenceScope"])}
            if layer == "learningContent":
                row["instructionDigests"] = sorted(r["sourceDigest"] for r in contract["learningContent"]
                    if (r["groupRef"], r["memberId"]) == (ref, member))
            actual.append(row)
            matched.setdefault(key, []).append(row)

    # Reuse evidence is exact-use-bound and independently authenticated by
    # the existing private admission boundary. No label or hash alone grants
    # rights/quality. TEST_ONLY evidence never receives genuine credit.
    ready_uses = {r["useBindingDigest"]: r for r in actual if r["specificationReadiness"] == "READY"}
    diagnostics, admitted = [], []
    _require(isinstance(asset_admissions, (list, tuple)), "CURRICULUM_MEDIA_ADMISSIONS_INVALID")
    for admission in asset_admissions:
        try:
            row = ready_uses.get(admission["useBindingDigest"])
            _require(row is not None, "CURRICULUM_MEDIA_ASSET_USE_STALE")
            scope = "TEST_ONLY" if test_only or row["evidenceScope"] == "TEST_ONLY" else "GENUINE"
            _require(admission["scope"] == scope, "CURRICULUM_MEDIA_ASSET_SCOPE_MISMATCH")
            _require(admission["compatibilityKey"] == row["compatibilityKey"],
                     "CURRICULUM_MEDIA_ASSET_COMPATIBILITY_MISMATCH")
            _require(admission["status"] == "verified" and _fresh(admission, datetime.now(timezone.utc))
                     and all(admission["checks"].get(k) == "PASS" for k in
                             ("integrity", "dependencyBinding", "actualContent", "rightsClearance", "editorialAuthorization"))
                     and isinstance(admission["assetId"], str) and admission["assetId"]
                     and isinstance(admission["assetDigest"], str) and len(admission["assetDigest"]) == 64
                     and all(c in "0123456789abcdef" for c in admission["assetDigest"]),
                     "CURRICULUM_MEDIA_ASSET_EVIDENCE_UNRESOLVED")
            _require(_trusted(verify_asset_use, admission=deepcopy(admission)),
                     "CURRICULUM_MEDIA_ASSET_ADMISSION_UNVERIFIED")
            admitted.append((row, admission, scope))
        except (KeyError, TypeError, AttributeError):
            diagnostics.append("CURRICULUM_MEDIA_ASSET_ADMISSION_INVALID")
        except ValueError as exc:
            diagnostics.append(str(exc))
    asset_identities = {}
    for row, admission, scope in admitted:
        asset_identities.setdefault(admission["assetId"], set()).add(
            (admission["assetDigest"], row["compatibilityKey"], scope))
    for row, admission, scope in admitted:
        if len(asset_identities[admission["assetId"]]) != 1:
            diagnostics.append("CURRICULUM_MEDIA_ASSET_IDENTITY_CONFLICT")
            continue
        field = "simulatedAssets" if scope == "TEST_ONLY" else "verifiedAssets"
        row[field] = sorted(set(row.get(field, []) + [admission["assetId"]]))

    combined = []
    for key, floor in planned.items():
        observed = matched.get(key, [])
        unobserved_branches = set(floor["branches"]) - {b for r in observed for b in r["branches"]}
        if not observed:
            combined.append(floor)
        elif unobserved_branches:
            # Preserve only the unresolved branch contexts. Different
            # requirement classes already have distinct conditional keys.
            specs = [by_branch[floor["objective"], floor["recipe"], branch.split(":")[-1]]
                     for branch in unobserved_branches]
            combined.append({**floor, "branches": sorted(unobserved_branches),
                             "cohorts": sorted({spec["cohort"] for spec in specs}),
                             "roles": sorted({p["role"] for spec in specs for p in spec["rolePools"]}),
                             "unobservedBranchCompatibility": True})
        combined.extend(observed)
    report = _curriculum_media_summary(combined)
    report["prepared"] = _curriculum_media_summary(actual)
    report["prepared"]["requirements"] = actual
    report["requirements"] = combined
    report["assetAdmissionDiagnostics"] = sorted(set(diagnostics))
    report["countBoundary"] = ("Conditional group/member use floor plus actual selected consumer uses. "
        "Branch/cohort/role attributions and compatible material keys are non-additive. "
        "Missing/blocked inputs retain demand. Exact asset census and final remaining production demand "
        "are unknown; remainingReadySpecificationDemand counts known ready keys with uncovered uses.")
    return report


_REQUIRED_TRANSFER_OBJECTIVES = {
    "B2/N1": "Different readers, purpose or domain",
    "C1/N1": "Expert-to-general-audience meaning variation",
    "C2/K3": "Mixed specialists and non-specialists with audience adjustment",
    "C2/T2": "Different relationships, stakes and cultural context",
}
_VALID_TRANSFER_DIMENSIONS = frozenset({
    "audience", "purpose", "relationship", "stakes", "genre",
    "communicative_demand", "register_audience",
})
_A2F_MINIMUM_FAMILIES = 2


def _validate_transfer_condition(condition):
    _require(
        isinstance(condition, dict)
        and condition.get("superficialTopicSubstitution") is False
        and condition.get("changedDimension") in _VALID_TRANSFER_DIMENSIONS
        and isinstance(condition.get("baselineCondition"), str)
        and bool(condition["baselineCondition"].strip())
        and isinstance(condition.get("changedCondition"), str)
        and bool(condition["changedCondition"].strip())
        and condition["baselineCondition"].strip().casefold()
            != condition["changedCondition"].strip().casefold(),
        "CURRICULUM_TRANSFER_CONDITION_SUPERFICIAL",
    )


def _media_bindings_for_mode(source_mode, slots_count, audio_turns=1):
    modes = source_mode.split("+")
    return {
        "textSourceBindings": slots_count * sum(m in {"text", "structured_text"} for m in modes),
        "audioSourceBindings": slots_count * modes.count("audio"),
        "minimumAudioUtteranceBindings": slots_count * modes.count("audio") * audio_turns,
        "imageSourceBindings": slots_count * modes.count("image"),
    }


def _project_independent_delta(pools, pool_context, delta_fn):
    requests, meta = [], []
    for p in pools:
        if p["role"] != "independent":
            continue
        _, spec = pool_context[p["pool"]]
        extra_b = delta_fn(p, spec)
        _require(type(extra_b) is int and extra_b >= 0, "CURRICULUM_DELTA_INVALID")
        requests.append({"pool": p["pool"], "role": "independent", "opportunities": extra_b,
                         "opportunitiesPerFamily": 1, "eligibleFamilyIds": []})
        meta.append((p, spec))
    allocation = allocate_demand(requests, capacity_groups={})
    add_base = add_res = 0
    new_ind_base = new_ind_res = 0
    media = Counter()
    for (p, spec), row in zip(meta, allocation, strict=True):
        extra_b = row["targetFamilies"]
        nb = p["targetFamilies"] + extra_b
        nr = ceil(nb / .9) - nb
        extra_r = nr - p["reserveFamilies"]
        add_base += extra_b
        add_res += extra_r
        new_ind_base += nb
        new_ind_res += nr
        modes = sorted({s["sourceMode"] for s in p["baseSlots"]})
        _require(len(modes) == 1, "CURRICULUM_SOURCE_MODE_UNRESOLVED")
        turns = (spec.get("audioSpecification") or {}).get("minimumTurnsPerAudioSourceBinding", 1)
        media.update(_media_bindings_for_mode(modes[0], extra_b + extra_r, turns))
    return {
        "additionalBaseFamilies": add_base,
        "additionalReserveFamilies": add_res,
        "additionalFamilySlots": add_base + add_res,
        "reconciledIndependentBaseFamilies": new_ind_base,
        "reconciledIndependentReserveFamilies": new_ind_res,
        "reconciledIndependentFamilySlots": new_ind_base + new_ind_res,
        "additionalMediaSourceBindings": {
            "textSourceBindings": media["textSourceBindings"],
            "audioSourceBindings": media["audioSourceBindings"],
            "minimumAudioUtteranceBindings": media["minimumAudioUtteranceBindings"],
            "imageSourceBindings": media["imageSourceBindings"],
        },
    }


def _is_substantive_rationale(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip().lower() not in {
        "pass", "passed", "ok", "supported", "correct", "yes", "true",
    }


def _foundation_content(draft):
    core, answer_spec, *extras = draft["records"]
    content = {"item": core, "answerSpec": answer_spec}
    if "curriculumContract" in draft:
        content["curriculumContract"] = deepcopy(draft["curriculumContract"])
    shared = [record for record in extras if record.get("kind") == "stimulus"]
    media = [record for record in extras if record.get("kind") in ("audio_source", "image_source")]
    if shared:
        content["sharedSources"] = shared
    if media:
        content["mediaSpecifications"] = media
    shared_index = {(record["id"], record["revision"]): record["content"] for record in shared}
    source_payload = [
        src["content"] if src.get("binding") == "embedded"
        else shared_index[src["ref"]["id"], src["ref"]["revision"]]
        for src in core["sources"]
    ]
    return content, source_payload


def _extract_response_target_key(branch, answer, response_target):
    if (not isinstance(response_target, dict) or not isinstance(answer, dict)
            or answer.get("reviewMode") == "self_review"
            or branch in ("extended_text", "speech_response")
            or answer.get("kind") != branch):
        return None
    kind = response_target.get("kind")
    if branch == "fill_blank":
        blank_id = response_target.get("blankId")
        blanks = answer.get("blanks")
        if kind != "blank" or not isinstance(blank_id, str) or not isinstance(blanks, dict) or blank_id not in blanks:
            return None
        payload = {
            "branch": "fill_blank",
            "blankId": blank_id,
            "blankSpec": blanks[blank_id],
            "mode": answer.get("mode"),
            "normalization": answer.get("normalization"),
            "ambiguity": answer.get("ambiguity"),
        }
        if "acceptedResponseSets" in answer:
            payload["acceptedResponseSets"] = [
                row.get(blank_id) for row in answer["acceptedResponseSets"]
                if isinstance(row, dict) and blank_id in row
            ]
        return payload
    if branch == "short_text":
        if kind != "short_text":
            return None
        if "targetPart" in response_target and (
                not isinstance(response_target["targetPart"], str)
                or not response_target["targetPart"].strip()):
            return None
        payload = {
            "branch": "short_text",
            "acceptedValues": answer.get("acceptedValues"),
            "mode": answer.get("mode"),
            "normalization": answer.get("normalization"),
            "spelling": answer.get("spelling"),
        }
        if "targetPart" in response_target:
            payload["targetPart"] = response_target["targetPart"]
        return payload
    if branch == "choice":
        options = answer.get("options", {})
        if answer.get("mode") == "position_set":
            pos_key = response_target.get("positionKey")
            pos = next((p for p in answer.get("positions", []) if p.get("key") == pos_key), None)
            if kind != "position" or pos is None:
                return None
            return {
                "branch": "choice",
                "mode": "position_set",
                "positionSpec": pos,
                "options": options,
                "correctKeys": sorted(answer.get("correctKeys", [])),
            }
        keys = response_target.get("correctKeys", answer.get("correctKeys", []))
        if (kind != "choice" or not isinstance(keys, list) or not keys
                or not set(keys) <= set(answer.get("correctKeys", []))
                or not set(keys) <= set(options)):
            return None
        return {
            "branch": "choice",
            "mode": answer.get("mode"),
            "correctKeys": sorted(keys),
            "options": options,
        }
    if branch == "matching_ordering":
        rel_mode = answer.get("relationMode")
        if rel_mode == "complete_order":
            seq = answer.get("sequence", [])
            if kind == "sequence_position":
                idx = response_target.get("index")
                if type(idx) is not int or not (0 <= idx < len(seq)):
                    return None
                return {
                    "branch": "matching_ordering",
                    "relationMode": rel_mode,
                    "index": idx,
                    "token": seq[idx],
                    "sequence": seq,
                    "alternativeSequences": answer.get("alternativeSequences", []),
                }
            if kind == "sequence_span":
                start, end = response_target.get("start"), response_target.get("end")
                if type(start) is not int or type(end) is not int or not (0 <= start <= end < len(seq)):
                    return None
                return {
                    "branch": "matching_ordering",
                    "relationMode": rel_mode,
                    "start": start,
                    "end": end,
                    "span": seq[start:end + 1],
                    "sequence": seq,
                    "alternativeSequences": answer.get("alternativeSequences", []),
                }
            return None
        if rel_mode == "pairing":
            relations = answer.get("relations", [])
            r_idx = response_target.get("relationIndex")
            if kind != "relation" or type(r_idx) is not int or not (0 <= r_idx < len(relations)):
                return None
            return {
                "branch": "matching_ordering",
                "relationMode": rel_mode,
                "relationIndex": r_idx,
                "relation": relations[r_idx],
            }
    return None


def component_assessment_claim(snapshot, *, objective, recipe, branch, group_ref, member,
                               membership_digest, elicited_operation, response_target, criterion):
    """Canonical claim digest binding an assessed component to a candidate's response & key."""
    _require(isinstance(snapshot, dict) and isinstance(snapshot.get("draft"), dict),
             "CURRICULUM_COMPONENT_CLAIM_INVALID")
    draft = snapshot["draft"]
    content, source_payload = _foundation_content(draft)
    core = content["item"]
    answer = content["answerSpec"]["answer"]
    _require(draft.get("objective") == objective and draft.get("recipe") == recipe
             and core["response"]["interactionKind"] == branch
             and isinstance(member, dict) and isinstance(member.get("id"), str)
             and isinstance(membership_digest, str) and bool(membership_digest.strip())
             and _is_substantive_rationale(elicited_operation)
             and _is_substantive_rationale(criterion),
             "CURRICULUM_COMPONENT_CLAIM_INVALID")
    key_payload = _extract_response_target_key(branch, answer, response_target)
    _require(key_payload is not None, "CURRICULUM_COMPONENT_TARGET_INVALID")
    payload = {
        "schema": "component_assessment_attribution/v1",
        "candidateId": draft["candidateId"],
        "candidateRevision": draft["revision"],
        "contentHash": _hash(content),
        "snapshotDigest": draft["snapshotDigest"],
        "factoryBindingDigest": _hash(snapshot),
        "sourceContentDigest": _hash(source_payload),
        "family": draft["family"],
        "objective": objective,
        "recipe": recipe,
        "branch": branch,
        "construct": draft["construct"],
        "groupRef": group_ref,
        "memberId": member["id"],
        "memberRevision": member.get("revision", 1),
        "memberRecordDigest": member.get("recordDigest"),
        "membershipDigest": membership_digest,
        "responseConditions": [core["response"]],
        "responseTarget": response_target,
        "answerKeyBinding": key_payload,
        "elicitedOperation": elicited_operation.strip(),
        "criterion": criterion.strip(),
    }
    return {"claim": payload, "claimDigest": _hash(payload)}


def transfer_evidence_claim(baseline_snapshot, changed_snapshot, *, objective, recipe, branch,
                            pool, changed_dimension, baseline_condition, changed_condition,
                            adaptation_summary):
    """Canonical claim digest binding baseline and changed-condition transfer candidates."""
    _require(isinstance(baseline_snapshot, dict) and isinstance(changed_snapshot, dict)
             and isinstance(baseline_snapshot.get("draft"), dict)
             and isinstance(changed_snapshot.get("draft"), dict),
             "CURRICULUM_TRANSFER_CLAIM_INVALID")
    _validate_transfer_condition({
        "changedDimension": changed_dimension,
        "superficialTopicSubstitution": False,
        "baselineCondition": baseline_condition,
        "changedCondition": changed_condition,
    })
    _require(_is_substantive_rationale(adaptation_summary), "CURRICULUM_TRANSFER_CLAIM_INVALID")
    b_draft, c_draft = baseline_snapshot["draft"], changed_snapshot["draft"]
    _require(b_draft["candidateId"] != c_draft["candidateId"]
             and b_draft.get("objective") == objective == c_draft.get("objective")
             and b_draft.get("recipe") == recipe == c_draft.get("recipe")
             and b_draft.get("construct") == c_draft.get("construct"),
             "CURRICULUM_TRANSFER_CLAIM_CONSTRUCT_MISMATCH")
    b_content, b_sources = _foundation_content(b_draft)
    c_content, c_sources = _foundation_content(c_draft)
    b_core, c_core = b_content["item"], c_content["item"]
    _require(b_core["response"]["interactionKind"] == branch == c_core["response"]["interactionKind"],
             "CURRICULUM_TRANSFER_CLAIM_CONSTRUCT_MISMATCH")
    b_fam, c_fam = b_draft["family"], c_draft["family"]
    _require(b_fam.get("stimulusFamily") != c_fam.get("stimulusFamily")
             and b_fam.get("solutionFamily") != c_fam.get("solutionFamily"),
             "CURRICULUM_TRANSFER_EXPOSURE_NOT_INDEPENDENT")
    def _snap_binding(snap, draft, content, sources):
        return {
            "candidateId": draft["candidateId"],
            "candidateRevision": draft["revision"],
            "contentHash": _hash(content),
            "snapshotDigest": draft["snapshotDigest"],
            "factoryBindingDigest": _hash(snap),
            "sourceContentDigest": _hash(sources),
            "family": draft["family"],
            "construct": draft["construct"],
            "response": content["item"]["response"],
            "answerKeyDigest": _hash(content["answerSpec"]["answer"]),
        }
    payload = {
        "schema": "transfer_evidence_claim/v1",
        "objective": objective,
        "recipe": recipe,
        "branch": branch,
        "pool": pool,
        "mc04TransferRequirement": _REQUIRED_TRANSFER_OBJECTIVES.get(objective),
        "changedDimension": changed_dimension,
        "baselineCondition": baseline_condition.strip(),
        "changedCondition": changed_condition.strip(),
        "adaptationSummary": adaptation_summary.strip(),
        "baseline": _snap_binding(baseline_snapshot, b_draft, b_content, b_sources),
        "changed": _snap_binding(changed_snapshot, c_draft, c_content, c_sources),
    }
    return {"claim": payload, "claimDigest": _hash(payload)}


def _verify_component_assessment_evidence(cid, admission, *, objective, recipe, branch, group_ref,
                                          member, membership_digest, semantic_evidence, scope,
                                          verify_semantic_evidence, now):
    from .eligibility import _fresh, _trusted
    if not semantic_evidence:
        return False, None, "CURRICULUM_COMPONENT_EVIDENCE_MISSING"
    matching = [
        ev for ev in semantic_evidence
        if isinstance(ev, dict) and ev.get("kind") == "component_assessment_review/v1"
        and ev.get("candidateId") == cid
        and ev.get("groupRef") == group_ref
        and ev.get("memberId") == member["id"]
    ]
    if not matching:
        return False, None, "CURRICULUM_COMPONENT_EVIDENCE_MISSING"
    snapshot = admission["snapshot"]
    consumer = admission["assessment"]["consumerSnapshot"]
    last_reason = "CURRICULUM_COMPONENT_EVIDENCE_STALE_OR_MISMATCH"
    for ev in matching:
        if (ev.get("revokedAt") or ev.get("disputed")
                or ev.get("status") in ("rejected", "revoked", "disputed", "expired")):
            return False, None, "CURRICULUM_COMPONENT_EVIDENCE_REJECTED_OR_STALE"
        if ev.get("scope") != scope:
            last_reason = "CURRICULUM_SEMANTIC_EVIDENCE_SCOPE_MISMATCH"
            continue
        if (ev.get("status") != "supported" or ev.get("uncertain") is not False
                or ev.get("independence") != "separate_run"
                or not all(isinstance(ev.get(k), str) and bool(ev[k].strip())
                           for k in ("evidenceId", "qaRunId", "reviewerId"))
                or not _fresh(ev, now)
                or not _is_substantive_rationale(ev.get("reasoning"))
                or not _is_substantive_rationale(ev.get("elicitedOperation"))
                or not _is_substantive_rationale(ev.get("criterion"))
                or ev.get("membershipDigest") != membership_digest
                or ev.get("objective") != objective or ev.get("recipe") != recipe
                or ev.get("branch") != branch):
            last_reason = "CURRICULUM_COMPONENT_EVIDENCE_STALE_OR_MISMATCH"
            continue
        try:
            expected = component_assessment_claim(
                snapshot, objective=objective, recipe=recipe, branch=branch,
                group_ref=group_ref, member=member, membership_digest=membership_digest,
                elicited_operation=ev["elicitedOperation"],
                response_target=ev.get("responseTarget"),
                criterion=ev["criterion"],
            )
        except ValueError as exc:
            last_reason = str(exc) if "TARGET" in str(exc) else "CURRICULUM_COMPONENT_EVIDENCE_STALE_OR_MISMATCH"
            continue
        if ev.get("claimDigest") != expected["claimDigest"]:
            last_reason = "CURRICULUM_COMPONENT_EVIDENCE_STALE_OR_MISMATCH"
            continue
        if not _trusted(verify_semantic_evidence, kind="component_assessment",
                        evidence=deepcopy(ev), claim=deepcopy(expected["claim"]),
                        candidate=deepcopy(consumer), scope=scope):
            last_reason = "CURRICULUM_SEMANTIC_EVIDENCE_UNAUTHENTICATED"
            continue
        return True, ev["evidenceId"], None
    return False, None, last_reason


def _verify_transfer_evidence_pairs(pool_name, objective, recipe, branch, condition, *,
                                    eligible_cids, admitted, components_map, semantic_evidence,
                                    scope, verify_semantic_evidence, now):
    from .eligibility import _fresh, _trusted
    if condition is None:
        return [], ["CURRICULUM_TRANSFER_CONDITION_MISSING"]
    if not semantic_evidence:
        return [], ["CURRICULUM_TRANSFER_EVIDENCE_MISSING"]
    norm_base = condition["baselineCondition"].strip().casefold()
    norm_changed = condition["changedCondition"].strip().casefold()
    matching = [
        ev for ev in semantic_evidence
        if isinstance(ev, dict) and ev.get("kind") == "transfer_review/v1"
        and ev.get("pool") == pool_name
        and ev.get("objective") == objective
        and ev.get("recipe") == recipe
        and ev.get("branch") == branch
        and ev.get("changedDimension") == condition["changedDimension"]
        and isinstance(ev.get("baselineCondition"), str)
        and ev["baselineCondition"].strip().casefold() == norm_base
        and isinstance(ev.get("changedCondition"), str)
        and ev["changedCondition"].strip().casefold() == norm_changed
    ]
    if not matching:
        return [], ["CURRICULUM_TRANSFER_EVIDENCE_MISSING"]
    verified_pairs = []
    diags = []
    for ev in matching:
        if (ev.get("revokedAt") or ev.get("disputed")
                or ev.get("status") in ("rejected", "revoked", "disputed", "expired")):
            diags.append("CURRICULUM_TRANSFER_EVIDENCE_REJECTED_OR_STALE")
            continue
        if ev.get("scope") != scope:
            diags.append("CURRICULUM_TRANSFER_EVIDENCE_SCOPE_MISMATCH")
            continue
        if (ev.get("status") != "supported" or ev.get("uncertain") is not False
                or ev.get("independence") != "separate_run"
                or ev.get("genuineAdaptationEstablished") is not True
                or ev.get("superficialTopicSubstitution") is not False
                or not all(isinstance(ev.get(k), str) and bool(ev[k].strip())
                           for k in ("evidenceId", "qaRunId", "reviewerId", "baselineCandidateId", "changedCandidateId"))
                or not _fresh(ev, now)
                or not _is_substantive_rationale(ev.get("reasoning"))
                or not _is_substantive_rationale(ev.get("adaptationSummary"))):
            diags.append("CURRICULUM_TRANSFER_EVIDENCE_STALE_OR_MISMATCH")
            continue
        b_cid, c_cid = ev["baselineCandidateId"], ev["changedCandidateId"]
        if (b_cid not in admitted or c_cid not in admitted
                or b_cid not in eligible_cids or c_cid not in eligible_cids
                or components_map.get(b_cid) == components_map.get(c_cid)):
            diags.append("CURRICULUM_TRANSFER_CAPACITY_NOT_ELIGIBLE")
            continue
        b_adm, _, _, _, _ = admitted[b_cid]
        c_adm, _, _, _, _ = admitted[c_cid]
        try:
            expected = transfer_evidence_claim(
                b_adm["snapshot"], c_adm["snapshot"],
                objective=objective, recipe=recipe, branch=branch, pool=pool_name,
                changed_dimension=condition["changedDimension"],
                baseline_condition=condition["baselineCondition"],
                changed_condition=condition["changedCondition"],
                adaptation_summary=ev["adaptationSummary"],
            )
        except ValueError as exc:
            diags.append(str(exc))
            continue
        if ev.get("claimDigest") != expected["claimDigest"]:
            diags.append("CURRICULUM_TRANSFER_EVIDENCE_STALE_OR_MISMATCH")
            continue
        if not _trusted(verify_semantic_evidence, kind="transfer_evidence",
                        evidence=deepcopy(ev), claim=deepcopy(expected["claim"]),
                        baselineCandidate=deepcopy(b_adm["assessment"]["consumerSnapshot"]),
                        changedCandidate=deepcopy(c_adm["assessment"]["consumerSnapshot"]),
                        scope=scope):
            diags.append("CURRICULUM_SEMANTIC_EVIDENCE_UNAUTHENTICATED")
            continue
        verified_pairs.append((b_cid, c_cid, ev["evidenceId"]))
    return verified_pairs, sorted(set(diags))


def _candidate_binds_component(deps, known, frozen, memberships, spec, group_ref, member_id):
    if group_ref not in frozen or member_id not in frozen[group_ref]:
        return False
    required = [frozen[group_ref][member_id], *memberships[group_ref]["prerequisites"]]
    for support in spec["supportGroupRefs"]:
        if support not in frozen:
            return False
        required.extend(frozen[support].values())
        required.extend(memberships[support]["prerequisites"])
    return all(deps.get(d["id"]) == d and known.get(d["id"], {}).get("role") == "Required"
               for d in required)


def _minimum_packing_cover(deficits, packing_sets):
    """Exact minimum number of packed families needed to cover component deficits."""
    uncovered = {comp: count for comp, count in deficits.items() if count > 0}
    if not uncovered:
        return 0
    raw_sets = [frozenset(s & set(uncovered)) for s in packing_sets if s & set(uncovered)]
    if not raw_sets:
        return sum(uncovered.values())
    # Split uncovered components into connected components over projected packing sets.
    adj = {c: set() for c in uncovered}
    for pset in raw_sets:
        for c in pset:
            adj[c].update(pset)
    total = 0
    seen = set()
    for start in sorted(uncovered):
        if start in seen:
            continue
        group = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            group.add(node)
            stack.extend(adj[node] - seen)
        sub_def = {c: uncovered[c] for c in group}
        sub_sets = [frozenset(s & group) for s in raw_sets if s & group]
        if all(len(s) == 1 for s in sub_sets):
            total += sum(sub_def.values())
            continue
        max_d = max(sub_def.values())
        full = frozenset(group)
        if sub_sets.count(full) >= max_d:
            total += max_d
            continue
        # Each packed option type (distinct component subset) is bounded by max deficit
        # of the components it touches; singletons act as universal fallback options.
        counts_by_set = Counter(sub_sets)
        for c in group:
            counts_by_set.setdefault(frozenset({c}), max_d)
        options = sorted(
            ((pset, min(cnt, max(sub_def[c] for c in pset))) for pset, cnt in counts_by_set.items()),
            key=lambda item: (-len(item[0]), -item[1], sorted(item[0])),
        )
        max_cover = max(len(pset) for pset, _ in options)
        best = [sum(sub_def.values())]

        def _search(rem, idx, used):
            if used >= best[0]:
                return
            total_rem = sum(rem.values())
            if total_rem == 0:
                best[0] = used
                return
            lb = max(max(rem.values()), ceil(total_rem / max_cover))
            if used + lb >= best[0]:
                return
            if idx >= len(options):
                return
            pset, avail = options[idx]
            active = frozenset(c for c in pset if rem[c] > 0)
            if not active:
                _search(rem, idx + 1, used)
                return
            cap = min(avail, max(rem[c] for c in active))
            for take in range(cap, -1, -1):
                if used + take >= best[0]:
                    continue
                nxt = {c: max(0, rem[c] - take) if c in active else rem[c] for c in rem}
                _search(nxt, idx + 1, used + take)

        _search(sub_def, 0, 0)
        total += best[0]
    return total


def _validate_horizon_requests(requests, pools, frozen):
    _require(isinstance(requests, list), "CURRICULUM_HORIZON_INVALID")
    required_keys = {"pool", "groupRef", "memberId", "purpose", "opportunities", "rationale"}
    optional_keys = {"transferCondition", "remediationRef", "reuseExposed", "delayWindowDays"}
    by_pool = {p["pool"]: p for p in pools if p["role"] == "independent"}
    seen, rows = set(), []
    for request in requests:
        _require(isinstance(request, dict)
                 and required_keys <= set(request) <= (required_keys | optional_keys),
                 "CURRICULUM_HORIZON_INVALID")
        pool = by_pool.get(request["pool"])
        group, member, purpose = (request[k] for k in ("groupRef", "memberId", "purpose"))
        count = request["opportunities"]
        _require(pool is not None and purpose in {"reassessment", "transfer", "delayed"}
                 and type(count) is int and count > 0
                 and isinstance(request["rationale"], str) and request["rationale"].strip()
                 and member in frozen.get(group, {}), "CURRICULUM_HORIZON_INVALID")
        if "transferCondition" in request:
            _require(purpose == "transfer", "CURRICULUM_HORIZON_INVALID")
            _validate_transfer_condition(request["transferCondition"])
        if "remediationRef" in request:
            _require(purpose == "reassessment" and isinstance(request["remediationRef"], str)
                     and bool(request["remediationRef"].strip()), "CURRICULUM_HORIZON_INVALID")
        if "reuseExposed" in request:
            _require(purpose == "reassessment", "CURRICULUM_HORIZON_INVALID")
            _require(request["reuseExposed"] is False, "CURRICULUM_REASSESSMENT_EXPOSED_FORBIDDEN")
        if "delayWindowDays" in request:
            _require(purpose == "delayed" and type(request["delayWindowDays"]) is int
                     and request["delayWindowDays"] > 0, "CURRICULUM_HORIZON_INVALID")
        slots = [s for s in pool["baseSlots"] if s["focusRef"] == group
                 and s["memberId"] in (None, member)]
        key = (pool["pool"], group, member, purpose)
        _require(bool(slots) and key not in seen, "CURRICULUM_HORIZON_INVALID")
        seen.add(key)
        modes = sorted({s["sourceMode"] for s in slots})
        _require(len(modes) == 1, "CURRICULUM_HORIZON_SOURCE_UNRESOLVED")
        row = {**request, "member": deepcopy(frozen[group][member]),
               "sourceMode": modes[0], "compatibleStock": "NOT_VERIFIED"}
        if purpose == "transfer":
            proposal_valid = "transferCondition" in request
            row["transferProposalStructurallyValid"] = proposal_valid
            row["transferEvidenceAuthenticated"] = False
            row["simulatedTransferEvidenceAuthenticated"] = False
            row["transferCapacityVerified"] = False
            row["simulatedTransferCapacityVerified"] = False
            row["transferConditionVerified"] = False
            row["genuineTransferConditionVerified"] = False
            row["simulatedTransferConditionVerified"] = False
            row["transferClassification"] = ("UNVERIFIED_TRANSFER_PROPOSAL" if proposal_valid
                                             else "UNSPECIFIED_CONDITION")
            row["verifiedTransferEvidenceIds"] = []
            row["transferDiagnostics"] = ([] if proposal_valid else ["CURRICULUM_TRANSFER_CONDITION_MISSING"])
        elif purpose == "delayed":
            row["exploratoryStudyWindowOnly"] = True
            row["isProductionRequirement"] = False
            row["isRuntimeSchedulingRule"] = False
        rows.append(row)
    return by_pool, rows


def _finalize_horizon_report(rows, additions, by_purpose, by_pool, base_total, *,
                             pool_context=None, a2f_extra_base=None, a2f_extra_reserve=None):
    a2f_extra_base = a2f_extra_base or {}
    a2f_extra_reserve = a2f_extra_reserve or {}
    reserve = 0
    reserve_by_pool = {}
    media = Counter()
    for name, count in additions.items():
        pool = by_pool[name]
        pre_base = pool["targetFamilies"] + a2f_extra_base.get(name, 0)
        pre_reserve = pool["reserveFamilies"] + a2f_extra_reserve.get(name, 0)
        base = pre_base + count
        extra = ceil(base / .9) - base - pre_reserve
        reserve_by_pool[name] = extra
        reserve += extra
        pool_modes = sorted({r["sourceMode"] for r in rows if r["pool"] == name})
        turns = ((pool_context[name][1].get("audioSpecification") or {}).get(
            "minimumTurnsPerAudioSourceBinding", 1)
            if pool_context and name in pool_context else 1)
        for r in rows:
            if r["pool"] == name:
                media.update(_media_bindings_for_mode(r["sourceMode"], r["additionalBaseFamilies"], turns))
        media.update(_media_bindings_for_mode(pool_modes[0], extra, turns))
    additional = sum(additions.values())
    prior_add_base = sum(a2f_extra_base.values())
    prior_add_res = sum(a2f_extra_reserve.values())
    return {"status": "CONDITIONAL_OWNER_HORIZON_NOT_ADOPTED", "requests": rows,
            "additionalBaseFamiliesByPurpose": dict(by_purpose),
            "additionalBaseFamilies": additional,
            "additionalReserveFamilies": reserve,
            "additionalReserveFamiliesByPool": reserve_by_pool,
            "additionalMediaSourceBindings": {
                "textSourceBindings": media["textSourceBindings"],
                "audioSourceBindings": media["audioSourceBindings"],
                "minimumAudioUtteranceBindings": media["minimumAudioUtteranceBindings"],
                "imageSourceBindings": media["imageSourceBindings"],
            },
            "conditionalTotalFamilySlots": base_total + prior_add_base + prior_add_res + additional + reserve,
            "actualRemainingFamilies": None, "scheduledRetrieval": "NOT_INVENTORY_DEMAND",
            "reserveSatisfiesHorizon": False, "exposedFamilySatisfiesHorizon": False,
            "productionAuthorized": False}


def _prepare_attainment_claim(claim, seen_claims, by_pool, pool_context, frozen):
    _require(isinstance(claim, dict), "CURRICULUM_ATTAINMENT_CLAIM_INVALID")
    claim_id = claim.get("claimId")
    pool_name = claim.get("pool")
    objective = claim.get("objective")
    comps = claim.get("components")
    _require(isinstance(claim_id, str) and bool(claim_id.strip()) and claim_id not in seen_claims,
             "CURRICULUM_ATTAINMENT_CLAIM_INVALID")
    seen_claims.add(claim_id)
    pool_obj = by_pool.get(pool_name)
    _require(pool_obj is not None and pool_obj["role"] == "independent",
             "CURRICULUM_ATTAINMENT_POOL_NOT_DETERMINISTIC_INDEPENDENT")
    entry, spec = pool_context[pool_name]
    _require(objective == entry["objective"] and isinstance(comps, list) and bool(comps),
             "CURRICULUM_ATTAINMENT_CLAIM_INVALID")
    seen_comp_ids = set()
    comp_by_id = {}
    for comp in comps:
        _require(isinstance(comp, dict)
                 and isinstance(comp.get("componentId"), str) and bool(comp["componentId"].strip())
                 and comp["componentId"] not in seen_comp_ids
                 and comp.get("groupRef") in spec["primaryGroupRefs"],
                 "CURRICULUM_ATTAINMENT_COMPONENT_INVALID")
        seen_comp_ids.add(comp["componentId"])
        mid = comp.get("memberId")
        if comp["groupRef"] in frozen and mid is not None:
            _require(mid in frozen[comp["groupRef"]], "CURRICULUM_ATTAINMENT_COMPONENT_INVALID")
        comp_by_id[comp["componentId"]] = comp
    membership_resolved = all(
        c["groupRef"] in frozen and c.get("memberId") is not None for c in comps)

    packing = claim.get("packingFamilies")
    if packing is not None:
        _require(isinstance(packing, list) and bool(packing), "CURRICULUM_A2F_PACKING_INSUFFICIENT")
        seen_pack = set()
        comp_pack_counts = Counter()
        for pf in packing:
            _require(isinstance(pf, dict)
                     and isinstance(pf.get("packingId"), str) and bool(pf["packingId"].strip())
                     and pf["packingId"] not in seen_pack
                     and isinstance(pf.get("componentIds"), list) and bool(pf["componentIds"])
                     and set(pf["componentIds"]) <= set(comp_by_id),
                     "CURRICULUM_A2F_PACKING_INSUFFICIENT")
            seen_pack.add(pf["packingId"])
            for cid_ref in set(pf["componentIds"]):
                comp_pack_counts[cid_ref] += 1
        _require(all(comp_pack_counts[cid_ref] >= _A2F_MINIMUM_FAMILIES for cid_ref in comp_by_id),
                 "CURRICULUM_A2F_PACKING_INSUFFICIENT")
        required_claim_families = len(packing)
    else:
        required_claim_families = _A2F_MINIMUM_FAMILIES * len(comps)

    transfer_required = (entry["objective"] in _REQUIRED_TRANSFER_OBJECTIVES
                         or bool(claim.get("transferRequired")))
    transfer_condition = claim.get("transferCondition")
    proposal_valid = None
    if transfer_required or transfer_condition is not None:
        if transfer_condition is not None:
            _validate_transfer_condition(transfer_condition)
            proposal_valid = True
        else:
            proposal_valid = False

    stock_cov = claim.get("stockComponentCoverage", {})
    _require(isinstance(stock_cov, dict), "CURRICULUM_ATTAINMENT_CLAIM_INVALID")
    return {
        "claim": claim, "claim_id": claim_id, "pool_name": pool_name, "pool_obj": pool_obj,
        "objective": objective, "entry": entry, "spec": spec, "comps": comps,
        "comp_by_id": comp_by_id, "membership_resolved": membership_resolved,
        "packing": packing, "required_claim_families": required_claim_families,
        "transfer_required": transfer_required, "transfer_condition": transfer_condition,
        "transfer_proposal_valid": proposal_valid,
        "stock_cov": stock_cov,
    }


def _reconcile_claims_and_horizon(attainment_claims, educational_horizon, expanded_pools,
                                  pool_context, groups, memberships, frozen, base_total,
                                  capacity_index, *, semantic_evidence=(),
                                  verify_semantic_evidence=None):
    """Coherently allocate compatible capacity across claims, A2F deficits, and horizon."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    by_pool = {p["pool"]: p for p in expanded_pools}
    scope = capacity_index["scope"]
    admitted = capacity_index["admitted"]
    components_map = capacity_index["components"]
    exposed_components = capacity_index["exposed_components"]
    all_slots = capacity_index["slots"]
    slots_by_pool = {}
    for idx, slot in enumerate(all_slots):
        slots_by_pool.setdefault(slot["pool"], []).append((idx, slot))

    prepared_claims = []
    if attainment_claims is not None:
        _require(isinstance(attainment_claims, list), "CURRICULUM_ATTAINMENT_CLAIMS_INVALID")
        seen_claims = set()
        for claim in attainment_claims:
            prepared_claims.append(
                _prepare_attainment_claim(claim, seen_claims, by_pool, pool_context, frozen))

    horizon_by_pool = None
    horizon_rows = []
    if educational_horizon is not None:
        horizon_by_pool, horizon_rows = _validate_horizon_requests(
            educational_horizon, expanded_pools, frozen)

    # Determine which base slots are superseded by resolved attainment claims so those
    # slots' base capacity can satisfy A2F claims cleanly without leaking capacity from
    # unrelated non-claim pools/groups.
    covered_base_slot_indices = set()
    claim_base_slot_matches = {i: set() for i in range(len(prepared_claims))}
    for idx, info in enumerate(prepared_claims):
        if not info["membership_resolved"]:
            continue
        for slot_idx, slot in slots_by_pool.get(info["pool_name"], ()):
            if slot["phase"] != "base":
                continue
            if any(slot["groupRef"] == c["groupRef"] and slot["memberId"] in (None, c["memberId"])
                   for c in info["comps"]):
                covered_base_slot_indices.add(slot_idx)
                claim_base_slot_matches[idx].add(slot_idx)

    other_base_consumed = {
        cap for slot_idx, slot in enumerate(all_slots)
        if slot["phase"] == "base" and slot_idx not in covered_base_slot_indices
        for cap in slot["admittedFamilyIds"]
    }
    base_excluded = exposed_components | other_base_consumed

    # Compute verified compatible component coverage per candidate for each resolved claim.
    # Both stockComponentCoverage and ordinary slot-based attribution enforce the same
    # authenticated component-level semantic review boundary.
    claim_cov_by_cid = {}
    claim_comp_ev_ids = {}
    claim_diagnostics = {}
    claim_transfer_verified_pairs = {}
    claim_transfer_diags = {}
    for idx, info in enumerate(prepared_claims):
        if not info["membership_resolved"]:
            claim_cov_by_cid[idx] = {}
            claim_comp_ev_ids[idx] = {}
            claim_diagnostics[idx] = {}
            claim_transfer_verified_pairs[idx] = []
            claim_transfer_diags[idx] = (["CURRICULUM_MEMBERSHIP_UNRESOLVED"]
                                         if info["transfer_required"] else [])
            continue
        pool_name = info["pool_name"]
        comp_by_id = info["comp_by_id"]
        spec = info["spec"]
        entry = info["entry"]
        stock_cov = info["stock_cov"]
        base_slots = [s for _, s in slots_by_pool.get(pool_name, ()) if s["phase"] == "base"]
        all_base_cids = sorted({cid for slot in base_slots for cid in slot["eligibleFamilyIds"]})
        cov_by_cid = {}
        ev_ids_by_cid_comp = {}
        stock_diags = {}
        for cid in all_base_cids:
            if cid not in admitted or components_map[cid] in base_excluded:
                continue
            adm = admitted[cid]
            _, _, core, _, _ = adm
            draft = adm[0]["snapshot"]["draft"]
            known = {b["ref"]["id"]: b for b in core["knowledgeBindings"]}
            deps = {d["id"]: d for d in draft["dependencies"]}
            if cid in stock_cov:
                target_comps = stock_cov[cid]
                if not isinstance(target_comps, list) or not target_comps or not set(target_comps) <= set(comp_by_id):
                    stock_diags[cid] = "CURRICULUM_A2F_STOCK_COMPONENT_MISMATCH"
                    continue
                requested_comps = sorted(set(target_comps))
            else:
                requested_set = set()
                for slot in base_slots:
                    if cid not in slot["eligibleFamilyIds"]:
                        continue
                    for c in info["comps"]:
                        if (slot["groupRef"] == c["groupRef"] and c.get("memberId") is not None
                                and slot["compatibleMemberIds"].get(cid) == c["memberId"]):
                            requested_set.add(c["componentId"])
                requested_comps = sorted(requested_set)
            if not requested_comps:
                continue

            verified_comps = set()
            comp_ev = {}
            cid_diags = []
            for cr in requested_comps:
                g_ref = comp_by_id[cr]["groupRef"]
                m_id = comp_by_id[cr]["memberId"]
                if not _candidate_binds_component(deps, known, frozen, memberships, spec, g_ref, m_id):
                    cid_diags.append(f"{cr}:CURRICULUM_A2F_STOCK_COMPONENT_MISMATCH")
                    continue
                md = _hash({r: memberships[r] for r in (g_ref, *spec["supportGroupRefs"])})
                ok, ev_id, diag = _verify_component_assessment_evidence(
                    cid, adm[0],
                    objective=entry["objective"], recipe=entry["recipe"], branch=entry["branch"],
                    group_ref=g_ref, member=frozen[g_ref][m_id], membership_digest=md,
                    semantic_evidence=semantic_evidence, scope=scope,
                    verify_semantic_evidence=verify_semantic_evidence, now=now,
                )
                if ok:
                    verified_comps.add(cr)
                    comp_ev[cr] = ev_id
                else:
                    cid_diags.append(f"{cr}:{diag}")
            if verified_comps:
                cov_by_cid[cid] = frozenset(verified_comps)
                ev_ids_by_cid_comp[cid] = comp_ev
            if cid_diags:
                stock_diags[cid] = (cid_diags[0] if len(cid_diags) == 1 else cid_diags)
        claim_cov_by_cid[idx] = cov_by_cid
        claim_comp_ev_ids[idx] = ev_ids_by_cid_comp
        claim_diagnostics[idx] = stock_diags

        if info["transfer_required"] or info["transfer_condition"] is not None:
            tr_pairs, tr_diags = _verify_transfer_evidence_pairs(
                pool_name, entry["objective"], entry["recipe"], entry["branch"],
                info["transfer_condition"], eligible_cids=set(cov_by_cid),
                admitted=admitted, components_map=components_map,
                semantic_evidence=semantic_evidence, scope=scope,
                verify_semantic_evidence=verify_semantic_evidence, now=now,
            )
            claim_transfer_verified_pairs[idx] = tr_pairs
            claim_transfer_diags[idx] = tr_diags
        else:
            claim_transfer_verified_pairs[idx] = []
            claim_transfer_diags[idx] = []

    # Pass 1: allocate packed / multi-component A2F slots via REQ-09 allocate_demand
    # without over-booking or double-counting capacity across packed obligations.
    confirmed_pack_requests = []
    pack_slot_meta = {}
    used_pack_caps = set()
    pack_comp_counts = {idx: Counter() for idx in range(len(prepared_claims))}

    packed_pass_requests = []
    packed_pass_meta = {}
    for idx, info in enumerate(prepared_claims):
        if not info["membership_resolved"] or info["packing"] is None:
            continue
        cov_by_cid = claim_cov_by_cid[idx]
        for p_idx, pf in enumerate(info["packing"]):
            req_set = frozenset(pf["componentIds"])
            elig = sorted(cid for cid, cov in cov_by_cid.items() if req_set <= cov)
            slot_name = f"pack:{idx}:{p_idx}"
            packed_pass_requests.append({
                "pool": slot_name, "role": "independent", "priority": 0,
                "opportunities": 1, "opportunitiesPerFamily": 1, "eligibleFamilyIds": elig,
            })
            packed_pass_meta[slot_name] = (idx, req_set, elig)

    if packed_pass_requests:
        p1_alloc = allocate_demand(packed_pass_requests, capacity_groups=components_map)
        for req_item, res in zip(packed_pass_requests, p1_alloc, strict=True):
            if not res["reusedFamilyIds"]:
                continue
            slot_name = req_item["pool"]
            idx, req_set, elig = packed_pass_meta[slot_name]
            cap = res["reusedFamilyIds"][0]
            used_pack_caps.add(cap)
            cov_by_cid = claim_cov_by_cid[idx]
            chosen_cid = min(
                (cid for cid in elig if components_map[cid] == cap),
                key=lambda cid: (-len(cov_by_cid[cid]), cid),
            )
            for c_ref in cov_by_cid[chosen_cid]:
                pack_comp_counts[idx][c_ref] += 1
            confirmed_pack_requests.append({
                "pool": slot_name, "role": "independent", "priority": 0,
                "opportunities": 1, "opportunitiesPerFamily": 1, "eligibleFamilyIds": elig,
            })
            pack_slot_meta[slot_name] = (idx, elig)

    # For unpacked claims (packing is None) that have multi-component compatible stock,
    # greedily admit needed multi-component candidates up to component deficits via REQ-09.
    for idx, info in enumerate(prepared_claims):
        if not info["membership_resolved"] or info["packing"] is not None:
            continue
        cov_by_cid = claim_cov_by_cid[idx]
        multi_cids = sorted(
            (cid for cid, cov in cov_by_cid.items() if len(cov) >= 2),
            key=lambda cid: (-len(cov_by_cid[cid]), cid),
        )
        m_idx = 0
        for cid in multi_cids:
            cap = components_map[cid]
            if cap in used_pack_caps:
                continue
            cov = cov_by_cid[cid]
            needed = [c_ref for c_ref in cov if pack_comp_counts[idx][c_ref] < _A2F_MINIMUM_FAMILIES]
            if len(needed) < 2:
                continue
            elig = sorted(c for c, cc in cov_by_cid.items()
                          if frozenset(needed) <= cc and components_map[c] not in used_pack_caps)
            slot_name = f"multi:{idx}:{m_idx}"
            m_idx += 1
            used_pack_caps.add(cap)
            for c_ref in cov:
                pack_comp_counts[idx][c_ref] += 1
            confirmed_pack_requests.append({
                "pool": slot_name, "role": "independent", "priority": 0,
                "opportunities": 1, "opportunitiesPerFamily": 1, "eligibleFamilyIds": elig,
            })
            pack_slot_meta[slot_name] = (idx, elig)

    # Unified Pass 2 + Pass 3 allocation across packed slots (priority=0),
    # remaining per-component A2F deficits (priority=1), and horizon requests (priority=2).
    unified_requests = list(confirmed_pack_requests)
    comp_slot_meta = {}
    for idx, info in enumerate(prepared_claims):
        if not info["membership_resolved"]:
            continue
        cov_by_cid = claim_cov_by_cid[idx]
        for comp in info["comps"]:
            c_ref = comp["componentId"]
            deficit = max(0, _A2F_MINIMUM_FAMILIES - pack_comp_counts[idx][c_ref])
            if deficit <= 0:
                continue
            elig = sorted(cid for cid, cov in cov_by_cid.items() if c_ref in cov)
            slot_name = f"comp:{idx}:{c_ref}"
            unified_requests.append({
                "pool": slot_name, "role": "independent", "priority": 1,
                "opportunities": deficit, "opportunitiesPerFamily": 1, "eligibleFamilyIds": elig,
            })
            comp_slot_meta[slot_name] = (idx, c_ref, elig)

    horizon_elig = []
    horizon_slot_meta = {}
    horizon_tr_pairs = {}
    horizon_tr_diags = {}
    for h_idx, row in enumerate(horizon_rows):
        pool_name = row["pool"]
        h_entry, h_spec = pool_context[pool_name]
        is_transfer = row["purpose"] == "transfer"
        # A transfer baseline may already supply base/A2F capacity, but both
        # sides must independently bind the exact requested frozen component.
        # Only the changed side can supply additional, unconsumed capacity.
        compatible_cids = set()
        for _, slot in slots_by_pool.get(pool_name, ()):
            if slot["phase"] == "base" and slot["groupRef"] == row["groupRef"]:
                for cid in slot["eligibleFamilyIds"]:
                    if (slot["compatibleMemberIds"].get(cid) == row["memberId"]
                            and cid in admitted
                            and components_map[cid] not in (exposed_components if is_transfer else base_excluded)):
                        compatible_cids.add(cid)
        g_ref = row["groupRef"]
        m_id = row["memberId"]
        md = _hash({r: memberships[r] for r in (g_ref, *h_spec["supportGroupRefs"])})
        component_verified = set()
        for cid in sorted(compatible_cids):
            adm = admitted[cid]
            ok, _, _ = _verify_component_assessment_evidence(
                cid, adm[0],
                objective=h_entry["objective"], recipe=h_entry["recipe"], branch=h_entry["branch"],
                group_ref=g_ref, member=frozen[g_ref][m_id], membership_digest=md,
                semantic_evidence=semantic_evidence, scope=scope,
                verify_semantic_evidence=verify_semantic_evidence, now=now,
            )
            if ok:
                component_verified.add(cid)
        fresh_verified = {cid for cid in component_verified if components_map[cid] not in base_excluded}
        if is_transfer:
            tr_pairs, tr_diags = _verify_transfer_evidence_pairs(
                pool_name, h_entry["objective"], h_entry["recipe"], h_entry["branch"],
                row.get("transferCondition"),
                eligible_cids=component_verified,
                admitted=admitted, components_map=components_map,
                semantic_evidence=semantic_evidence, scope=scope,
                verify_semantic_evidence=verify_semantic_evidence, now=now,
            )
            horizon_tr_pairs[h_idx] = tr_pairs
            horizon_tr_diags[h_idx] = tr_diags
            fresh_verified.intersection_update(c_cid for _, c_cid, _ in tr_pairs)
        elig = sorted(fresh_verified)
        horizon_elig.append(elig)
        slot_name = f"horizon:{h_idx}"
        unified_requests.append({
            "pool": slot_name, "role": "independent", "priority": 2,
            "opportunities": row["opportunities"], "opportunitiesPerFamily": 1, "eligibleFamilyIds": elig,
        })
        horizon_slot_meta[slot_name] = h_idx

    unified_alloc = (allocate_demand(unified_requests, capacity_groups=components_map)
                     if unified_requests else [])

    claim_comp_exposure = {idx: {cr: set() for cr in info["comp_by_id"]} for idx, info in enumerate(prepared_claims)}
    claim_comp_candidates = {idx: {cr: set() for cr in info["comp_by_id"]} for idx, info in enumerate(prepared_claims)}
    claim_allocated_caps = {idx: set() for idx in range(len(prepared_claims))}
    claim_allocated_cids = {idx: set() for idx in range(len(prepared_claims))}
    claims_consumed_caps = set()
    horizon_alloc_res = {}

    for req_item, res in zip(unified_requests, unified_alloc, strict=True):
        slot_name = req_item["pool"]
        reused = res["reusedFamilyIds"]
        if slot_name.startswith(("pack:", "multi:")):
            idx, elig = pack_slot_meta[slot_name]
            cov_by_cid = claim_cov_by_cid[idx]
            for cap in reused:
                claims_consumed_caps.add(cap)
                claim_allocated_caps[idx].add(cap)
                chosen_cid = min(
                    (cid for cid in elig if components_map[cid] == cap),
                    key=lambda cid: (-len(cov_by_cid[cid]), cid),
                )
                claim_allocated_cids[idx].add(chosen_cid)
                for c_ref in cov_by_cid[chosen_cid]:
                    claim_comp_exposure[idx][c_ref].add(cap)
                    claim_comp_candidates[idx][c_ref].add(chosen_cid)
        elif slot_name.startswith("comp:"):
            idx, c_ref, elig = comp_slot_meta[slot_name]
            tr_cids = {cid for pair in claim_transfer_verified_pairs[idx] for cid in pair[:2]}
            for cap in reused:
                claims_consumed_caps.add(cap)
                claim_allocated_caps[idx].add(cap)
                chosen_cid = min(
                    (cid for cid in elig if components_map[cid] == cap),
                    key=lambda cid: (0 if cid in tr_cids else 1, cid),
                )
                claim_allocated_cids[idx].add(chosen_cid)
                claim_comp_exposure[idx][c_ref].add(cap)
                claim_comp_candidates[idx][c_ref].add(chosen_cid)
        elif slot_name.startswith("horizon:"):
            h_idx = horizon_slot_meta[slot_name]
            horizon_alloc_res[h_idx] = res

    # Build final attainment claim reports and track reconciled pool-level A2F expansions.
    claims_reports = []
    pool_claim_slots = {}
    pool_claim_req_sum = Counter()
    for idx, info in enumerate(prepared_claims):
        comp_exposure = claim_comp_exposure[idx]
        comp_candidates = claim_comp_candidates[idx]
        membership_resolved = info["membership_resolved"]
        pool_obj = info["pool_obj"]
        pool_name = info["pool_name"]
        required_claim_families = info["required_claim_families"]
        comp_results = []
        ev_by_cid = claim_comp_ev_ids[idx]
        for c in info["comps"]:
            cid_ref = c["componentId"]
            distinct = len(comp_exposure[cid_ref])
            cands = sorted(comp_candidates[cid_ref])
            comp_results.append({
                "componentId": cid_ref,
                "groupRef": c["groupRef"],
                "memberId": c.get("memberId"),
                "membershipResolved": c["groupRef"] in frozen and c.get("memberId") is not None,
                "requiredMinimumFamilies": _A2F_MINIMUM_FAMILIES,
                "distinctIndependentFamilies": distinct,
                "missingIndependentFamilies": max(0, _A2F_MINIMUM_FAMILIES - distinct) if membership_resolved else None,
                "a2fComponentMet": membership_resolved and distinct >= _A2F_MINIMUM_FAMILIES,
                "admittedCandidateIds": cands,
                "distinctCapacityComponentIds": sorted(comp_exposure[cid_ref]),
                "verifiedEvidenceIds": sorted({ev_by_cid[cid][cid_ref] for cid in cands
                                               if cid in ev_by_cid and cid_ref in ev_by_cid[cid]}),
            })

        allocated_cids = claim_allocated_cids[idx]
        tr_pairs = claim_transfer_verified_pairs[idx]
        matched_tr_pairs = [
            (b_cid, c_cid, ev_id) for b_cid, c_cid, ev_id in tr_pairs
            if b_cid in allocated_cids and c_cid in allocated_cids
            and components_map[b_cid] != components_map[c_cid]
        ]
        tr_ev_auth = bool(tr_pairs)
        tr_cap_ver = bool(matched_tr_pairs)
        tr_diags = list(claim_transfer_diags[idx])
        if tr_pairs and not tr_cap_ver and "CURRICULUM_TRANSFER_CAPACITY_NOT_ALLOCATED" not in tr_diags:
            tr_diags.append("CURRICULUM_TRANSFER_CAPACITY_NOT_ALLOCATED")
        tr_verified_ids = sorted({ev_id for _, _, ev_id in matched_tr_pairs})
        a2f_met = (membership_resolved and all(r["a2fComponentMet"] for r in comp_results)
                   and (not info["transfer_required"] or tr_cap_ver))
        if membership_resolved:
            existing_claim_slots = sum(
                1 for s in pool_obj["baseSlots"]
                if any(s["focusRef"] == c["groupRef"] and s["memberId"] in (None, c["memberId"])
                       for c in info["comps"]))
            other_slots = max(0, pool_obj["targetFamilies"] - existing_claim_slots)
            reconciled_base = max(pool_obj["targetFamilies"], other_slots + required_claim_families)
            additional_base = reconciled_base - pool_obj["targetFamilies"]
            reconciled_total = ceil(reconciled_base / .9)
            additional_reserve = (reconciled_total - reconciled_base) - pool_obj["reserveFamilies"]
            pool_modes = sorted({s["sourceMode"] for s in pool_obj["baseSlots"]})
            _require(len(pool_modes) == 1, "CURRICULUM_SOURCE_MODE_UNRESOLVED")
            turns = (info["spec"].get("audioSpecification") or {}).get("minimumTurnsPerAudioSourceBinding", 1)
            add_media = _media_bindings_for_mode(pool_modes[0], additional_base + additional_reserve, turns)
            deficits = {r["componentId"]: r["missingIndependentFamilies"] for r in comp_results}
            if all(d == 0 for d in deficits.values()):
                shortage = 0
            elif info["packing"] is not None:
                shortage = _minimum_packing_cover(
                    deficits, [frozenset(pf["componentIds"]) for pf in info["packing"]])
            else:
                shortage = sum(deficits.values())
            alloc_caps = sorted(claim_allocated_caps[idx])
            alloc_res = {
                "pool": pool_name,
                "targetFamilies": required_claim_families,
                "reusedFamilyIds": alloc_caps,
                "effectiveCoveredFamilies": max(0, required_claim_families - shortage),
                "missingFamilies": shortage,
            }
            pool_claim_slots.setdefault(pool_name, set()).update(claim_base_slot_matches[idx])
            pool_claim_req_sum[pool_name] += required_claim_families
        else:
            reconciled_base = additional_base = additional_reserve = reconciled_total = None
            alloc_res = None
            add_media = None
            shortage = None

        claims_reports.append({
            "claimId": info["claim_id"],
            "pool": pool_name,
            "objective": info["objective"],
            "recipe": info["entry"]["recipe"],
            "branch": info["entry"]["branch"],
            "membershipResolved": membership_resolved,
            "packingApplied": info["packing"] is not None,
            "requiredClaimFamilies": required_claim_families if membership_resolved else None,
            "exactFinalRequiredFamilies": reconciled_base,
            "exactFinalAdditionalFamilies": additional_base,
            "exactFinalAdditionalReserveFamilies": additional_reserve,
            "exactFinalTotalPoolSlots": reconciled_total,
            "additionalMediaSourceBindings": add_media,
            "poolAllocation": alloc_res,
            "components": comp_results,
            "transferRequired": info["transfer_required"],
            "transferProposalStructurallyValid": info["transfer_proposal_valid"],
            "transferEvidenceAuthenticated": tr_ev_auth if scope == "GENUINE" else False,
            "simulatedTransferEvidenceAuthenticated": tr_ev_auth if scope == "TEST_ONLY" else False,
            "transferCapacityVerified": tr_cap_ver if scope == "GENUINE" else False,
            "simulatedTransferCapacityVerified": tr_cap_ver if scope == "TEST_ONLY" else False,
            "transferConditionVerified": tr_cap_ver if scope == "GENUINE" else False,
            "genuineTransferConditionVerified": tr_cap_ver if scope == "GENUINE" else False,
            "simulatedTransferConditionVerified": tr_cap_ver if scope == "TEST_ONLY" else False,
            "verifiedTransferEvidenceIds": tr_verified_ids,
            "transferDiagnostics": sorted(set(tr_diags)),
            "stockDiagnostics": claim_diagnostics[idx],
            "inventoryScope": scope,
            "a2fMinimumSatisfied": a2f_met if scope == "GENUINE" else False,
            "genuineA2FMinimumSatisfied": a2f_met if scope == "GENUINE" else False,
            "simulatedA2FMinimumSatisfied": a2f_met if scope == "TEST_ONLY" else False,
            "genuineRemainingShortage": ((shortage if scope == "GENUINE" else required_claim_families)
                                         if membership_resolved else None),
            "simulatedRemainingShortage": (shortage if (membership_resolved and scope == "TEST_ONLY") else None),
            "a2fIsNecessaryMinimumNotAutomaticSufficiency": True,
            "attainmentActivated": False,
            "sufficiencyEstablished": False,
            "productionAuthorized": False,
            "publicationEligible": False,
        })

    a2f_extra_base = {}
    a2f_extra_reserve = {}
    for pool_name, matched_slots in pool_claim_slots.items():
        pool_obj = by_pool[pool_name]
        other_slots = max(0, pool_obj["targetFamilies"] - len(matched_slots))
        rec_base = max(pool_obj["targetFamilies"], other_slots + pool_claim_req_sum[pool_name])
        a2f_extra_base[pool_name] = rec_base - pool_obj["targetFamilies"]
        a2f_extra_reserve[pool_name] = (ceil(rec_base / .9) - rec_base) - pool_obj["reserveFamilies"]

    horizon_report = None
    if educational_horizon is not None:
        additions = Counter()
        by_purpose = Counter()
        for h_idx, row in enumerate(horizon_rows):
            res = horizon_alloc_res[h_idx]
            row["additionalBaseFamilies"] = res["targetFamilies"]
            additions[row["pool"]] += res["targetFamilies"]
            by_purpose[row["purpose"]] += res["targetFamilies"]
            fresh_opts = {components_map[cid] for cid in horizon_elig[h_idx]
                          if components_map[cid] not in claims_consumed_caps}
            reused = list(res["reusedFamilyIds"])
            reused_set = set(reused)
            allocated_cids_h = {
                cid for cid in horizon_elig[h_idx]
                if components_map[cid] in reused_set and components_map[cid] not in claims_consumed_caps
            }
            if row["purpose"] == "transfer":
                tr_pairs_h = horizon_tr_pairs.get(h_idx, [])
                matched_h = [
                    (b_cid, c_cid, ev_id) for b_cid, c_cid, ev_id in tr_pairs_h
                    if c_cid in allocated_cids_h and b_cid in admitted
                    and components_map[b_cid] != components_map[c_cid]
                ]
                tr_ev_h = bool(tr_pairs_h)
                tr_cap_h = bool(matched_h)
                diags_h = list(horizon_tr_diags.get(h_idx, []))
                if tr_pairs_h and not tr_cap_h and "CURRICULUM_TRANSFER_CAPACITY_NOT_ALLOCATED" not in diags_h:
                    diags_h.append("CURRICULUM_TRANSFER_CAPACITY_NOT_ALLOCATED")
                row["transferEvidenceAuthenticated"] = tr_ev_h if scope == "GENUINE" else False
                row["simulatedTransferEvidenceAuthenticated"] = tr_ev_h if scope == "TEST_ONLY" else False
                row["transferCapacityVerified"] = tr_cap_h if scope == "GENUINE" else False
                row["simulatedTransferCapacityVerified"] = tr_cap_h if scope == "TEST_ONLY" else False
                row["transferConditionVerified"] = tr_cap_h if scope == "GENUINE" else False
                row["genuineTransferConditionVerified"] = tr_cap_h if scope == "GENUINE" else False
                row["simulatedTransferConditionVerified"] = tr_cap_h if scope == "TEST_ONLY" else False
                row["verifiedTransferEvidenceIds"] = sorted({ev_id for _, _, ev_id in matched_h})
                row["transferDiagnostics"] = sorted(set(diags_h))
                row["transferClassification"] = (
                    "VERIFIED_CHANGED_COMMUNICATIVE_CONDITION" if tr_cap_h else
                    "UNVERIFIED_TRANSFER_PROPOSAL" if row["transferProposalStructurallyValid"] else
                    "UNSPECIFIED_CONDITION"
                )
            row["freshCompatibleCapacity"] = len(fresh_opts)
            row["admittedFreshReuse"] = len(reused)
            row["admittedFreshFamilyIds"] = reused
            row["genuineAdmittedFreshReuse"] = len(reused) if scope == "GENUINE" else 0
            row["simulatedAdmittedFreshReuse"] = len(reused) if scope == "TEST_ONLY" else 0
            row["missingFreshFamilies"] = (res["missingFamilies"] if scope == "GENUINE"
                                           else res["targetFamilies"])
            row["simulatedMissingFreshFamilies"] = (res["missingFamilies"] if scope == "TEST_ONLY"
                                                    else res["targetFamilies"])
        horizon_report = _finalize_horizon_report(
            horizon_rows, additions, by_purpose, horizon_by_pool, base_total,
            pool_context=pool_context, a2f_extra_base=a2f_extra_base, a2f_extra_reserve=a2f_extra_reserve)

    return claims_reports, horizon_report


def _educational_horizon(requests, pools, frozen, base_total, *,
                         pool_context=None, capacity_index=None):
    """Conditional fresh-evidence demand; never credit unverified stock or schedule SRS."""
    by_pool, rows = _validate_horizon_requests(requests, pools, frozen)
    additions = Counter()
    by_purpose = Counter()
    alloc_requests = []
    for n, row in enumerate(rows):
        eligible = []
        if capacity_index is not None:
            components = capacity_index["components"]
            excluded = capacity_index["exposed_components"] | capacity_index["base_consumed_components"]
            fresh = []
            for slot in capacity_index["slots"]:
                if (slot["pool"] == row["pool"] and slot["phase"] == "base"
                        and slot["groupRef"] == row["groupRef"]):
                    for cid in slot["eligibleFamilyIds"]:
                        if (slot["compatibleMemberIds"].get(cid) in (None, row["memberId"])
                                and components[cid] not in excluded):
                            fresh.append(cid)
            eligible = sorted(set(fresh))
        alloc_requests.append({
            "pool": str(n), "role": "independent", "opportunities": row["opportunities"],
            "opportunitiesPerFamily": 1, "eligibleFamilyIds": eligible,
        })
    allocation = allocate_demand(alloc_requests, capacity_groups=(
        capacity_index["components"] if capacity_index is not None else {}))
    for req_item, row, result in zip(alloc_requests, rows, allocation, strict=True):
        row["additionalBaseFamilies"] = result["targetFamilies"]
        additions[row["pool"]] += result["targetFamilies"]
        by_purpose[row["purpose"]] += result["targetFamilies"]
        if capacity_index is not None:
            components = capacity_index["components"]
            fresh_opts = {components[cid] for cid in req_item["eligibleFamilyIds"]}
            reused = list(result["reusedFamilyIds"])
            scope = capacity_index["scope"]
            row["freshCompatibleCapacity"] = len(fresh_opts)
            row["admittedFreshReuse"] = len(reused)
            row["admittedFreshFamilyIds"] = reused
            row["genuineAdmittedFreshReuse"] = len(reused) if scope == "GENUINE" else 0
            row["simulatedAdmittedFreshReuse"] = len(reused) if scope == "TEST_ONLY" else 0
            row["missingFreshFamilies"] = (result["missingFamilies"] if scope == "GENUINE"
                                           else result["targetFamilies"])
            row["simulatedMissingFreshFamilies"] = (result["missingFamilies"] if scope == "TEST_ONLY"
                                                    else result["targetFamilies"])
    return _finalize_horizon_report(rows, additions, by_purpose, by_pool, base_total, pool_context=pool_context)


def _reconcile_attainment_claims(attainment_claims, expanded_pools, pool_context, groups,
                                 memberships, frozen, capacity_index):
    claims_report, _ = _reconcile_claims_and_horizon(
        attainment_claims, None, expanded_pools, pool_context, groups,
        memberships, frozen, 0, capacity_index)
    return claims_report


def _reconcile_policy_demand(targets, branches, groups, floor_pools, floor_quantities,
                             expanded, pool_context, capacity_report,
                             attainment_claims_report, horizon_report, unresolved_groups):
    recommended = [b for b in branches if b["targetSpecification"]["recommended"]]
    by_obj = {}
    for b in recommended:
        obj = b["objective"]
        spec = b["targetSpecification"]
        entry = by_obj.setdefault(obj, {
            "competency": obj.split("/", 1)[1].rstrip("ab"),
            "cell": obj.rstrip("ab"),
            "closedRecommendedBranches": 0,
            "openRecommendedBranches": 0,
            "independentPools": [],
            "selfReviewPools": [],
            "transferPolicy": ("REQUIRED" if obj in _REQUIRED_TRANSFER_OBJECTIVES
                               else "SEPARATELY_REPORTED"),
            "delayedRetentionPolicy": "SEPARATELY_REPORTED",
        })
        if spec["mode"] == "closed":
            entry["closedRecommendedBranches"] += 1
            entry["independentPools"].extend(
                p["pool"] for p in spec["rolePools"] if p["role"] == "independent")
        elif spec["mode"] == "self_review":
            entry["openRecommendedBranches"] += 1
            entry["selfReviewPools"].extend(
                p["pool"] for p in spec["rolePools"] if p["role"] == "self_review")
    closed_only = sum(1 for v in by_obj.values() if v["closedRecommendedBranches"] and not v["openRecommendedBranches"])
    mixed = sum(1 for v in by_obj.values() if v["closedRecommendedBranches"] and v["openRecommendedBranches"])
    open_only = sum(1 for v in by_obj.values() if not v["closedRecommendedBranches"] and v["openRecommendedBranches"])

    floor_context = {p["pool"]: (b, b["targetSpecification"]) for b in recommended
                     for p in b["targetSpecification"]["rolePools"]}
    unpacked_req_dist = _project_independent_delta(
        floor_pools, floor_context,
        lambda p, spec: len(spec["requiredIndependentDistinctionRefs"]))
    unpacked_all_uses = _project_independent_delta(
        floor_pools, floor_context,
        lambda p, spec: len(p["baseSlots"]))
    reassess_expanded = (
        _project_independent_delta(
            expanded, pool_context,
            lambda p, spec: sum(1 for s in p["baseSlots"]
                                if s["focusRef"] not in spec["representativeIndependentGroupRefs"]
                                or s["memberId"] is None))
        if expanded is not None else None
    )

    transfer_details = {}
    for obj in sorted(_REQUIRED_TRANSFER_OBJECTIVES):
        info = by_obj.get(obj, {"independentPools": [], "selfReviewPools": []})
        transfer_details[obj] = {
            "requirement": _REQUIRED_TRANSFER_OBJECTIVES[obj],
            "closedIndependentPools": sorted(info["independentPools"]),
            "openSelfReviewPools": sorted(info["selfReviewPools"]),
            "openResponseEvaluatorStatus": ("ASSESSMENT_NOT_VERIFIED" if info["selfReviewPools"]
                                            else "NOT_APPLICABLE"),
            "deterministicPoolFabricated": False,
        }
    sep_transfer = sorted(obj for obj in by_obj if obj not in _REQUIRED_TRANSFER_OBJECTIVES)

    return {
        "status": ("OWNER_ADOPTED_PLANNING_CONTRACT" if targets.adopted_product_revision
                   else "HISTORICAL_R02_SCENARIO"),
        "historicalR02GroupFloor": {
            "all": dict(floor_quantities["all"]),
            "byRole": dict(floor_quantities["byRole"]),
            "independentPools": sum(1 for p in floor_pools if p["role"] == "independent"),
            "selfReviewPools": sum(1 for p in floor_pools if p["role"] == "self_review"),
            "practicePools": sum(1 for p in floor_pools if p["role"] == "practice"),
            "requiredIndependentDistinctionRefs": sum(
                len(b["targetSpecification"]["requiredIndependentDistinctionRefs"])
                for b in recommended if b["targetSpecification"]["mode"] == "closed"),
            "representativeIndependentGroupRefs": sum(
                len(b["targetSpecification"]["representativeIndependentGroupRefs"])
                for b in recommended if b["targetSpecification"]["mode"] == "closed"),
        },
        "coverageDistinctions": [
            "knowledge_coverage",
            "representative_independent_observations",
            "complete_bounded_objective_attainment",
            "full_competency_or_cefr_recognition",
        ],
        "objectiveCoverageSummary": {
            "totalObjectives": len(by_obj),
            "totalCells": len({v["cell"] for v in by_obj.values()}),
            "closedOnlyCount": closed_only,
            "mixedCount": mixed,
            "openOnlyCount": open_only,
            "byObjective": {k: by_obj[k] for k in sorted(by_obj)},
        },
        "mc02DeterministicAttainment": {
            "policy": "MC-02_A2F",
            "minimumIndependentFamiliesPerRequiredComponent": _A2F_MINIMUM_FAMILIES,
            "naiveDoublingOfGroupFloorProhibited": True,
            "knowledgeGroupIsAssessedComponent": False,
            "multiComponentPackingPermitted": True,
            "a2fIsNecessaryMinimumNotAutomaticSufficiency": True,
            "attainmentActivated": False,
            "sufficiencyEstablished": False,
            "unpackedUpperBoundAtGroupFloor": {
                "perRequiredDistinctionOnly": unpacked_req_dist,
                "perAllIndependentGroupUses": unpacked_all_uses,
            },
            "exactFinalA2FQuantity": None,
            "claims": attainment_claims_report,
        },
        "mc04TransferAndRetention": {
            "requiredTransferObjectives": sorted(_REQUIRED_TRANSFER_OBJECTIVES),
            "requiredTransferDetails": transfer_details,
            "separatelyReportedTransferObjectives": sep_transfer,
            "separatelyReportedTransferObjectiveCount": len(sep_transfer),
            "delayedRetentionPolicy": "SEPARATELY_REPORTED_ALL_57",
            "delayedRetentionObjectiveCount": len(by_obj),
            "exploratoryRetentionWindowDays": [7, 14],
            "exploratoryWindowIsProductionRequirement": False,
            "exploratoryWindowIsRuntimeSchedulingRule": False,
            "superficialTopicSubstitutionAccepted": False,
        },
        "reassessmentSensitivity": {
            "status": "REPRODUCIBLE_SENSITIVITY_SCENARIO_NOT_MANDATORY_QUOTA",
            "adoptedAsUniversalMandatoryQuota": False,
            "reserveCountsAsReassessment": False,
            "exposedRetryCountsAsReassessment": False,
            "openSelfReviewExcluded": True,
            "excludedSelfReviewPoolCount": sum(1 for p in floor_pools if p["role"] == "self_review"),
            "groupFloorPerRequiredDistinction": unpacked_req_dist,
            "groupFloorPerAllIndependentGroupUses": unpacked_all_uses,
            "membershipExpandedPerRequiredComponent": reassess_expanded,
            "explicitHorizonProvided": horizon_report is not None,
        },
        "sr0102ScheduledRetrieval": {
            "scheduler": "FSRS_V6_DEFAULT_WEIGHTS",
            "admissibleUnitScope": "N1-01:short_text:full_recall",
            "defaultReviewBatch": 20,
            "reviewBatchRange": [5, 50],
            "desiredRetention": 0.90,
            "initialNewUnitsPerDayAllowance": 5,
            "learningStepsMinutes": [1, 10],
            "relearningStepMinutes": 10,
            "maxIntervalDays": 36500,
            "intervalFuzzDuringValidation": False,
            "multipliesUniqueInventoryDemand": False,
            "additionalInventoryFamiliesFromSrs": 0,
            "separateFromIndependentAssessmentDemand": True,
        },
        "demandAndStockSummary": {
            "actualEligibleStock": None,
            "genuineAdmittedReuse": (capacity_report["all"]["admittedReuse"]
                                     if capacity_report and capacity_report["scope"] == "GENUINE" else 0),
            "remainingProductionShortage": None,
            "unresolvedMembershipGroupCount": len(unresolved_groups),
            "exactFinalProductionQuantitiesResolved": False,
            "locks": {
                "attainmentActivated": False,
                "productionAuthorized": False,
                "publicationEligible": False,
                "gate3Authorized": False,
                "runtimeAiAssessment": "OFF",
            },
        },
    }


def reconcile_curriculum_targets(targets, *, memberships=None, ledger=None,
                                 inventory=(), inventory_scope="GENUINE", verify_inventory=None,
                                 briefs=(), schemas=None, lexical_schemas=None, test_only=False,
                                 asset_admissions=(), verify_asset_use=None, educational_horizon=None,
                                 attainment_claims=None, semantic_evidence=(),
                                 verify_semantic_evidence=None):
    """Recompute the R02 recommended group floor through REQ-09.

    Alternatives are separately specified, never added to current demand.
    Without membership the report is the unresolved group floor. Exact frozen
    memberships expand demand, and independently authenticated inventory can
    satisfy compatible slots. Simulated admissions never change genuine stock.
    Neither reconciliation nor preparation grants production authorization.
    """
    from .foundation_authority import CurriculumTargets

    _require(isinstance(targets, CurriculumTargets), "CURRICULUM_AUTHORITY_REQUIRED")
    closure = targets.closure
    pairs = closure["recipeObjectiveDispositions"]
    branches = closure["positiveBranchObjectiveDispositions"]
    groups = {g["targetRef"]: g for row in pairs for g in row["targetGroups"]}
    all_counts = Counter()
    dims = {name: {} for name in ("byLevel", "byCompetency", "byRecipe", "byObjective",
                                  "byBranch", "byCohort", "byRole")}
    instruction = set()
    pools = []
    dispositions = Counter()
    for entry in branches:
        objective, recipe, branch = (entry[k] for k in ("objective", "recipe", "branch"))
        spec = entry["targetSpecification"]
        dispositions[entry["disposition"]] += 1
        selected = spec["recommended"]
        mode = spec["mode"]
        primary = set(spec["primaryGroupRefs"])
        roles = ({"practice": (max(6, len(primary)), 2),
                  "independent": (max(4, len(primary)), 1)} if mode == "closed" else
                 {"self_review": (max(6, len(primary)), 2)} if mode == "self_review" else {})
        _require(len(spec["rolePools"]) == len(roles)
                 and {p["role"] for p in spec["rolePools"]} == set(roles),
                 "CURRICULUM_ROLE_POOL_MISMATCH")
        if selected:
            instruction.update(spec["instructionalGroupRefs"])
        branch_counts = Counter()
        for pool in spec["rolePools"]:
            role = pool["role"]
            base, cap = roles[role]
            total = ceil(base / .9)
            expected = (base * cap, cap, base, total - base, total)
            _require(tuple(pool[k] for k in ("opportunities", "opportunitiesPerFamily",
                     "targetFamilies", "reserveFamilies", "targetWithReserve")) == expected
                     and not pool["eligibleFamilyIds"] and not pool["reusedFamilyIds"]
                     and pool["missingFamilies"] == base and pool["missingWithReserve"] == total
                     and len(pool["baseSlots"]) == base and len(pool["reserveSlots"]) == total - base
                     and {s["focusRef"] for s in pool["baseSlots"]} == primary,
                     "CURRICULUM_ROLE_QUANTITY_MISMATCH")
            counts = Counter(opportunities=base*cap, baseFamilies=base, reserveFamilies=total-base,
                             familySlots=total)
            counts[role + "BaseFamilies"] = base
            counts[role + "FamilySlots"] = total
            for slot in pool["baseSlots"] + pool["reserveSlots"]:
                source = slot["sourceMode"]
                modes = source.split("+")
                _require(slot["focusRef"] in primary and source in spec["sourceModes"]
                         and ("image" in modes) == (slot["focusRef"] in spec["requiredVisualFocusRefs"]),
                         "CURRICULUM_SLOT_SOURCE_MISMATCH")
                counts["exerciseSourceBindings"] += len(modes)
                counts["textSourceBindings"] += sum(m in {"text", "structured_text"} for m in modes)
                counts["audioSourceBindings"] += modes.count("audio")
                counts["imageSourceBindings"] += modes.count("image")
                if "audio" in modes:
                    audio = spec["audioSpecification"]
                    _require(audio["provider"] == "edge-tts", "CURRICULUM_AUDIO_PROVIDER_MISMATCH")
                    counts["minimumAudioUtteranceBindings"] += (
                        modes.count("audio") * audio["minimumTurnsPerAudioSourceBinding"])
                else:
                    counts["minimumAudioUtteranceBindings"] += 0
                if "image" in modes:
                    origin = "ai_pre_generated" if recipe == "K3-30" else "deterministic_static_png_svg"
                    counts[origin + "ImageBindings"] += modes.count("image")
                counts["postAttemptFeedbackUseBindings"] += 1
                if role == "self_review":
                    counts["selfReviewModelOrChecklistUseBindings"] += 1
                if branch == "speech_response":
                    counts["learnerSpeechResponseSlots"] += 1
            branch_counts.update(counts)
            if selected:
                pools.append(pool)
                dims["byRole"].setdefault(role, Counter()).update(counts)
        _require(dict(branch_counts) == spec["quantity"], "CURRICULUM_BRANCH_QUANTITY_MISMATCH")
        if selected:
            all_counts.update(branch_counts)
            for dim, key in (("byLevel", objective[:2]), ("byCompetency", recipe[:2]),
                             ("byRecipe", recipe), ("byObjective", objective),
                             ("byBranch", recipe + ":" + branch), ("byCohort", spec["cohort"])):
                dims[dim].setdefault(key, Counter()).update(branch_counts)
    allocation = allocate_demand(pools, capacity_groups={})
    for pool, row in zip(pools, allocation, strict=True):
        _require({k: pool[k] for k in row} == row, "CURRICULUM_ALLOCATOR_MISMATCH")
    quantities = {"all": dict(all_counts), **{dim: {k: dict(v) for k, v in rows.items()}
                  for dim, rows in dims.items()}}
    projected = closure["quantities"]["recommendedFullCurriculum"]
    _require(all(projected[k] == v for k, v in quantities.items())
             and projected["knowledgeGroups"] == len(groups)
             and projected["instructionalGroupUseBindingsAtFloor"] == len(instruction),
             "CURRICULUM_QUANTITY_PROJECTION_MISMATCH")
    report = {"authority": {"productRevision": targets.product_revision,
                           "factoryRevision": targets.factory_revision,
                           "planSHA256": targets.plan_sha256,
                           **({"adoptedProductRevision": targets.adopted_product_revision,
                               "adoptionFactoryRevision": targets.adoption_factory_revision,
                               "adoptionSHA256": targets.adoption_sha256}
                              if targets.adopted_product_revision else {})},
            "catalog": {"recipes": len(targets.authority.recipes),
                        "branches": sum(len(r.branches) for r in targets.authority.recipes.values()),
                        "pairs": len(pairs), "positiveBranches": len(branches), "groups": len(groups),
                        "recommendedBranches": dispositions["RECOMMENDED_CONDITIONAL_TARGET"],
                        "alternatives": dispositions["CONDITIONAL_ALTERNATIVE_TARGET"],
                        "assisted": dispositions["COMPATIBLE_ASSISTED_ALTERNATIVE_CONDITIONAL"]},
            "quantities": quantities, "allocation": allocation,
            "instructionalGroupUseBindingsAtFloor": len(instruction),
            "unresolvedMembershipGroupRefs": sorted(instruction),
            "membershipStatus": "UNRESOLVED", "productionAuthorized": False,
            "publicationEligible": False}


    _require(not inventory or memberships is not None, "CURRICULUM_MEMBERSHIP_INPUT_INVALID")
    _require(educational_horizon is None or memberships is not None, "CURRICULUM_HORIZON_MEMBERSHIP_REQUIRED")
    _require(attainment_claims is None or memberships is not None, "CURRICULUM_ATTAINMENT_MEMBERSHIP_REQUIRED")
    _require(not briefs or (memberships is not None and schemas is not None and lexical_schemas is not None),
             "CURRICULUM_MEDIA_REPORT_INPUT_REQUIRED")
    _require(not asset_admissions or briefs, "CURRICULUM_MEDIA_REPORT_INPUT_REQUIRED")
    report["mediaDemand"] = {"groupFloor": _curriculum_media_demand(branches, groups, pools, {})}
    expanded = None
    pool_context = {}
    capacity_report = None
    claims_report = []
    if memberships is not None:
        _require(isinstance(memberships, dict) and set(memberships) <= set(groups)
                 and isinstance(ledger, dict) and state_valid(ledger),
                 "CURRICULUM_MEMBERSHIP_INPUT_INVALID")
        index = {r["_id"]: {**r, "revision": r.get("revision", 1)} for r in ledger["records"]}
        frozen = {ref: _frozen_curriculum_members(groups[ref], memberships, index)
                  for ref in memberships if memberships[ref].get("status") == "FROZEN"}
        expanded = [_expanded_curriculum_pool(p, entry["targetSpecification"], groups, memberships, index)
                    for entry in branches if entry["targetSpecification"]["recommended"]
                    for p in entry["targetSpecification"]["rolePools"]]
        pool_context = {p["pool"]: (entry, entry["targetSpecification"])
                        for entry in branches if entry["targetSpecification"]["recommended"]
                        for p in entry["targetSpecification"]["rolePools"]}
        expanded_counts = Counter()
        expanded_dims = {dim: {} for dim in dims}
        for p in expanded:
            entry, spec = pool_context[p["pool"]]
            role = p["role"]
            base, reserve, total = p["targetFamilies"], p["reserveFamilies"], p["targetWithReserve"]
            counts = Counter(opportunities=p["opportunities"], baseFamilies=base,
                             reserveFamilies=reserve, familySlots=total)
            counts[role + "BaseFamilies"] = base
            counts[role + "FamilySlots"] = total
            for slot in p["baseSlots"] + p["reserveSlots"]:
                modes = slot["sourceMode"].split("+")
                counts["exerciseSourceBindings"] += len(modes)
                counts["textSourceBindings"] += sum(m in {"text", "structured_text"} for m in modes)
                counts["audioSourceBindings"] += modes.count("audio")
                counts["imageSourceBindings"] += modes.count("image")
                counts["minimumAudioUtteranceBindings"] += (modes.count("audio") *
                    spec["audioSpecification"]["minimumTurnsPerAudioSourceBinding"] if "audio" in modes else 0)
                if "image" in modes:
                    origin = "ai_pre_generated" if entry["recipe"] == "K3-30" else "deterministic_static_png_svg"
                    counts[origin + "ImageBindings"] += modes.count("image")
                counts["postAttemptFeedbackUseBindings"] += 1
                if role == "self_review":
                    counts["selfReviewModelOrChecklistUseBindings"] += 1
                if entry["branch"] == "speech_response":
                    counts["learnerSpeechResponseSlots"] += 1
            expanded_counts.update(counts)
            for dim, key in (("byLevel", entry["objective"][:2]), ("byCompetency", entry["recipe"][:2]),
                             ("byRecipe", entry["recipe"]), ("byObjective", entry["objective"]),
                             ("byBranch", entry["recipe"] + ":" + entry["branch"]),
                             ("byCohort", spec["cohort"]), ("byRole", role)):
                expanded_dims[dim].setdefault(key, Counter()).update(counts)
        report["expandedQuantities"] = {"all": dict(expanded_counts),
            **{dim: {k: dict(v) for k,v in rows.items()} for dim, rows in expanded_dims.items()}}
        report["expandedAllocation"] = allocate_demand(expanded, capacity_groups={})
        capacity_report, capacity_index = _reconcile_curriculum_capacity_detailed(
            targets, expanded, pool_context, groups, memberships, frozen, index,
            inventory, inventory_scope, verify_inventory)
        report["capacity"] = capacity_report
        # Keep actual eligible inventory distinct from simulated admissions.
        # An independently admitted subset is not a complete inventory census.
        report["actualEligibleInventory"] = None
        report["admittedGenuineFamilyCount"] = (report["capacity"]["qualifiedFamilyCount"]
                                                 if inventory_scope == "GENUINE" else 0)
        report["genuineAdmittedReuse"] = (report["capacity"]["all"]["admittedReuse"]
                                           if inventory_scope == "GENUINE" else 0)
        if inventory_scope == "GENUINE":
            slots_by_pool = {}
            for slot in report["capacity"]["slots"]:
                slots_by_pool.setdefault(slot["pool"], []).append(slot)
            report["expandedAllocation"] = [
                {"pool": p["pool"], "targetFamilies": p["targetFamilies"],
                 "reusedFamilyIds": sorted(c for s in slots_by_pool[p["pool"]] if s["phase"] == "base"
                                           for c in s["admittedFamilyIds"]),
                 "missingFamilies": sum(s["missingCoverage"] for s in slots_by_pool[p["pool"]]
                                        if s["phase"] == "base")}
                for p in expanded]
        # Pool demand remains independently reproducible; admitted capacity is
        # reported in the allocation/coverage sections, never silently mixed
        # into the immutable group-floor projection.
        report["expandedPools"] = expanded
        if educational_horizon is not None or attainment_claims is not None:
            claims_report, horizon_report = _reconcile_claims_and_horizon(
                attainment_claims, educational_horizon, expanded, pool_context, groups,
                memberships, frozen, expanded_counts["familySlots"], capacity_index,
                semantic_evidence=semantic_evidence,
                verify_semantic_evidence=verify_semantic_evidence)
            if horizon_report is not None:
                report["educationalHorizon"] = horizon_report
        report["unresolvedMembershipGroupRefs"] = sorted(instruction - set(frozen))
        report["membershipStatus"] = "UNRESOLVED" if report["unresolvedMembershipGroupRefs"] else "FROZEN_TEST_ONLY"
        report["requiredInstructionMemberBindingsAtPartialFloor"] = sum(
            len(frozen.get(ref, ())) or 1 for ref in instruction)
        member_coverage = {ref: {"requiredMemberIds": sorted(frozen.get(ref, {})),
                                 "availableEligibleMemberIds": [], "simulatedAvailableMemberIds": [],
                                 "admittedBaseMemberIdsByRole": {}, "admittedReserveMemberIdsByRole": {},
                                 "admittedBaseSupportMemberIdsByRole": {}, "admittedReserveSupportMemberIdsByRole": {},
                                 "membershipStatus": "FROZEN_TEST_ONLY" if ref in frozen else "UNRESOLVED",
                                 "missingMemberIds": sorted(frozen.get(ref, {}))}
                           for ref in sorted(instruction)}
        for slot in report["capacity"]["slots"]:
            coverage = member_coverage[slot["groupRef"]]
            field = ("simulatedAvailableMemberIds" if inventory_scope == "TEST_ONLY"
                     else "availableEligibleMemberIds")
            coverage[field] = sorted(set(coverage[field]) | set(slot["compatibleMemberIds"].values()))
            field = "admitted" + slot["phase"].title() + "MemberIdsByRole"
            members = coverage[field].setdefault(slot["role"], [])
            coverage[field][slot["role"]] = sorted(set(members) |
                {r["memberId"] for r in slot["admittedMembers"]})
            for support in slot["supportRefs"]:
                supporting = member_coverage[support]
                available_field = ("simulatedAvailableMemberIds" if inventory_scope == "TEST_ONLY"
                                   else "availableEligibleMemberIds")
                if slot["availableCompatibleCapacity"]:
                    supporting[available_field] = sorted(set(supporting[available_field]) | set(frozen[support]))
                if slot["admittedMembers"]:
                    role_members = supporting["admitted" + slot["phase"].title() + "SupportMemberIdsByRole"]
                    role_members[slot["role"]] = sorted(set(role_members.get(slot["role"], [])) | set(frozen[support]))
        for coverage in member_coverage.values():
            # This is practice/self-review coverage, not a mastery claim.
            taught = {m for field in ("admittedBaseMemberIdsByRole", "admittedBaseSupportMemberIdsByRole")
                      for role, ids in coverage[field].items()
                      if role in {"practice", "self_review"} for m in ids}
            coverage["missingMemberIds"] = sorted(set(coverage["requiredMemberIds"]) - taught)
            coverage["scope"] = inventory_scope
        for ref, coverage in member_coverage.items():
            coverage["instructionalMissingMemberIds"] = report["capacity"]["instructionalCoverage"]["byGroup"][ref]["missingMemberIds"]
        report["memberCoverage"] = member_coverage
        materialized = produce_text_cohort(list(briefs), ledger=ledger, lexical_schemas=lexical_schemas,
            schemas=schemas, authority=targets.authority, curriculum_targets=targets, memberships=memberships,
            test_only=test_only) if briefs else []
        report["mediaDemand"]["membershipExpanded"] = _curriculum_media_demand(
            branches, groups, expanded, frozen, materialized, asset_admissions=asset_admissions,
            verify_asset_use=verify_asset_use, test_only=test_only)
    report["policyReconciliation"] = _reconcile_policy_demand(
        targets, branches, groups, pools, quantities, expanded, pool_context,
        capacity_report, claims_report, report.get("educationalHorizon"),
        report["unresolvedMembershipGroupRefs"])
    return report
