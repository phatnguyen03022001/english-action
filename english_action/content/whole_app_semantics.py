"""Deterministic DATA-05 semantic checks; never infer official scoring or media QA."""
from __future__ import annotations


def _duplicate(sequence: list) -> bool:
    return len(sequence) != len(set(sequence))


def reviewed_blank_sets(answer):
    """Exact jointly valid alternatives; never interpret a free-text condition."""
    sets = answer.get("acceptedResponseSets")
    blanks = answer.get("blanks")
    field = "acceptedValues" if answer.get("mode") == "typed" else "acceptedOptionIds"
    if not isinstance(sets, list) or not sets or not isinstance(blanks, dict) or not blanks:
        return None
    try:
        projected = {k: set(v[field]) | {x for alt in v.get("contextAlternatives", ())
                     for x in alt[field]} for k, v in blanks.items()}
        if any(not isinstance(row, dict) or row.keys() != blanks.keys()
               or any(not isinstance(v, str) or not v.strip() or v not in projected[k]
                      for k, v in row.items()) for row in sets):
            return None
        if len({tuple(sorted(row.items())) for row in sets}) != len(sets):
            return None
        if any({row[k] for row in sets} != values for k, values in projected.items()):
            return None
        if field == "acceptedOptionIds" and (
                any(not values <= answer["options"].keys() for values in projected.values())
                or (answer.get("optionReuse") == "forbidden"
                    and any(_duplicate(list(row.values())) for row in sets))):
            return None
        return sets
    except (KeyError, TypeError, AttributeError):
        return None


def check_bounded_word_count(record, state, item=None, *, owner=None) -> None:
    """Check declared bounds; Foundation counts whitespace-delimited units only."""
    answer = record.get("answer", {})
    if not isinstance(answer, dict) or answer.get("kind") != "short_text":
        return
    # A canonical AnswerSpec is attributed to the active borrowing item.
    path = "answer/" if owner is None else "answerSpecRef/answer/"
    owner = record if owner is None else owner
    bounds = answer.get("wordCount")
    limits = []
    for source in (record, item):
        if source is not None:
            response = source.get("response")
            constraints = response.get("constraints") if isinstance(response, dict) else None
            if isinstance(constraints, dict) and "maxWords" in constraints:
                limits.append(constraints["maxWords"])
    if bounds is None and not limits:
        return
    if bounds is not None:
        if not isinstance(bounds, dict) or "maximum" not in bounds:
            state.add("ANSWER_WORD_COUNT_BOUNDS", owner, path + "wordCount")
            return
        limits.append(bounds["maximum"])
    minimum = bounds.get("minimum", 0) if bounds is not None else 0
    if (type(minimum) is not int or minimum < 0
            or any(type(value) is not int or value < 1 for value in limits)
            or any(minimum > value for value in limits)):
        state.add("ANSWER_WORD_COUNT_BOUNDS", owner, path + "wordCount")
        return
    if len(set(limits)) > 1:
        state.add("ANSWER_WORD_COUNT_CONFLICT", owner,
                  path + "wordCount/maximum" if bounds is not None else "response/constraints/maxWords")
        return
    if record.get("itemRef", {}).get("targetKind") != "foundation_item":
        # Exam-specific counting conventions require their own verified policy.
        return
    # An open Foundation short response is typed but explicitly self-reviewed.
    # Bounds still apply to the response contract, not to a sample answer key.
    if answer.get("reviewMode") == "self_review":
        return
    values = answer.get("acceptedValues")
    if not isinstance(values, list) or not values:
        state.add("ANSWER_WORD_COUNT", owner, path + "acceptedValues")
        return
    for n, value in enumerate(values):
        if not isinstance(value, str) or not minimum <= len(value.split()) <= limits[0]:
            state.add("ANSWER_WORD_COUNT", owner, f"{path}acceptedValues/{n}")


