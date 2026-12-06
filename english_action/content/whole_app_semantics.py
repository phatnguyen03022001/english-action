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
            recipe = item.get("recipeCode") if isinstance(item, dict) else None
            declared_sentence_format = (recipe in {"N2-08", "N2-09"}
                                        and ref["targetKind"] == "foundation_item"
                                        and answer.get("formattingNotAssessed") is True
                                        and answer.get("normalization") == "sentence_form")
            if ((answer.get("normalization") == "sentence_form"
                 and recipe != "K4-32" and not declared_sentence_format)
                or ("formattingNotAssessed" in answer and not declared_sentence_format)):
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
    elif kind == "text" or (kind == "segments" and "production" in record):
        source_text = content["text"] if kind == "text" else " ".join(s["text"] for s in content["segments"])
        if _speech_text(source_text) != " ".join(text for _, text in actual):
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


    if "production" in record:
        from .multi_speaker import _LOCALE, _VOICE
        production = record["production"]
        for speaker in record["speakers"]:
            if (not _LOCALE.fullmatch(speaker["locale"]) or not _VOICE.fullmatch(speaker["voice"])
                    or not speaker["voice"].startswith(speaker["locale"] + "-")
                    or not speaker.get("accent")):
                state.add("MEDIA_SPEAKER_CONFIGURATION_INVALID", record, "speakers")
        if any(t.get("synthesisText") != t["text"] for t in turns):
            state.add("MEDIA_SYNTHESIS_TEXT_MISMATCH", record, "turns")
        if ((record.get("pronunciation") or record.get("sourceCriticalCues"))
                and production["acousticRequirement"] == "none"):
            state.add("MEDIA_ACOUSTIC_EVIDENCE_REQUIRED", record, "production/acousticRequirement")
        if production["acousticRequirement"] == "unsupported_control":
            state.add("MEDIA_ACOUSTIC_CONTROL_UNSUPPORTED", record, "production/acousticRequirement",
                      blocked=True)
        if set(speakers) != used:
            state.add("MEDIA_UNUSED_SPEAKER", record, "speakers")
        pause_map = {}
        for pause in record.get("pauses", ()):
            position = pause["afterTurn"]
            if position in pause_map:
                state.add("MEDIA_PAUSE_DUPLICATE", record, "pauses")
            pause_map[position] = pause["milliseconds"]
        if any(t["position"] in pause_map and "pauseAfterMs" in t
               and t["pauseAfterMs"] != pause_map[t["position"]] for t in turns):
            state.add("MEDIA_PAUSE_CONFLICT", record, "pauses")
        if production["method"] == "single_utterance" and (
                len(turns) != 1 or len(speakers) != 1 or
                any(t.get("pauseAfterMs", 0) for t in turns) or any(pause_map.values())):
            state.add("MEDIA_SINGLE_UTTERANCE_UNSUPPORTED", record, "production/method", blocked=True)
        if production["method"] == "multi_speaker_dialogue" and len(used) < 2:
            state.add("MEDIA_DIALOGUE_SPEAKERS_REQUIRED", record, "production/method", blocked=True)
        if production["method"] == "multi_speaker_dialogue":
            try:
                audio_producer_inputs(record)
            except (ValueError, KeyError):
                state.add("MEDIA_DIALOGUE_CONFIGURATION_UNSUPPORTED", record, "production", blocked=True)


def audio_producer_inputs(record):
    """Project exact local edge-tts inputs without invoking synthesis."""
    from .multi_speaker import _validate
    production = record["production"]
    settings = production["settings"]
    speakers = {s["key"]: {"voice": s["voice"], "locale": s["locale"]}
                for s in record["speakers"]}
    pauses = {p["afterTurn"]: p["milliseconds"] for p in record.get("pauses", ())}
    turns = sorted(record["turns"], key=lambda t: t["position"])
    if production["method"] == "single_utterance":
        if len(turns) != 1 or len(speakers) != 1:
            raise ValueError("MEDIA_SINGLE_UTTERANCE_UNSUPPORTED")
        return {"method": "local_edge_tts_authoring_only", "outputFormat": "mp3",
                "text": turns[0]["synthesisText"], **speakers[turns[0]["speakerKey"]],
                "settings": settings}
    binding = record["sourceBinding"]
    ref = binding.get("ref", binding.get("itemRef"))
    refs = [ref] + ([binding["entryRef"]] if "entryRef" in binding else [])
    utterances = [{"id": "turn-" + str(t["position"]), "order": t["position"],
                   "speaker": t["speakerKey"], "text": t["synthesisText"],
                   "pauseMs": t.get("pauseAfterMs", pauses.get(t["position"], 0))} for t in turns]
    spec = {"source": {"sourceRef": record["provenance"]["sourceRef"],
                       "sourceRevision": ref["revision"], "contentRevision": ref["revision"],
                       "objective": record["intendedUse"], "construct": production["semanticContext"],
                       "dependencies": [r["id"] + "@" + str(r["revision"]) for r in refs],
                       "transcript": " ".join(t["text"] for t in utterances)},
            "speakers": speakers, "utterances": utterances, "settings": settings}
    try:
        _validate(spec)
    except ValueError as exc:
        raise ValueError("MEDIA_DIALOGUE_CONFIGURATION_UNSUPPORTED:" + str(exc)) from exc
    return {"method": "local_edge_tts_authoring_only", "outputFormat": "wav_pcm_s16le_24000_mono",
            "dialogue": spec}


def core_structured_contents(record):
    """Yield only structured Core payloads, never unrelated canonical facts."""
    if record["kind"] == "stimulus":
        content = record.get("content")
        if isinstance(content, dict) and content.get("kind") in ("chart_facts", "table", "diagram_facts"):
            yield content, "content"
    elif record["kind"] in ("foundation_item", "exam_item"):
        sources = record.get("sources")
        if isinstance(sources, list):
            for n, source in enumerate(sources):
                if isinstance(source, dict) and source.get("binding") == "embedded":
                    content = source.get("content")
                    if isinstance(content, dict) and content.get("kind") in ("chart_facts", "table", "diagram_facts"):
                        yield content, f"sources/{n}/content"


def _structured_check(record, state, facts, path) -> None:
    """Check identities and cardinality without inventing or changing source facts."""
    if facts["kind"] == "chart_facts":
        count = len(facts["categories"])
        code = "MEDIA_CHART_SHAPE" if record["kind"] == "image_source" else "STRUCTURED_CHART_SHAPE"
        for n, series in enumerate(facts["series"]):
            if len(series["values"]) != count:
                state.add(code, record, f"{path}/series/{n}/values")
    elif facts["kind"] == "diagram_facts":
        keys = [node["key"] for node in facts["nodes"]]
        edges = [(e["fromKey"], e["toKey"], e["label"]) for e in facts["edges"]]
        if len(set(keys)) != len(keys) or len(set(edges)) != len(edges):
            state.add("STRUCTURED_DIAGRAM_DUPLICATE", record, path)
        if any(a not in keys or b not in keys for a,b,_ in edges):
            state.add("STRUCTURED_DIAGRAM_ENDPOINT_MISSING", record, path)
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


# Product-bound gpt-image AGENTS.md, pre-render vocabulary illustration
# contract. Keep the semantic mapping outside the frozen physical prompt.
IMAGE_WORKFLOW_REVISION = "8cef0cc062989e6a2ec0b812d409a64bc77e3326"
IMAGE_STYLE = (
    "Single isolated soft 3D matte clay miniature vignette, centered in generous pure white space, "
    "smooth rounded stylized forms, clean studio softbox lighting, soft subtle grounding shadow. "
    "Use 2–3 colors from a warm terracotta, sage green, mustard yellow and deep navy palette, "
    "plus natural or meaning-critical colors when needed. Flat pure white background, "
    "clean blank margins, completely wordless."
)
IMAGE_OUTPUT = {"count": 1, "aspectRatio": "1:1", "wordless": True}