def _response_check(record, state) -> None:
    answer = record["answer"]
    response = record["response"]
    kind = response["interactionKind"]
    if answer["kind"] != kind or answer.get("mode") != response["variant"]:
        state.add("ANSWER_RESPONSE_MISMATCH", record, "answer/mode")
    if kind == "choice":
        options = answer["options"]
        keys = answer.get("correctKeys", ())
        if any(k not in options for k in keys):
            state.add("ANSWER_OPTION_MISSING", record, "answer/correctKeys")
        if _duplicate(list(options.values())):
            state.add("ANSWER_OPTION_DUPLICATE", record, "answer/options")
        if len(keys) < answer.get("minSelections", 1) or len(keys) > answer.get("maxSelections", 1):
            state.add("ANSWER_CARDINALITY", record, "answer/correctKeys")
        if answer.get("mode") == "position_set":
            positions = answer.get("positions", ())
            if (len(positions) != len(keys) or _duplicate([p["key"] for p in positions])
                    or {p["correctOptionKey"] for p in positions} != set(keys)):
                state.add("ANSWER_POSITION_BINDING", record, "answer/positions")
    elif kind == "fill_blank":
        options = answer.get("options", {})
        blanks = answer["blanks"]
        if not blanks:
            state.add("ANSWER_BLANK_MISSING", record, "answer/blanks")
        for key, blank in blanks.items():
            for option in [*blank.get("acceptedOptionIds", ()), *[v for alt in blank.get("contextAlternatives", ()) for v in alt.get("acceptedOptionIds", ())]]:
                if option not in options:
                    state.add("ANSWER_OPTION_MISSING", record, f"answer/blanks/{key}")
        if "acceptedResponseSets" in answer and (
                record["itemRef"]["targetKind"] != "foundation_item" or reviewed_blank_sets(answer) is None):
            state.add("ANSWER_CONTEXTUAL_SET_INVALID", record, "answer/acceptedResponseSets")
        if answer["mode"] in ("dropdown", "drag_drop"):
            if answer.get("optionReuse") == "forbidden" and "acceptedResponseSets" not in answer:
                accepted = [key for blank in blanks.values() for key in blank.get("acceptedOptionIds", ())]
                if _duplicate(accepted):
                    state.add("ANSWER_REUSE_INVALID", record, "answer/blanks")
        elif answer["mode"] == "typed" and options:
            state.add("ANSWER_MODE_MISMATCH", record, "answer/options")
        for key, blank in blanks.items():
            values = blank.get("acceptedValues", ())
            if _duplicate(list(values)):
                state.add("ANSWER_ALTERNATIVE_DUPLICATE", record, f"answer/blanks/{key}")
        item = state.index.get(("foundation_item", record["itemRef"]["id"], record["itemRef"]["revision"])) or (
            state.index.get(("exam_item", record["itemRef"]["id"], record["itemRef"]["revision"])))
        if item:
            count = item.get("response", {}).get("constraints", {}).get("blankCount")
            if count is not None and count != len(blanks):
                state.add("ANSWER_BLANK_COUNT", record, "answer/blanks")
    elif kind == "matching_ordering":
        tokens = answer["tokens"]
        for token in answer.get("sequence", ()):
            if token not in tokens:
                state.add("ANSWER_TOKEN_MISSING", record, "answer/sequence")
        if answer.get("relationMode") == "complete_order":
            sequence = answer.get("sequence", ())
            if set(sequence) != set(tokens) or _duplicate(list(sequence)):
                state.add("ANSWER_ORDER_INCOMPLETE", record, "answer/sequence")
            seen = {tuple(sequence)}
            for n, alternative in enumerate(answer.get("alternativeSequences", ())):
                path = f"answer/alternativeSequences/{n}"
                if any(token not in tokens for token in alternative):
                    state.add("ANSWER_TOKEN_MISSING", record, path)
                if set(alternative) != set(tokens) or _duplicate(list(alternative)):
                    state.add("ANSWER_ORDER_INCOMPLETE", record, path)
                identity = tuple(alternative)
                if identity in seen:
                    state.add("ANSWER_ALTERNATIVE_DUPLICATE", record, path)
                seen.add(identity)
        elif "alternativeSequences" in answer:
            state.add("ANSWER_MODE_MISMATCH", record, "answer/alternativeSequences")
        relations = answer.get("relations", ())
        if record["itemRef"]["targetKind"] == "foundation_item" and answer.get("relationMode") == "pairing":
            if (_duplicate([r["from"] for r in relations])
                    or (answer.get("optionReuse") == "forbidden" and _duplicate([r["to"] for r in relations]))):
                state.add("ANSWER_PAIRING_AMBIGUOUS", record, "answer/relations")
        for relation in relations:
            if relation["from"] not in tokens or relation["to"] not in tokens:
                state.add("ANSWER_TOKEN_MISSING", record, "answer/relations")
    elif kind == "speech_response":
        if answer.get("evidenceRequired") != "audio_recording":
            state.add("SPEECH_EVIDENCE_INVALID", record, "answer/evidenceRequired")
    elif kind in ("extended_text", "short_text"):
        # Structure is constrained by schema; open semantic equivalence is unverified.
        if kind == "extended_text" and not answer.get("checklist"):
            state.add("REVIEW_CHECKLIST_MISSING", record, "answer/checklist")
        if kind == "short_text":
            if answer.get("reviewMode") == "self_review" and (
                    record["itemRef"].get("targetKind") != "foundation_item"
                    or not answer.get("checklist") or "acceptedValues" in answer):
                state.add("REVIEW_CHECKLIST_INVALID", record, "answer")
            ref = record["itemRef"]
            item = state.index.get((ref["targetKind"], ref["id"], ref["revision"]))
            if answer.get("normalization") == "sentence_form" and (
                    not isinstance(item,dict) or item.get("recipeCode")!="K4-32"):
                state.add("NORMALIZATION_SCOPE_INVALID",record,"answer/normalization")
            if answer.get("normalization") == "dictation_words" and (
                    not isinstance(item, dict) or item.get("recipeCode") != "K1-16"
                    or ref["targetKind"] != "foundation_item"):
                state.add("NORMALIZATION_SCOPE_INVALID", record, "answer/normalization")
            check_bounded_word_count(record, state, item)