def lexical_image_context(sense, inventory, *, contextual):
    """Exact available lexical context; not a new sense or similarity index.

    Include sibling senses, same-spelling homographs and existing direct
    sense relations. The independent reviewer decides which are competing
    interpretations. Missing inventory evidence never implies exhaustiveness.
    """
    from .spawn import _hash

    def bound(record, *fields):
        return {**{k: record[k] for k in ("_id", "revision", *fields) if k in record},
                "recordDigest": _hash(record)}
    active = sorted((r for r in inventory.values() if r.get("lifecycleStatus") == "active"),
                    key=lambda r: r["_id"])
    entry = inventory[sense["entryId"]]
    siblings = [r for r in active if r["_id"].startswith("sns_")
                and r["_id"] != sense["_id"] and r.get("entryId") == entry["_id"]]
    homographs = {r["_id"]: r for r in active if r["_id"].startswith("lex_")
                  and r["_id"] != entry["_id"] and r["language"] == entry["language"]
                  and r["lemma"].casefold() == entry["lemma"].casefold()}
    other_senses = [r for r in active if r["_id"].startswith("sns_")
                    and r.get("entryId") in homographs]
    relations = [r for r in active if r["_id"].startswith("rel_")
                 and sense["_id"] in (r["sourceId"], r["targetId"])
                 and r["sourceId"].startswith("sns_") and r["targetId"].startswith("sns_")]
    linked_ids = {r[k] for r in relations for k in ("sourceId", "targetId")} - {sense["_id"]}
    linked = [inventory[k] for k in sorted(linked_ids) if k in inventory
              and inventory[k].get("lifecycleStatus") == "active"]
    sense_fields = ("entryId", "definition", "register", "usageNote", "domain",
                    "usageRestrictions", "contrastiveNotes", "examples")
    result = {
        "lexicalEntry": bound(entry, "lemma", "language", "pos", "entryKind", "homographNumber"),
        "selectedSense": {**sense, "recordDigest": _hash(sense)},
        "siblingSenses": [bound(r, *sense_fields) for r in siblings],
        "homographEntries": [bound(r, "lemma", "language", "pos", "entryKind", "homographNumber")
                             for r in homographs.values()],
        "homographSenses": [bound(r, *sense_fields) for r in other_senses],
        "relatedSenses": [bound(r, *sense_fields) for r in linked],
        "senseRelations": [bound(r, "relationType", "sourceId", "targetId", "qualifiers") for r in relations],
        "relatedEntries": [bound(inventory[k], "lemma", "language", "pos", "entryKind")
                           for k in sorted({r["entryId"] for r in linked})],
        "contrastiveNotes": sense.get("contrastiveNotes", []),
        "inventoryCoverage": "AVAILABLE_CANONICAL_RECORDS_ONLY",
    }
    if contextual:
        result["lexicalForms"] = [bound(r, "form", "locale") for r in active
                                  if r["_id"].startswith("frm_") and r["entryId"] == entry["_id"]]
    return result


def _masked_lexical_occurrence(anchor, prefix, suffix, context):
    """A single literal canonical occurrence must be wholly removed.

    The canonical sense and anchor bind meaning; entry forms bind spelling.
    No stemming, fuzzy matching, guessed inflection or repeated answer leak.
    """
    import re

    start = len(prefix)
    end = len(anchor) - len(suffix)
    entry = context["lexicalEntry"]
    surfaces = [(entry["lemma"], entry["_id"])]
    surfaces.extend((form["form"], form["_id"]) for form in context["lexicalForms"])
    exact, leaked = [], False
    for surface, identifier in surfaces:
        # Lookahead retains overlapping multiword occurrences as ambiguity.
        pattern = r"(?=(?<!\w)(" + re.escape(surface) + r")(?!\w))"
        for match in re.finditer(pattern, anchor, re.IGNORECASE):
            if match.group(1).casefold() != surface.casefold():
                continue
            left, right = match.span(1)
            if (left, right) == (start, end):
                exact.append(identifier)
            elif not (start <= left and right <= end):
                leaked = True
    if not exact or leaked:
        return None
    return {"span": [start, end], "text": anchor[start:end],
            "canonicalSurfaceRefs": sorted(set(exact))}


def image_semantic_claims(record, context):
    """Validate the current pre-render mapping; never authenticate semantic judgment.

    The caller derives context from exact admitted curriculum/source records.
    Findings are subsequently reviewed using the existing independent QA and
    claim-binding mechanism. Historical DATA-04 preparation is unchanged.
    """
    import re
    from .spawn import _hash

    production = record.get("production", {})
    mapping = production.get("imageSemantic", {})
    scene, prompt = record.get("sceneDescription", ""), record.get("prompt", "")
    def text(value):
        return isinstance(value, str) and bool(value.strip())
    def fail(code):
        return [code], None
    banned = r"\b(?:vocabular(?:y|ies)|flashcards?|collections?|series|sets?|batches?|sheets?|grids?|collages?|panels?)\b"
    leakage = (r"\b(?:the word|written text|printed text|printed letters?|large letters|"
               r"lettering|typography|watermark|logo|caption|checkmarks?|thought bubbles?|"
               r"motion lines|exclamation marks?)\b|(?:^|\s)\d+\.(?=\s)|\bcase\s+\d+\b|\b\d+\s*/\s*\d+\b")
    if not text(prompt) or re.search(banned, prompt, re.I) or re.search(leakage, scene, re.I):
        return fail("MEDIA_IMAGE_PROMPT_HYGIENE")
    if (record.get("labels") or any(o.get("label") for o in record.get("requiredObjects", ()))
            or record["sourceFacts"].get("kind") != "scene"):
        return fail("MEDIA_IMAGE_PROMPT_HYGIENE")
    if (not isinstance(mapping, dict) or mapping.get("workflowRevision") != IMAGE_WORKFLOW_REVISION
            or mapping.get("targetRef") != context["targetRef"]
            or mapping.get("sourceFactsDigest") != _hash(record["sourceFacts"])
            or production.get("semanticTarget") != context["semanticTarget"]):
        return fail("MEDIA_IMAGE_SEMANTIC_BINDING_UNVERIFIED")
    fields = ("usageContext", "confusableWith", "decisiveVisualCues", "counterfactualContrast",
              "semanticSalience", "visualFeasibility", "actorNecessity", "crossSenseConsistency")
    if not all(text(mapping.get(k)) for k in fields):
        return fail("MEDIA_IMAGE_SEMANTIC_BRIEF_INCOMPLETE")
    if mapping["confusableWith"].strip() == production["semanticTarget"].strip():
        return fail("MEDIA_IMAGE_CONTRAST_INVALID")
    people = mapping.get("requiresPeople")
    characters = mapping.get("characterAppearance")
    if type(people) is not bool or not isinstance(characters, list):
        return fail("MEDIA_IMAGE_ACTOR_GATE_INVALID")
    if people:
        if (not 1 <= len(characters) <= 3
                or any(not isinstance(c, dict) or set(c) != {"age", "hair", "clothing"}
                       or any(not text(v) or v.casefold() not in scene.casefold() for v in c.values())
                       for c in characters)
                or len({_hash(c) for c in characters}) != len(characters)
                or (len(characters) == 3 and "tight medium shot" not in scene.casefold())):
            return fail("MEDIA_IMAGE_ACTOR_GATE_INVALID")
        actor = "expressive natural pose, distinct character appearance"
    else:
        if characters or re.search(r"\b(?:people|person|human|man|woman|boy|girl|child|children|adult|hands?|fingers?)\b",
                                   scene, re.I):
            return fail("MEDIA_IMAGE_ACTOR_GATE_INVALID")
        actor = "object-only scene, no people, no hands"
    if not text(scene):
        return fail("MEDIA_IMAGE_SEMANTIC_BRIEF_INCOMPLETE")
    expected = scene + (" " if scene.endswith((".", "!", "?")) else ". ") + IMAGE_STYLE + " " + actor
    if prompt != expected:
        return fail("MEDIA_IMAGE_CANONICAL_PROMPT_MISMATCH")
    output = mapping.get("output")
    if output != IMAGE_OUTPUT or type(output.get("count")) is not int or type(output.get("wordless")) is not bool:
        return fail("MEDIA_IMAGE_OUTPUT_SPECIFICATION_INVALID")
    classification = production.get("classification")
    contextual = None
    if classification == "CONTEXTUAL":
        anchor, masked = production.get("semanticAnchor"), mapping.get("maskedAnchor")
        if (not text(anchor) or "___" in anchor or not text(masked) or masked.count("___") != 1
                or not all(text(mapping.get(k)) for k in
                           ("maskedAnchorAlone", "maskedAnchorWithScene", "contextualAddedValue"))
                or mapping["maskedAnchorAlone"].strip() == mapping["maskedAnchorWithScene"].strip()):
            return fail("MEDIA_IMAGE_CONTEXTUAL_ANCHOR_INCOMPLETE")
        prefix, suffix = masked.split("___")
        if (not anchor.startswith(prefix) or not anchor.endswith(suffix)
                or len(anchor) <= len(prefix) + len(suffix)):
            return fail("MEDIA_IMAGE_MASKED_ANCHOR_MISMATCH")
        occurrence = {"span": [len(prefix), len(anchor) - len(suffix)],
                      "text": anchor[len(prefix):len(anchor) - len(suffix)]}
        if "lexicalEntry" in context:
            occurrence = _masked_lexical_occurrence(anchor, prefix, suffix, context)
            if occurrence is None:
                return fail("MEDIA_IMAGE_MASKED_TARGET_MISMATCH")
        contextual = {"anchor": anchor, "maskedAnchor": masked, "maskedOccurrence": occurrence,
                      "anchorAlone": mapping["maskedAnchorAlone"],
                      "anchorWithScene": mapping["maskedAnchorWithScene"],
                      "addedValue": mapping["contextualAddedValue"]}
    elif classification != "DIRECT" or any(k in mapping for k in
            ("maskedAnchor", "maskedAnchorAlone", "maskedAnchorWithScene", "contextualAddedValue")):
        return fail("MEDIA_IMAGE_CLASSIFICATION_INVALID")
    return [], {
        "reviewBoundary": {
            "workflowRevision": IMAGE_WORKFLOW_REVISION,
            "scope": "PRE_RENDER_KEYED_SEMANTIC_REVIEW",
            "renderedPixels": "NOT_VERIFIED",
            "criteria": {
                "identity": "Check the exact meaning, usage, target and source; no alternate sense substitution.",
                "contrast": "Challenge the closest plausible interpretations, including available canonical competitors.",
                "counterfactual": "Change only the decisive cues while retaining unrelated conditions; the reading must change or weaken.",
                "salience": "Foreground the distinguishing attribute, interaction or result at thumbnail size; remove decorative or competing details.",
                "feasibility": "All essential cues coexist in one coherent static moment, visibly and unobstructed; no invented history, temporal frequency ratios or unsupported causality.",
                "actorGate": "Object-only unless indispensable human action, intention, emotion or interaction; prefer at most two people; justify three and tight framing; vary appearance across distinct available scenes.",
                "crossSense": "Preserve relative distinctions and comparable conditions across available related senses and scenes; explicitly identify absent evidence.",
                "imageability": "DIRECT must distinguish the intended meaning from the scene alone; CONTEXTUAL must add meaningful evidence to its exact anchor; classify NONE instead if misleading or decorative.",
                "contextualAddedValue": "Compare what the exact masked anchor alone establishes against what the physical scene adds; reject no-added-value or literal idiom substitutions.",
                "scene": "Smallest sufficient physical scene; preserve reviewed source facts, figurative meaning and only necessary objects.",
                "prompt": "Visible physical content only, no abstract labels, definitions, POS, answer-bearing text, orchestration or forbidden prompt terms.",
                "artDirection": "Canonical style, clean framing, natural skin, food and animal colors; no decorative effects, text, icons or logos.",
                "output": "One independent wordless square image; no composite, unrelated reference or cropping workaround.",
            },
        },
        "identity": {"context": context, "sourceBinding": record["sourceBinding"],
                     "meaning": production["semanticTarget"], "usageContext": mapping["usageContext"]},
        "contrast": {"confusableWith": mapping["confusableWith"], "decisiveVisualCues": mapping["decisiveVisualCues"]},
        "counterfactual": mapping["counterfactualContrast"],
        "salience": mapping["semanticSalience"],
        "feasibility": mapping["visualFeasibility"],
        "actorGate": {"requiresPeople": people, "necessity": mapping["actorNecessity"],
                      "characterAppearance": characters, "modifier": actor},
        "crossSense": mapping["crossSenseConsistency"],
        "imageability": classification,
        "contextualAddedValue": contextual,
        "scene": {"description": scene, "visibleFacts": record["sourceFacts"],
                  "objects": record["requiredObjects"], "relations": record.get("spatialRelations", [])},
        "prompt": prompt, "artDirection": IMAGE_STYLE, "output": output,
    }