def _assessment_check(record, state) -> None:
    kind = record["response"]["interactionKind"]
    dimensions = record.get("dimensions", ())
    if kind == "speech_response":
        acoustic_terms = ("pronunciation", "fluency", "prosody", "intonation", "timing")
        for dimension in dimensions:
            if any(term in dimension["name"].lower() for term in acoustic_terms):
                if dimension["status"] == "supported" and not (
                        {"audio_recording", "acoustic_measurement"} &
                        set(dimension.get("acceptedEvidence", ()))):
                    state.add("ACOUSTIC_EVIDENCE_MISSING", record, "dimensions")
                elif dimension["status"] == "supported" and state.eligibility:
                    state.add("ACOUSTIC_VALIDATION_UNAVAILABLE", record, "dimensions", blocked=True)
    if record["evaluationMode"] == "deterministic":
        if any(d["status"] != "supported" for d in dimensions):
            state.add("ASSESSMENT_UNSUPPORTED_DIMENSION", record, "dimensions")
    if record["evaluationMode"] == "conditional_future" and state.eligibility:
        state.add("ASSESSMENT_UNAVAILABLE", record, "evaluationMode", blocked=True)


def _positions(record, state, rows, path, *, field="position", label=None):
    numbers = [r[field] for r in rows]
    if len(numbers) != len(set(numbers)) or sorted(numbers) != list(range(1, len(numbers) + 1)):
        state.add("ORDER_INVALID", record, path)
    if label and _duplicate([r[label] for r in rows]):
        state.add("DUPLICATE_SECTION", record, path)


def _exam_check(record, state) -> None:
    kind = record["kind"]
    if kind == "exam_version":
        _positions(record, state, record.get("sections", ()), "sections", label="key")
        return
    if kind == "task_profile":
        if record.get("policyStatus") == "unresolved" and state.eligibility:
            state.add("POLICY_UNVERIFIED", record, "policyStatus", blocked=True)
        grouping = record.get("grouping", {})
        if grouping.get("maximumItems", 0) and (
                grouping["maximumItems"] < grouping.get("minimumItems", 1)):
            state.add("GROUP_COUNT_INVALID", record, "grouping")
        return
    if kind == "blueprint":
        _positions(record, state, record.get("sections", ()), "sections", label="section")
        if record["completeness"] == "evidence_backed" and state.eligibility:
            # Declared references alone do not authenticate a provider composition.
            if not record.get("ruleRefs"):
                state.add("BLUEPRINT_POLICY_UNVERIFIED", record, "ruleRefs", blocked=True)
        return
    if kind == "exam_form":
        _positions(record, state, record.get("sections", ()), "sections", label="section")
        for section in record["sections"]:
            for group in section["groups"]:
                refs = [r["itemRef"]["id"] for r in group["items"]]
                if _duplicate(refs):
                    state.add("FORM_DUPLICATE_ITEM", record, "sections/groups/items")
        if record.get("claim") != "illustrative_only" and state.eligibility:
            state.add("FORM_SCORING_UNVERIFIED", record, "claim", blocked=True)


def _speech_text(text: str) -> str:
    """Collapse whitespace only; preserve words, case and punctuation."""
    return " ".join(text.split())


def _ordered_speech(record):
    return [(t["speakerKey"], _speech_text(t["text"]))
            for t in sorted(record["turns"], key=lambda t: t["position"])]


def check_audio_source(record, content, state) -> None:
    """Compare complete speech against the exact shared or embedded source."""
    actual = _ordered_speech(record)
    kind = content.get("kind")
    if kind == "transcript":
        expected = [(t["speakerKey"], _speech_text(t["text"])) for t in content["turns"]]
        if actual != expected:
            state.add("MEDIA_SOURCE_MISMATCH", record, "sourceBinding")
    elif kind == "text":
        if _speech_text(content["text"]) != " ".join(text for _, text in actual):
            state.add("MEDIA_SOURCE_MISMATCH", record, "sourceBinding")
        elif len({speaker for speaker, _ in actual}) != 1:
            # Unstructured source text cannot establish multiple speaker assignments.
            state.add("MEDIA_SOURCE_UNVERIFIED", record, "sourceBinding", blocked=True)
    else:
        state.add("MEDIA_SOURCE_UNVERIFIED", record, "sourceBinding", blocked=True)


def _audio_check(record, state) -> None:
    turns = record["turns"]
    speakers = {s["key"] for s in record["speakers"]}
    if len(speakers) != len(record["speakers"]):
        state.add("MEDIA_SPEAKER_DUPLICATE", record, "speakers")
    _positions(record, state, turns, "turns")
    for turn in turns:
        if turn["speakerKey"] not in speakers:
            state.add("MEDIA_SPEAKER_MISSING", record, "turns")
    ordered = _ordered_speech(record)
    expected = " ".join(text for _, text in ordered)
    if expected != _speech_text(record["reviewedText"]):
        state.add("MEDIA_REVIEWED_TEXT_MISMATCH", record, "reviewedText")
    transcript = _speech_text(record["transcript"])
    used = {speaker for speaker, _ in ordered}
    # Plain transcripts are unambiguous only for a single speaking identity.
    # Otherwise require every turn's exact speaker key, colon, space, and text.
    # Whitespace normalization must not alias distinct labels.
    if len(used) != 1 or transcript != expected:
        if any(":" in key or key != _speech_text(key) for key in used):
            state.add("MEDIA_TRANSCRIPT_UNVERIFIED", record, "transcript", blocked=True)
        elif transcript != " ".join(f"{speaker}: {text}" for speaker, text in ordered):
            state.add("MEDIA_TRANSCRIPT_MISMATCH", record, "transcript")
    positions = {t["position"] for t in turns}
    for pause in record.get("pauses", ()):
        if pause["afterTurn"] not in positions:
            state.add("MEDIA_PAUSE_INVALID", record, "pauses")


def core_structured_contents(record):
    """Yield only structured Core payloads, never unrelated canonical facts."""
    if record["kind"] == "stimulus":
        content = record.get("content")
        if isinstance(content, dict) and content.get("kind") in ("chart_facts", "table"):
            yield content, "content"
    elif record["kind"] in ("foundation_item", "exam_item"):
        sources = record.get("sources")
        if isinstance(sources, list):
            for n, source in enumerate(sources):
                if isinstance(source, dict) and source.get("binding") == "embedded":
                    content = source.get("content")
                    if isinstance(content, dict) and content.get("kind") in ("chart_facts", "table"):
                        yield content, f"sources/{n}/content"