def none_image_claims(selection, context):
    """NONE is a semantic disposition, not an image specification."""
    if (not isinstance(selection, dict)
            or set(selection) != {"classification", "semanticTarget", "targetRef", "workflowRevision", "reason"}
            or selection["classification"] != "NONE"
            or selection["semanticTarget"] != context["semanticTarget"]
            or selection["targetRef"] != context["targetRef"]
            or selection["workflowRevision"] != IMAGE_WORKFLOW_REVISION
            or not isinstance(selection["reason"], str) or not selection["reason"].strip()):
        return None
    return {"identity": context,
            "imageability": {"classification": "NONE", "reason": selection["reason"],
                "reviewCriterion": "No defensible visual added value or nearest competing reading remains misleading; never classify NONE because of rendering failure."}}


def _image_check(record, state) -> None:
    facts = record["sourceFacts"]
    # Free-text scene relations cannot establish the reviewed data-graphic
    # exception. Enforce the source boundary even with older consumer schemas.
    if (record.get("renderingOrigin") == "deterministic_static_png_svg"
            and facts["kind"] not in ("chart_facts", "table", "diagram_facts")):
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


    if "production" in record:
        production = record["production"]
        if facts["kind"] == "scene":
            expected = set(facts["objects"])
            if objects != expected or len(expected) != len(facts["objects"]):
                state.add("MEDIA_SCENE_OBJECT_MISMATCH", record, "requiredObjects")
            source_relations = [(r["subject"], r["relation"], r["object"])
                                for r in facts.get("relations", ())]
            declared = [(r["fromKey"], r["relation"], r["toKey"])
                        for r in record.get("spatialRelations", ())]
            if set(source_relations) != set(declared) or len(set(declared)) != len(declared):
                state.add("MEDIA_SCENE_RELATION_MISMATCH", record, "spatialRelations")
            if (record["sourceBinding"]["binding"] != "knowledge"
                    and production["classification"] == "CONTEXTUAL"
                    and production.get("semanticAnchor") != facts["description"]):
                state.add("MEDIA_SEMANTIC_ANCHOR_MISMATCH", record, "production/semanticAnchor")
        if facts["kind"] == "diagram_facts":
            if objects != {node["key"] for node in facts["nodes"]}:
                state.add("MEDIA_DIAGRAM_NODE_MISMATCH", record, "requiredObjects")
            expected = {(e["fromKey"], e["toKey"], e["label"]) for e in facts["edges"]}
            actual = [(e["fromKey"], e["toKey"], e["relation"])
                      for e in record.get("spatialRelations", ())]
            if set(actual) != expected or len(set(actual)) != len(actual):
                state.add("MEDIA_DIAGRAM_EDGE_MISMATCH", record, "spatialRelations")
        if len(known_labels) != len(record.get("labels", ())):
            state.add("MEDIA_LABEL_DUPLICATE", record, "labels")
        if "factBindings" in production:
            from .contracts import value_at, MISSING
            bound = {}
            for binding in production["factBindings"]:
                key, path = binding["key"], binding["path"]
                value = value_at(facts, path)
                if key in bound or key not in objects | known_labels or value is MISSING:
                    state.add("MEDIA_VISUAL_FACT_BINDING_INVALID", record, "production/factBindings")
                else:
                    bound[key] = value
            if not objects | known_labels <= set(bound):
                state.add("MEDIA_VISUAL_FACT_BINDING_INCOMPLETE", record, "production/factBindings")
            for label in record.get("labels", ()):
                value = bound.get(label["key"], MISSING)
                if not isinstance(value, (str, int, float)) or str(value) != label["text"]:
                    state.add("MEDIA_VISUAL_LABEL_FACT_MISMATCH", record, "labels")
            if facts["kind"] == "diagram_facts":
                for node in facts["nodes"]:
                    if bound.get(node["key"]) != node["label"]:
                        state.add("MEDIA_DIAGRAM_LABEL_MISMATCH", record, "production/factBindings")
            for region in record.get("answerRegions", ()):
                value = bound.get(region["key"], MISSING)
                if (not isinstance(value, (str, int, float))
                        or str(value) != region["expectedValue"]):
                    state.add("MEDIA_VISUAL_ANSWER_FACT_MISMATCH", record, "answerRegions")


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