def _structured_check(record, state, facts, path) -> None:
    """Check identities and cardinality without inventing or changing source facts."""
    if facts["kind"] == "chart_facts":
        count = len(facts["categories"])
        code = "MEDIA_CHART_SHAPE" if record["kind"] == "image_source" else "STRUCTURED_CHART_SHAPE"
        for n, series in enumerate(facts["series"]):
            if len(series["values"]) != count:
                state.add(code, record, f"{path}/series/{n}/values")
    elif facts["kind"] == "table":
        columns = set()
        for n, column in enumerate(facts["columns"]):
            key = column["key"]
            if key in columns:
                state.add("STRUCTURED_TABLE_COLUMN_DUPLICATE", record, f"{path}/columns/{n}/key")
            columns.add(key)
        for n, row in enumerate(facts["rows"]):
            assigned = set()
            for m, cell in enumerate(row["cells"]):
                key = cell["columnKey"]
                cell_path = f"{path}/rows/{n}/cells/{m}/columnKey"
                if key not in columns:
                    state.add("STRUCTURED_TABLE_COLUMN_MISSING", record, cell_path)
                if key in assigned:
                    state.add("STRUCTURED_TABLE_CELL_DUPLICATE", record, cell_path)
                assigned.add(key)


def check_core_structured(record, state) -> None:
    for facts, path in core_structured_contents(record):
        _structured_check(record, state, facts, path)


def _image_check(record, state) -> None:
    facts = record["sourceFacts"]
    # Free-text scene relations cannot establish the reviewed data-graphic
    # exception. Enforce the source boundary even with older consumer schemas.
    if (record.get("renderingOrigin") == "deterministic_static_png_svg"
            and facts["kind"] not in ("chart_facts", "table")):
        state.add("MEDIA_DETERMINISTIC_SOURCE_REQUIRES_CHART_OR_TABLE_FACTS",
                  record, "sourceFacts/kind")
    objects = {obj["key"] for obj in record["requiredObjects"]}
    if len(objects) != len(record["requiredObjects"]):
        state.add("MEDIA_OBJECT_DUPLICATE", record, "requiredObjects")
    for relation in record.get("spatialRelations", ()):
        if relation["fromKey"] not in objects or relation["toKey"] not in objects:
            state.add("MEDIA_SPATIAL_REFERENCE", record, "spatialRelations")
    known_labels = {r["key"] for r in record.get("labels", ())}
    for region in record.get("answerRegions", ()):
        if region["key"] not in objects and region["key"] not in known_labels:
            state.add("MEDIA_ANSWER_REGION_MISSING", record, "answerRegions")
    _structured_check(record, state, facts, "sourceFacts")
    if facts["kind"] == "chart_facts":
        values = [v for series in facts["series"] for v in series["values"]]
        for scale in record.get("scaleConstraints", ()):
            if scale["minimum"] >= scale["maximum"]:
                state.add("MEDIA_CHART_SCALE", record, "scaleConstraints")
            if scale["axis"] == "y" and any(
                    v < scale["minimum"] or v > scale["maximum"] for v in values):
                state.add("MEDIA_CHART_SCALE", record, "scaleConstraints")


def _lifecycle_check(record, state) -> None:
    lifecycle = record.get("lifecycle")
    if not lifecycle or lifecycle["state"] != "superseded":
        return
    reference = lifecycle["supersededBy"]
    if reference["targetKind"] != record["kind"]:
        state.add("SUPERSESSION_TYPE", record, "lifecycle/supersededBy")
    if reference["id"] == record["id"] and reference["revision"] <= record["revision"]:
        state.add("SUPERSESSION_REVISION", record, "lifecycle/supersededBy")
    state.link(record, reference, "lifecycle/supersededBy", record_edge=False)


def validate_semantics(record, state) -> None:
    """Cross-field checks only; uncertainty is not converted into a score."""
    kind = record["kind"]
    if kind == "answer_spec":
        _response_check(record, state)
    elif kind == "assessment_metadata":
        _assessment_check(record, state)
    elif kind in ("exam_version", "task_profile", "blueprint", "exam_form"):
        _exam_check(record, state)
    elif kind == "audio_source":
        _audio_check(record, state)
    elif kind == "image_source":
        _image_check(record, state)
    if kind in ("stimulus", "foundation_item", "exam_item"):
        check_core_structured(record, state)
        _lifecycle_check(record, state)
