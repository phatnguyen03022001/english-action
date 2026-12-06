"""Offline, opt-in validation for consumer-owned DATA-03/04 content contracts.

This is a contract/consistency checker, not an author, scorer, or publisher.
Caller-supplied canonical records and authority proofs are explicit inputs.
"""
from __future__ import annotations

from collections import defaultdict, deque
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from .exam_authority import ExamProfileAuthority, index_exam_authorities
from .foundation_authority import FoundationAuthority, check_foundation, index_foundation_authorities

SCHEMAS = {
    "core": ("core", "core-v1.schema.json", "urn:english-content:core:v1"),
    "assessment": ("assessment", "assessment-v1.schema.json", "urn:english-content:assessment:v1"),
    "exam": ("exam", "exam-v1.schema.json", "urn:english-content:exam:v1"),
    "media": ("media", "media-v1.schema.json", "urn:english-content:media:v1"),
}
KINDS = {
    "stimulus": "core", "foundation_item": "core", "exam_item": "core",
    "answer_spec": "assessment", "assessment_metadata": "assessment",
    "exam_version": "exam", "task_profile": "exam", "blueprint": "exam",
    "exam_form": "exam", "audio_source": "media", "image_source": "media",
}
_LEXICAL_PREFIXES = {"lex", "sns", "frm", "fam", "mrf", "ety", "top",
                     "mwe", "con", "col", "eqv", "rel", "evd", "src", "rev", "dec"}
_MAX_RECORDS = 10000
_MAX_EDGES = 100000


def _resolve_pointer(schema: dict, pointer: str) -> None:
    """Reject dangling local JSON pointers before validation (never retrieve remote)."""
    if not pointer:
        return
    if not pointer.startswith("/"):
        raise ValueError("Only JSON-pointer schema fragments are supported")
    node: Any = schema
    for component in pointer[1:].split("/"):
        token = component.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            raise ValueError("Unresolved local schema reference")


class WholeAppSchemas:
    """Immutable registry of four approved local contracts, with no retrieval callback."""

    def __init__(self, root: str | Path) -> None:
        root_path = Path(root).resolve(strict=True)
        self.root_path = root_path
        definitions: dict[str, dict] = {}
        for area, (folder, filename, identifier) in SCHEMAS.items():
            path = root_path / folder / filename
            if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root_path):
                raise ValueError("Schema path escapes supplied directory")
            schema = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(schema, dict) or schema.get("$id") != identifier:
                raise ValueError("Missing, conflicting or unsupported schema identity")
            Draft202012Validator.check_schema(schema)
            definitions[area] = schema

        ids = {schema["$id"]: schema for schema in definitions.values()}

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("$ref", "$dynamicRef"):
                        if not isinstance(value, str) or "#" not in value:
                            raise ValueError("Unsupported offline schema reference")
                        name, fragment = value.split("#", 1)
                        target = ids.get(name) if name else current
                        if target is None:
                            raise ValueError("Unknown or remote schema reference")
                        _resolve_pointer(target, fragment)
                    else:
                        walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        for current in definitions.values():
            walk(current)
        registry = Registry().with_resources(
            [(s["$id"], Resource.from_contents(s)) for s in definitions.values()])
        self.validators = {
            area: Draft202012Validator(schema, registry=registry)
            for area, schema in definitions.items()
        }

    def consumer_metadata_errors(self, metadata: dict) -> list:
        definition = self.validators["core"].schema["$defs"].get("foundationConsumerMetadata")
        if definition is None:
            raise ValueError("CURRICULUM_CONSUMER_SCHEMA_REQUIRED")
        return list(self.validators["core"].evolve(schema=definition).iter_errors(metadata))

    def errors(self, record: dict) -> list:
        validator = self.validators[KINDS[record["kind"]]]
        return sorted(validator.iter_errors(record),
                      key=lambda e: ("/".join(map(str, e.absolute_path)), e.validator or ""))


def _key(record: dict) -> tuple | None:
    kind = record.get("kind")
    if kind in ("stimulus", "foundation_item", "exam_item", "answer_spec"):
        return (kind, record.get("id"), record.get("revision"))
    if kind == "blueprint":
        return (kind, record.get("compositionKey"), record.get("revision"))
    if kind == "exam_form":
        return (kind, record.get("formKey"), record.get("revision"))
    if kind == "exam_version":
        return (kind, *_version(record))
    if kind == "task_profile":
        return (kind, *_version(record.get("examVersion", {})),
                _product_key(record.get("profileRef", {})))
    identifier = record.get("_id")
    if isinstance(identifier, str) and identifier.partition("_")[0] in _LEXICAL_PREFIXES:
        return (identifier.partition("_")[0], identifier, record.get("revision"))
    return None


def _response_matches(actual: dict, declared: dict) -> bool:
    return all(actual.get(key) == value for key, value in declared.items())


def _source_bindings_match(item: dict, answer: dict) -> bool:
    """Compare ordered bindings, not the embedded source payload."""
    sources = item.get("sources")
    bindings = answer.get("sourceBindings")
    if (not isinstance(sources, list) or not isinstance(bindings, list)
            or not sources or len(sources) != len(bindings)):
        return False
    for source, binding in zip(sources, bindings):
        if not isinstance(source, dict):
            return False
        if source.get("binding") == "shared":
            # Both contracts use the same exact canonical reference shape.
            if source != binding:
                return False
        elif source.get("binding") == "embedded":
            # Canonical records can also be supplied by the caller.
            if (source.keys() != {"binding", "content", "provenance"}
                    or not isinstance(source["content"], dict)
                    or not isinstance(source["provenance"], dict)
                    or binding != {"binding": "embedded", "itemRevision": item["revision"]}):
                return False
        else:
            return False
    return True


def _product_key(ref: dict) -> tuple:
    return tuple(ref.get(k) for k in ("owner", "sourcePath", "sourceCommit", "locator"))


def _version(record: dict) -> tuple:
    return (record.get("family"), record.get("formatVariant"), record.get("versionTag"))


def _label(record: dict) -> str:
    return str(record.get("id") or record.get("compositionKey") or
               record.get("formKey") or record.get("_id") or record.get("kind", ""))


def _iter_product_refs(node: Any):
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if current.get("owner") == "english" and all(
                    k in current for k in ("sourcePath", "sourceCommit", "locator")):
                yield _product_key(current)
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _diagnostic(status: str, code: str, entity: str, path: str) -> dict:
    prefix = code.split("_", 1)[0]
    stages = {"SCHEMA": "structural", "REFERENCE": "referential",
              "CANDIDATE": "referential", "IDENTITY": "identity",
              "DEPENDENCY": "dependency", "SUPERSESSION": "lifecycle",
              "ANSWER": "assessment", "ASSESSMENT": "assessment",
              "ACOUSTIC": "assessment", "SPEECH": "assessment",
              "EXAM": "exam", "BLUEPRINT": "exam", "FORM": "exam",
              "MEDIA": "media", "EVIDENCE": "eligibility",
              "PRODUCT": "authority", "POLICY": "authority"}
    required = {
        "REFERENCE_MISSING": "existing canonical target at exact revision",
        "REFERENCE_REVISION": "exact canonical revision",
        "EVIDENCE_UNVERIFIED": "independently verified content and rights evidence",
        "PRODUCT_AUTHORITY_UNVERIFIED": "verified product source commit and locator",
        "PRODUCT_RECIPE_AUTHORITY_UNVERIFIED": "verified recipe catalog at the objective source commit",
        "PRODUCT_RECIPE_AUTHORITY_CONFLICT": "consistent version-bound recipe contracts",
        "PRODUCT_OBJECTIVE_AUTHORITY_UNVERIFIED": "verified objective source commit and locator",
        "PRODUCT_OBJECTIVE_OPERATION_UNVERIFIED": "verified objective applicability for the selected recipe branch",
        "EXAM_VERSION_UNRESOLVED": "authoritative ExamVersion",
        "PRODUCT_EXAM_AUTHORITY_UNVERIFIED": "independently verified exact ExamVersion and TaskProfile applicability",
        "BLUEPRINT_POLICY_UNVERIFIED": "independently verified exact-version Blueprint",
        "BLUEPRINT_GROUP_RULE_UNRESOLVED": "machine-verifiable scoped composition rule",
        "MEDIA_NOT_GENERATED": "authorized generated asset and output QA",
        "MEDIA_SOURCE_UNVERIFIED": "exact supported source content and provenance",
        "STRUCTURED_SOURCE_UNVERIFIED": "schema-valid exact canonical source content",
        "MEDIA_TRANSCRIPT_UNVERIFIED": "unambiguous speaker labels",
        "POLICY_UNVERIFIED": "authoritative applicable policy",
    }.get(code, "")
    return {"status": status, "stage": stages.get(prefix, "semantic"),
            "code": code, "entity": entity, "path": path, "required": required,
            "message": code.replace("_", " ").lower()[:160]}


class _Validation:
    def __init__(self, records: list[dict], external: list[dict], *,
                 candidate_records: tuple[dict, ...], batch_id: str | None,
                 trusted_product_refs: set[tuple], trusted_evidence: set[str],
                 trusted_foundation_authorities: tuple[FoundationAuthority, ...],
                 trusted_exam_authorities: tuple[ExamProfileAuthority, ...],
                 limit: int, require_eligibility: bool, schemas: WholeAppSchemas) -> None:
        self.records = records
        self.external = external
        self.schemas = schemas
        # Media preparation records have no persisted ID. Batch-local graph nodes
        # let source/owner invalidation reach media uses without inventing one.
        self.media_keys = {id(r): (r["kind"], n) for n, r in enumerate(records)
                           if r["kind"] in ("audio_source", "image_source")}
        self.index: dict[tuple, dict] = {}
        self.by_id: dict[str, set[tuple]] = defaultdict(set)
        self.parents: dict[tuple, set[tuple]] = defaultdict(set)
        self.cycle_edges: dict[tuple, set[tuple]] = defaultdict(set)
        self.status = "PASS"
        self.issues: list[dict] = []
        self.dropped = 0
        self.affected: set[str] = set()
        self.affected_keys: set[tuple] = set()
        self.limit = limit
        self.edges = 0
        self.candidates = {c.get("candidateId"): c for c in candidate_records
                           if isinstance(c, dict) and isinstance(c.get("candidateId"), str)}
        self.batch_id = batch_id
        self.product_refs = trusted_product_refs
        self.foundation_authorities = index_foundation_authorities(trusted_foundation_authorities)
        self.exam_authorities = index_exam_authorities(trusted_exam_authorities)
        self.external_keys = {_key(record) for record in external}
        self.checked_core_sources: dict[tuple, bool] = {}
        self.evidence = trusted_evidence
        self.eligibility = require_eligibility

    def record_key(self, record: dict) -> tuple | None:
        return _key(record) or self.media_keys.get(id(record))

    def add(self, code: str, record: dict, path: str, *, blocked: bool = False) -> None:
        # Diagnostic capacity must never limit correctness or invalidation.
        if blocked:
            if self.status == "PASS":
                self.status = "BLOCKED"
        else:
            self.status = "FAIL"
            self.affected.add(_label(record))
            key = self.record_key(record)
            if key is not None:
                self.affected_keys.add(key)
        if len(self.issues) >= self.limit:
            self.dropped += 1
            return
        self.issues.append(_diagnostic("BLOCKED" if blocked else "FAIL",
                                        code, _label(record), path))

    def make_index(self) -> None:
        for i, record in enumerate([*self.external, *self.records]):
            key = _key(record)
            if key is None:
                continue
            if key in self.index:
                self.add("IDENTITY_CONFLICT", record, f"records/{i}")
            else:
                self.index[key] = record
                if len(key) > 1 and isinstance(key[1], str):
                    self.by_id[key[1]].add(key)
        # Batch-local media nodes are dependencies, not canonical identities.
        self.index.update((self.media_keys[id(r)], r) for r in self.records
                          if id(r) in self.media_keys)

    def check_external_core_source(self, key: tuple, target: dict) -> bool:
        """Validate the structured facts of consumed canonical owners once.

        Other canonical domains retain their existing trust boundary. In
        particular, F01 owns the non-structured embedded binding checks.
        """
        if key in self.checked_core_sources:
            return self.checked_core_sources[key]
        from .whole_app_semantics import check_core_structured, core_structured_contents
        if key[0] != "stimulus" and not any(core_structured_contents(target)):
            return True
        try:
            errors = self.schemas.errors(target)
        except Exception:
            errors = [None]
        valid = not errors
        self.checked_core_sources[key] = valid
        if not valid:
            self.add("STRUCTURED_SOURCE_UNVERIFIED", target,
                     "content" if key[0] == "stimulus" else "sources", blocked=True)
        else:
            check_core_structured(target, self)
        return valid

    def link(self, owner: dict, reference: dict, path: str, *, record_edge: bool = True,
             cycle_edge: bool = False) -> dict | None:
        if reference.get("scope") == "candidate":
            candidate = self.candidates.get(reference.get("id"))
            if self.batch_id is None or candidate is None or candidate.get("batchId") != self.batch_id:
                self.add("CANDIDATE_SCOPE_INVALID", owner, path)
                return None
            if candidate.get("targetKind") != reference.get("targetKind"):
                self.add("REFERENCE_TYPE", owner, path)
            return candidate
        target_kind = reference.get("targetKind")
        key = (target_kind, reference.get("id"), reference.get("revision"))
        target = self.index.get(key)
        if target is None:
            possible = self.by_id.get(reference.get("id"), set())
            if any(k[0] == target_kind for k in possible):
                self.add("REFERENCE_REVISION", owner, path)
            elif possible:
                self.add("REFERENCE_TYPE", owner, path)
            else:
                self.add("REFERENCE_MISSING", owner, path)
            return None
        if (key in self.external_keys and target_kind in ("stimulus", "foundation_item", "exam_item")
                and not self.check_external_core_source(key, target)):
            return None
        if target.get("lifecycle", {}).get("state") in ("withdrawn", "superseded") or (
                target.get("lifecycleStatus") in ("retired", "withdrawn")):
            self.add("DEPENDENCY_WITHDRAWN", owner, path)
        if record_edge:
            parent = self.record_key(owner)
            if parent is not None:
                self.parents[key].add(parent)
                if cycle_edge:
                    self.cycle_edges[parent].add(key)
                self.edges += 1
        return target

    def visit_record(self, record: dict) -> None:
        kind = record["kind"]
        for n, reference in enumerate(record.get("dependencies", ())):
            if "scope" in reference:
                self.link(record, reference, f"dependencies/{n}", cycle_edge=True)
        if kind == "foundation_item" and "knowledgeBindings" in record:
            from .spawn import _hash
            seen = set()
            for n, binding in enumerate(record["knowledgeBindings"]):
                ref = binding["ref"]
                path = f"knowledgeBindings/{n}"
                if (ref["targetKind"] not in _LEXICAL_PREFIXES or ref["id"] in seen
                        or ref not in record.get("dependencies", [])):
                    self.add("DEPENDENCY_KNOWLEDGE_BINDING", record, path)
                seen.add(ref["id"])
                target = self.link(record, ref, path, record_edge=False)
                if target is not None and (_hash(target) != binding["recordDigest"]
                                           or target.get("lifecycleStatus") != "active"):
                    self.add("DEPENDENCY_KNOWLEDGE_STALE", record, path)
        if kind in ("foundation_item", "exam_item"):
            answer = self.link(record, {"scope": "canonical", "targetKind": "answer_spec",
                                        **record["answerSpecRef"]}, "answerSpecRef")
            if answer is not None:
                if answer.get("itemRef") != {
                        "scope": "canonical", "targetKind": kind,
                        "id": record["id"], "revision": record["revision"]}:
                    self.add("ANSWER_ITEM_BINDING", record, "answerSpecRef")
                elif _key(answer) in self.external_keys:
                    # Active AnswerSpecs check these bindings on their own visit.
                    # Canonical AnswerSpecs are resolved but not visited.
                    if not _response_matches(record.get("response", {}), answer.get("response", {})):
                        self.add("ANSWER_RESPONSE_MISMATCH", record, "response")
                    elif record.get("response", {}).get("interactionKind") == "short_text":
                        from .whole_app_semantics import check_bounded_word_count
                        check_bounded_word_count(answer, self, record, owner=record)
                    if not _source_bindings_match(record, answer):
                        self.add("ANSWER_SOURCE_MISMATCH", record, "sources")
            for n, source in enumerate(record.get("sources", ())):
                if source["binding"] == "shared":
                    self.link(record, source["ref"], f"sources/{n}/ref", cycle_edge=True)
            if kind == "foundation_item":
                check_foundation(record, self)
        elif kind == "answer_spec":
            item = self.link(record, record["itemRef"], "itemRef", record_edge=False)
            if item is not None:
                if item.get("answerSpecRef") != {"id": record["id"], "revision": record["revision"]}:
                    self.add("ANSWER_ITEM_BINDING", record, "itemRef")
                if not _response_matches(item.get("response", {}), record.get("response", {})):
                    self.add("ANSWER_RESPONSE_MISMATCH", record, "response")
                if not _source_bindings_match(item, record):
                    self.add("ANSWER_SOURCE_MISMATCH", record, "sourceBindings")
            for n, source in enumerate(record.get("sourceBindings", ())):
                if source["binding"] == "shared":
                    self.link(record, source["ref"], f"sourceBindings/{n}")
        elif kind == "assessment_metadata":
            self.link(record, record["itemRef"], "itemRef")
            answer = self.link(record, {"scope": "canonical", "targetKind": "answer_spec",
                                        **record["answerSpecRef"]}, "answerSpecRef")
            if answer is not None:
                if answer.get("itemRef") != record["itemRef"]:
                    self.add("ASSESSMENT_ITEM_BINDING", record, "itemRef")
                if not _response_matches(answer.get("response", {}), record.get("response", {})):
                    self.add("ASSESSMENT_RESPONSE_MISMATCH", record, "response")
        elif kind == "audio_source":
            from .whole_app_semantics import check_audio_source
            source = self.resolve_media_source(record)
            if source is not None:
                check_audio_source(record, source["content"], self)
        elif kind == "image_source":
            source = self.resolve_media_source(record)
            if (source is not None and record["sourceBinding"]["binding"] != "knowledge"
                    and record["sourceFacts"] != source["content"]):
                self.add("MEDIA_SOURCE_MISMATCH", record, "sourceBinding")

    def resolve_media_source(self, record: dict) -> dict | None:
        """Resolve exact source facts and provenance, not just a binding declaration."""
        binding = record["sourceBinding"]
        if binding["binding"] == "knowledge":
            return self.resolve_knowledge_media(record)
        shared = binding["binding"] == "shared"
        field = "ref" if shared else "itemRef"
        reference = binding[field]
        key = (reference["targetKind"], reference["id"], reference["revision"])
        # External canonical inputs are caller-verified but may be incomplete.
        # Check shape before link reads their lifecycle; keep link's established
        # missing/type/revision diagnostics and dependency handling.
        if key in self.external_keys:
            try:
                errors = self.schemas.errors(self.index[key])
            except Exception:
                errors = [None]
            if errors:
                self.add("MEDIA_SOURCE_UNVERIFIED", record, "sourceBinding", blocked=True)
                return None
        owner = self.link(record, reference, f"sourceBinding/{field}")
        if owner is None:
            return None
        if "production" in record:
            for n, dependency in enumerate(owner.get("dependencies", ())):
                if dependency.get("scope") != "canonical":
                    self.add("MEDIA_DEPENDENCY_UNVERIFIED", record, "sourceBinding/dependencies", blocked=True)
                else:
                    self.link(record, dependency, f"sourceBinding/dependencies/{n}")
        if shared:
            source = owner
        else:
            sources = owner.get("sources", ())
            index = binding["sourceIndex"]
            if not isinstance(index, int) or not 0 <= index < len(sources):
                self.add("MEDIA_SOURCE_MISMATCH", record, "sourceBinding/sourceIndex")
                return None
            source = sources[index]
            if source.get("binding") != "embedded":
                self.add("MEDIA_SOURCE_MISMATCH", record, "sourceBinding/sourceIndex")
                return None
        if not source.get("content") or not source.get("provenance"):
            self.add("MEDIA_SOURCE_UNVERIFIED", record, "sourceBinding", blocked=True)
            return None
        return source

    def resolve_knowledge_media(self, record: dict) -> dict | None:
        """Resolve exact V2 form/sense/example and owning lexical entry revisions."""
        from .contracts import SchemaDirectory
        binding = record["sourceBinding"]
        source = self.link(record, binding["ref"], "sourceBinding/ref")
        entry = self.link(record, binding["entryRef"], "sourceBinding/entryRef")
        if source is None or entry is None:
            return None
        try:
            if not hasattr(self, "lexical_schemas"):
                self.lexical_schemas = SchemaDirectory(self.schemas.root_path)
            valid = not self.lexical_schemas.validate([source, entry])
        except (ValueError, OSError, KeyError):
            valid = False
        if not valid:
            self.add("MEDIA_KNOWLEDGE_SOURCE_UNVERIFIED", record, "sourceBinding", blocked=True)
            return None
        if (source["entryId"] != entry["_id"]
                or source["lifecycleStatus"] != "active" or entry["lifecycleStatus"] != "active"):
            self.add("MEDIA_KNOWLEDGE_SOURCE_MISMATCH", record, "sourceBinding")
            return None
        index = binding.get("exampleIndex")
        example = None
        if index is not None:
            examples = source.get("examples", ())
            if not 0 <= index < len(examples):
                self.add("MEDIA_KNOWLEDGE_EXAMPLE_MISSING", record, "sourceBinding/exampleIndex")
                return None
            example = examples[index]
        if record["kind"] == "audio_source":
            if binding["ref"]["targetKind"] == "frm":
                text = source["form"]
                pronunciation = {"text": text, "expectedPronunciation": source.get("ipa")}
                if "stress" in source:
                    pronunciation["stressPattern"] = source["stress"]
                if not source.get("ipa") or not source.get("pronunciationVariety"):
                    self.add("MEDIA_PRONUNCIATION_UNVERIFIED", record, "sourceBinding", blocked=True)
                elif (record.get("pronunciation") != [pronunciation]
                      or any(s.get("accent") != source["pronunciationVariety"] for s in record["speakers"])):
                    self.add("MEDIA_PRONUNCIATION_MISMATCH", record, "pronunciation")
            elif example is not None:
                text = example["english"]
            else:
                self.add("MEDIA_KNOWLEDGE_EXAMPLE_REQUIRED", record, "sourceBinding")
                return None
            if any(s["locale"].split("-")[0] != entry["language"].split("-")[0]
                   for s in record["speakers"]):
                self.add("MEDIA_LANGUAGE_MISMATCH", record, "speakers")
            return {"content": {"kind": "text", "text": text}}
        # A lexical sense is not itself a set of visible facts. Bind its exact
        # meaning and, for contextual use, the selected revision-bound example;
        # visual semantic fidelity remains an independent actual-output gate.
        production = record["production"]
        if (production["semanticTarget"] != source["definition"]
                or record["sourceFacts"]["kind"] != "scene"
                or record["renderingOrigin"] != "ai_pre_generated"):
            self.add("MEDIA_SENSE_TARGET_MISMATCH", record, "production")
        if production["classification"] == "CONTEXTUAL" and (
                example is None or production.get("semanticAnchor") != example["english"]):
            self.add("MEDIA_SEMANTIC_ANCHOR_MISMATCH", record, "production/semanticAnchor")
        return None

    def exam_edge(self, owner: dict, target: dict) -> None:
        """Register an exact non-ID Exam dependency without inventing persisted IDs."""
        parent, child = _key(owner), _key(target)
        if parent is not None and child is not None and parent not in self.parents[child]:
            self.parents[child].add(parent)
            self.edges += 1

    def exam_version(self, record: dict) -> dict | None:
        binding = record["examVersion"]
        version = self.exam_versions.get(_version(binding))
        if version is None:
            self.add("EXAM_VERSION_UNRESOLVED", record, "examVersion", blocked=True)
            return None
        self.exam_edge(record, version)
        if _product_key(version["formatRef"]) != _product_key(binding["formatRef"]):
            self.add("EXAM_FORMAT_BINDING", record, "examVersion/formatRef")
        return version

    def check_exam_profile(self, profile: dict) -> None:
        key = _key(profile)
        if key in self.checked_exam_profiles:
            return
        self.checked_exam_profiles.add(key)
        version = self.exam_version(profile)
        if version is not None:
            membership = self.exam_memberships[_version(version)]
            if membership.get(_product_key(profile["profileRef"])) != profile["section"]:
                self.add("EXAM_PROFILE_MEMBERSHIP_MISMATCH", profile, "profileRef")
        binding = profile["examVersion"]
        authority_key = (_version(binding), _product_key(binding["formatRef"]),
                         _product_key(profile["profileRef"]))
        authority = self.exam_authorities.get(authority_key)
        if authority is None:
            if authority_key in self.exam_authorities or key not in self.external_keys:
                self.add("PRODUCT_EXAM_AUTHORITY_UNVERIFIED", profile, "profileRef", blocked=True)
            return
        if authority.section != profile["section"]:
            self.add("EXAM_AUTHORITY_SECTION_MISMATCH", profile, "section")
        interaction = profile["interaction"]
        if (interaction["interactionKind"], interaction["variant"]) not in authority.operations:
            self.add("EXAM_AUTHORITY_RESPONSE_MISMATCH", profile, "interaction")
        if (authority.grouping_mode is not None
                and profile.get("grouping", {}).get("mode") != authority.grouping_mode):
            self.add("EXAM_AUTHORITY_GROUP_MISMATCH", profile, "grouping")
        if profile.get("assessmentPolicyRef") is not None:
            if not authority.policies:
                self.add("EXAM_PROFILE_POLICY_UNRESOLVED", profile, "assessmentPolicyRef", blocked=True)
            elif _product_key(profile["assessmentPolicyRef"]) not in authority.policies:
                self.add("EXAM_PROFILE_POLICY_MISMATCH", profile, "assessmentPolicyRef")

    def check_exam_policy(self, owner: dict, policy: dict, profile: dict | None, path: str) -> None:
        expected = profile.get("assessmentPolicyRef") if profile else None
        if expected is None:
            self.add("EXAM_PROFILE_POLICY_UNRESOLVED", owner, path, blocked=True)
        elif _product_key(policy) != _product_key(expected):
            self.add("EXAM_PROFILE_POLICY_MISMATCH", owner, path)

    def resolve_exam_profile(self, item: dict, owner: dict) -> dict | None:
        reference = _product_key(item["taskProfileRef"])
        format_ref = _product_key(item["formatRef"])
        matches = self.exam_profiles.get(reference, ())
        if not matches:
            versions = self.exam_formats.get((item["examFamily"], format_ref), ())
            # A declared version inventory can demonstrate an incompatible locator.
            # If the applicable profile record itself is unavailable, stay unresolved.
            known = any(reference in self.exam_memberships[_version(v)] for v in versions)
            self.add("EXAM_PROFILE_REFERENCE_MISMATCH" if versions and not known
                     else "EXAM_PROFILE_UNRESOLVED", owner, "taskProfileRef",
                     blocked=not versions or known)
            return None
        versions = self.exam_formats.get((item["examFamily"], format_ref), ())
        known = any(reference in self.exam_memberships[_version(v)] for v in versions)
        family = [p for p in matches if p["examVersion"]["family"] == item["examFamily"]]
        if not family:
            self.add("EXAM_PROFILE_UNRESOLVED" if known else "EXAM_PROFILE_FAMILY_MISMATCH",
                     owner, "taskProfileRef" if known else "examFamily", blocked=known)
            return None
        applicable = [p for p in family
                      if _product_key(p["examVersion"]["formatRef"]) == format_ref]
        if not applicable:
            self.add("EXAM_PROFILE_UNRESOLVED" if known else "EXAM_PROFILE_FORMAT_MISMATCH",
                     owner, "taskProfileRef" if known else "formatRef", blocked=known)
            return None
        if len(applicable) != 1:
            self.add("EXAM_PROFILE_AMBIGUOUS", owner, "taskProfileRef", blocked=True)
            return None
        profile = applicable[0]
        self.exam_edge(owner, profile)
        self.check_exam_profile(profile)
        if item.get("section") is not None and item["section"] != profile["section"]:
            self.add("EXAM_PROFILE_SECTION_MISMATCH", owner, "section")
        declared = profile["interaction"]
        actual = item["response"]
        if (any(actual.get(k) != declared[k] for k in ("interactionKind", "variant"))
                or any(actual.get("constraints", {}).get(k) != value
                       for k, value in declared.get("constraints", {}).items())):
            self.add("EXAM_PROFILE_RESPONSE_MISMATCH", owner, "response")
        grouping = profile.get("grouping", {})
        group = item.get("group")
        if grouping.get("mode") in ("shared_stimulus", "ordered_group") and group is None:
            self.add("EXAM_PROFILE_GROUP_MISMATCH", owner, "group")
        if grouping.get("mode") == "shared_stimulus" and not any(
                source.get("binding") == "shared" for source in item.get("sources", ())):
            self.add("EXAM_PROFILE_GROUP_MISMATCH", owner, "sources")
        if group is not None and (group["position"] > grouping.get("maximumItems", group["position"])
                or grouping.get("mode") == "individual" and group["position"] != 1):
            self.add("EXAM_PROFILE_GROUP_MISMATCH", owner, "group/position")
        policy = item.get("assessmentPolicyRef")
        if policy is not None:
            self.check_exam_policy(owner, policy, profile, "assessmentPolicyRef")
        return profile

    def check_blueprint(self, blueprint: dict) -> None:
        version = self.exam_version(blueprint)
        if version is None:
            return
        if (blueprint["completeness"] == "evidence_backed"
                and _key(blueprint) not in self.external_keys):
            self.add("BLUEPRINT_POLICY_UNVERIFIED", blueprint, "ruleRefs", blocked=True)
        membership = self.exam_memberships[_version(version)]
        for n, section in enumerate(blueprint.get("sections", ())):
            for ref in section.get("taskProfileRefs", ()):
                key = _product_key(ref)
                if membership.get(key) != section["section"]:
                    self.add("BLUEPRINT_PROFILE_MISMATCH", blueprint, f"sections/{n}")
                profile = self.index.get(("task_profile", *_version(version), key))
                if profile is not None:
                    self.exam_edge(blueprint, profile)
                    self.check_exam_profile(profile)
            count = section.get("count")
            if count and count["minimum"] > count["maximum"]:
                self.add("BLUEPRINT_COUNT_INVALID", blueprint, f"sections/{n}/count")
        version_order = [s["key"] for s in sorted(version.get("sections", ()),
                                                 key=lambda s: s["position"])]
        actual_order = [s["section"] for s in sorted(blueprint.get("sections", ()),
                                                    key=lambda s: s["position"])]
        if actual_order != [name for name in version_order if name in actual_order]:
            self.add("BLUEPRINT_SECTION_ORDER_MISMATCH", blueprint, "sections")

    def check_form(self, record: dict) -> None:
        ref = record["blueprintRef"]
        blueprint = self.index.get(("blueprint", ref["compositionKey"], ref["revision"]))
        if blueprint is None:
            if any(k[0] == "blueprint" and k[1] == ref["compositionKey"] for k in self.index):
                self.add("BLUEPRINT_REVISION", record, "blueprintRef")
            else:
                self.add("BLUEPRINT_MISSING", record, "blueprintRef")
        else:
            self.exam_edge(record, blueprint)
            if _key(blueprint) in self.external_keys:
                self.check_blueprint(blueprint)
            if (blueprint["completeness"] == "evidence_backed"
                    and _key(blueprint) not in self.external_keys):
                self.add("BLUEPRINT_POLICY_UNVERIFIED", record, "blueprintRef", blocked=True)
            if (_version(blueprint["examVersion"]) != _version(record["examVersion"])
                    or _product_key(blueprint["examVersion"]["formatRef"]) !=
                    _product_key(record["examVersion"]["formatRef"])):
                self.add("EXAM_VERSION_MISMATCH", record, "examVersion")

        b_sections = {s["section"]: s for s in blueprint.get("sections", ())} if blueprint else {}
        seen_items = set()
        applicable_policies = set()
        unresolved_policies = False
        for si, section in enumerate(record.get("sections", ())):
            section_path = f"sections/{si}"
            name = section["section"]
            if blueprint is not None and name not in b_sections:
                self.add("FORM_SECTION_MISMATCH", record, section_path)
            group_keys = set()
            for gi, group in enumerate(section.get("groups", ())):
                path = f"{section_path}/groups/{gi}"
                group_key = group["groupKey"]
                if group_key in group_keys:
                    self.add("FORM_DUPLICATE_GROUP", record, path)
                group_keys.add(group_key)
                group_refs = group.get("sharedStimulusRefs", ())
                shared = {(r["id"], r["revision"]) for r in group_refs}
                if len(shared) != len(group_refs):
                    self.add("FORM_SHARED_STIMULUS_MISMATCH", record, path)
                for reference in group_refs:
                    self.link(record, reference, f"{path}/sharedStimulusRefs")
                checked_profiles = set()
                for pi, placement in enumerate(group.get("items", ()), 1):
                    item_path = f"{path}/items/{pi - 1}"
                    item_ref = placement["itemRef"]
                    if item_ref["id"] in seen_items:
                        self.add("FORM_DUPLICATE_ITEM", record, item_path)
                    seen_items.add(item_ref["id"])
                    item = self.link(record, item_ref, f"{item_path}/itemRef")
                    answer = self.link(record, {"scope": "canonical", "targetKind": "answer_spec",
                                                **placement["answerSpecRef"]},
                                       f"{item_path}/answerSpecRef")
                    placement_refs = placement.get("sharedStimulusRefs", ())
                    placed = {(r["id"], r["revision"]) for r in placement_refs}
                    for reference in placement_refs:
                        self.link(record, reference, f"{item_path}/sharedStimulusRefs")
                    if item is None:
                        continue
                    if item.get("answerSpecRef") != placement["answerSpecRef"]:
                        self.add("FORM_ANSWER_BINDING", record, item_path)
                    if item.get("examFamily") != record["examVersion"]["family"]:
                        self.add("FORM_ITEM_FAMILY", record, item_path)
                    if _product_key(item.get("formatRef", {})) != _product_key(record["examVersion"]["formatRef"]):
                        self.add("FORM_ITEM_FORMAT", record, item_path)
                    if answer and answer.get("itemRef") != item_ref:
                        self.add("FORM_ANSWER_BINDING", record, item_path)
                    profile = self.resolved_exam_items.get(_key(item))
                    if _key(item) not in self.resolved_exam_items:
                        # External canonical Items may be placed in a new Form.
                        profile = self.resolve_exam_profile(item, record)
                    item_section = item.get("section")
                    if item_section is not None and item_section != name:
                        self.add("FORM_ITEM_SECTION_MISMATCH", record, item_path)
                    if profile is not None:
                        if _version(profile["examVersion"]) != _version(record["examVersion"]):
                            self.add("FORM_ITEM_VERSION_MISMATCH", record, item_path)
                        if profile["section"] != name:
                            self.add("FORM_ITEM_SECTION_MISMATCH", record, item_path)
                        if (name in b_sections and _product_key(profile["profileRef"]) not in
                                {_product_key(r) for r in b_sections[name].get("taskProfileRefs", ())}):
                            self.add("FORM_PROFILE_MISMATCH", record, item_path)
                    if profile and profile.get("assessmentPolicyRef"):
                        applicable_policies.add(_product_key(profile["assessmentPolicyRef"]))
                    else:
                        unresolved_policies = True
                    grouping = profile.get("grouping", {}) if profile else {}
                    group_binding = item.get("group")
                    if group_binding is not None:
                        if group_binding["key"] != group_key:
                            self.add("FORM_GROUP_KEY_MISMATCH", record, item_path)
                        if group_binding["position"] != pi:
                            self.add("FORM_ITEM_POSITION_MISMATCH", record, item_path)
                    elif len(group["items"]) > 1 or grouping.get("mode") in ("shared_stimulus", "ordered_group"):
                        self.add("FORM_GROUP_KEY_MISMATCH", record, item_path)
                    actual = {(source["ref"]["id"], source["ref"]["revision"])
                              for source in item.get("sources", ()) if source["binding"] == "shared"}
                    if (not shared <= placed or not placed <= actual
                            or len(placed) != len(placement_refs)
                            or grouping.get("mode") == "shared_stimulus" and not shared):
                        self.add("FORM_SHARED_STIMULUS_MISMATCH", record, item_path)
                    if profile is not None and _key(profile) not in checked_profiles:
                        checked_profiles.add(_key(profile))
                        count = len(group["items"])
                        if (count < grouping.get("minimumItems", 1)
                                or count > grouping.get("maximumItems", count)
                                or grouping.get("mode") == "individual" and count != 1):
                            self.add("FORM_GROUP_COUNT_MISMATCH", record, path)
                    for policy in placement.get("assessmentPolicyRefs", ()):
                        self.check_exam_policy(record, policy, profile, item_path)
        for policy in record.get("scoringPolicyRefs", ()):
            if _product_key(policy) not in applicable_policies:
                self.add("EXAM_PROFILE_POLICY_UNRESOLVED" if unresolved_policies
                         else "EXAM_PROFILE_POLICY_MISMATCH", record, "scoringPolicyRefs",
                         blocked=unresolved_policies)
        for n, dependency in enumerate(record.get("mediaDependencies", ())):
            self.link(record, dependency["sourceRef"], f"mediaDependencies/{n}/sourceRef")
        if blueprint is not None:
            declared_order = [s["section"] for s in sorted(
                blueprint.get("sections", ()), key=lambda s: s["position"])]
            actual_order = [s["section"] for s in sorted(
                record.get("sections", ()), key=lambda s: s["position"])]
            if actual_order != [name for name in declared_order if name in actual_order]:
                self.add("FORM_SECTION_ORDER_MISMATCH", record, "sections")
            if (blueprint["completeness"] == "evidence_backed"
                    and set(actual_order) != set(declared_order)):
                self.add("FORM_SECTION_MISMATCH", record, "sections")
            for section in record.get("sections", ()):
                declared = b_sections.get(section["section"], {})
                count = sum(len(g["items"]) for g in section["groups"])
                requirement = declared.get("count")
                if requirement and not requirement["minimum"] <= count <= requirement["maximum"]:
                    self.add("FORM_COUNT_MISMATCH", record, "sections")
                if "timeSeconds" in declared:
                    if "timeSeconds" not in section:
                        self.add("FORM_TIMING_UNRESOLVED", record, "sections", blocked=True)
                    elif section["timeSeconds"] != declared["timeSeconds"]:
                        self.add("FORM_TIMING_MISMATCH", record, "sections")
                if declared.get("groupRules"):
                    # The requirement text has no machine-readable scope. Do
                    # not turn its prose into a universal provider constraint.
                    self.add("BLUEPRINT_GROUP_RULE_UNRESOLVED", record, "sections", blocked=True)

    def check_versions(self) -> None:
        self.exam_versions = {}
        self.exam_formats = defaultdict(list)
        self.exam_profiles = defaultdict(list)
        self.exam_memberships = {}
        self.resolved_exam_items = {}
        self.checked_exam_profiles = set()
        for record in self.index.values():
            if record.get("kind") == "exam_version":
                version = _version(record)
                self.exam_versions[version] = record
                self.exam_formats[(record["family"], _product_key(record["formatRef"]))].append(record)
                membership = self.exam_memberships[version] = {}
                for section in record.get("sections", ()):
                    for ref in section.get("taskProfileRefs", ()):
                        key = _product_key(ref)
                        if key in membership:
                            self.add("EXAM_PROFILE_MEMBERSHIP_CONFLICT", record, "sections")
                        membership[key] = section["key"]
            elif record.get("kind") == "task_profile":
                self.exam_profiles[_product_key(record["profileRef"])].append(record)
        for record in self.records:
            kind = record["kind"]
            if kind == "task_profile":
                self.check_exam_profile(record)
            elif kind == "blueprint":
                self.check_blueprint(record)
            elif kind == "exam_form":
                self.exam_version(record)
            elif kind == "exam_item":
                self.resolved_exam_items[_key(record)] = self.resolve_exam_profile(record, record)
        for record in self.records:
            kind = record["kind"]
            if kind == "exam_version":
                version = _version(record)
                overlays = [overlay["offering"] for overlay in record.get("deliveryOverlays", ())]
                offerings = record.get("offerings", ())
                if (len(offerings) != len(set(offerings)) or len(overlays) != len(set(overlays))
                        or not set(overlays) <= set(offerings)):
                    self.add("EXAM_OFFERING_MISMATCH", record, "deliveryOverlays")
                if ("effectiveFrom" in record or any(overlay["eligibilityStatus"] == "evidenced"
                        for overlay in record.get("deliveryOverlays", ()))):
                    self.add("EXAM_VERSION_EVIDENCE_UNVERIFIED", record, "formatRef", blocked=True)
                for reference, section in self.exam_memberships[version].items():
                    authority_key = (version, _product_key(record["formatRef"]), reference)
                    authority = self.exam_authorities.get(authority_key)
                    canonical_key = ("task_profile", *version, reference)
                    if authority is None:
                        if authority_key in self.exam_authorities or canonical_key not in self.external_keys:
                            self.add("PRODUCT_EXAM_AUTHORITY_UNVERIFIED", record, "sections", blocked=True)
                        else:
                            self.check_exam_profile(self.index[canonical_key])
                    elif authority.section != section:
                        self.add("EXAM_AUTHORITY_SECTION_MISMATCH", record, "sections")
            elif kind == "exam_form":
                self.check_form(record)
            elif kind in ("answer_spec", "assessment_metadata"):
                policy_field = "assessmentPolicyRef" if kind == "answer_spec" else "scoringPolicyRef"
                policy = record.get(policy_field)
                item_ref = record.get("itemRef", {})
                if policy is None or item_ref.get("targetKind") != "exam_item":
                    continue
                item = self.index.get(("exam_item", item_ref["id"], item_ref["revision"]))
                if item is None:
                    continue
                profile = self.resolved_exam_items.get(_key(item))
                if _key(item) not in self.resolved_exam_items:
                    profile = self.resolve_exam_profile(item, record)
                self.check_exam_policy(record, policy, profile, policy_field)

    def check_cycles(self) -> None:
        # Only explicit core dependencies/sources; answerSpec↔item bindings are not cycles.
        visited: set[tuple] = set()
        active: set[tuple] = set()
        adj = self.cycle_edges
        for root in list(adj):
            if root in visited:
                continue
            stack = [(root, iter(sorted(adj[root], key=str)))]
            active.add(root)
            while stack:
                node, iterator = stack[-1]
                nxt = next(iterator, None)
                if nxt is None:
                    visited.add(node)
                    active.discard(node)
                    stack.pop()
                elif nxt in active:
                    self.add("DEPENDENCY_CYCLE", self.index[node], "dependencies")
                elif nxt not in visited:
                    active.add(nxt)
                    stack.append((nxt, iter(sorted(adj.get(nxt, ()), key=str))))

    def propagate(self) -> None:
        # Restrict invalidation to dependents of invalid graph nodes (reverse edges).
        queue = deque(self.affected_keys)
        seen = set(self.affected_keys)
        while queue:
            key = queue.popleft()
            for dependent in self.parents.get(key, ()):
                if dependent not in seen:
                    seen.add(dependent)
                    queue.append(dependent)
                    self.affected.add(_label(self.index[dependent]))
                    self.affected_keys.add(dependent)

    def check_authority(self) -> None:
        if not self.eligibility:
            return
        for record in self.records:
            if record["kind"] in ("audio_source", "image_source"):
                self.add("MEDIA_NOT_GENERATED", record, "assetState", blocked=True)
            if record["kind"] in ("task_profile",) and record.get("policyStatus") != "referenced":
                self.add("POLICY_UNVERIFIED", record, "policyStatus", blocked=True)
            for ref in set(_iter_product_refs(record)):
                if ref not in self.product_refs:
                    self.add("PRODUCT_AUTHORITY_UNVERIFIED", record, "productRef", blocked=True)
            provenance = record.get("provenance", {})
            if not provenance or not provenance.get("evidenceRefs") or not provenance.get("rightsEvidenceRefs"):
                self.add("EVIDENCE_UNVERIFIED", record, "provenance", blocked=True)
            elif not set(provenance["evidenceRefs"] + provenance["rightsEvidenceRefs"]).issubset(self.evidence):
                self.add("EVIDENCE_UNVERIFIED", record, "provenance", blocked=True)


def validate_whole_app(records: list[dict], *, schemas: WholeAppSchemas,
                       canonical_records: tuple[dict, ...] = (),
                       candidate_records: tuple[dict, ...] = (),
                       batch_id: str | None = None,
                       trusted_product_refs: frozenset[tuple] = frozenset(),
                       trusted_foundation_authorities: tuple[FoundationAuthority, ...] = (),
                       trusted_exam_authorities: tuple[ExamProfileAuthority, ...] = (),
                       trusted_evidence: frozenset[str] = frozenset(),
                       require_eligibility: bool = False, limit: int = 256) -> dict:
    """Validate a bounded batch; PASS means deterministic checks only, never publication.

    canonical_records must be caller-verified exact revisions. Trusted evidence
    inputs must originate from an independent verifier; declarations are not proof.
    Foundation and Exam authority descriptors must be prepared from independently verified
    exact product revisions by the trusted caller, never from candidate records.
    Missing or contradictory descriptors block semantic validation.
    """
    if type(limit) is not int or limit < 1 or limit > 4096:
        return {"status": "FAIL", "diagnostics": [
            _diagnostic("FAIL", "INPUT_LIMIT", "", "limit")],
            "affected": [], "publicationEligible": False, "truncated": False}
    if (not isinstance(records, list) or len(records) > _MAX_RECORDS or
            not isinstance(canonical_records, (tuple, list)) or
            len(records) + len(canonical_records) > _MAX_RECORDS):
        return {"status": "FAIL", "diagnostics": [
            _diagnostic("FAIL", "INPUT_LIMIT", "", "records")],
            "affected": [], "publicationEligible": False, "truncated": False}
    if any(not isinstance(r, dict) or _key(r) is None or
           r.get("revision") is None and r.get("kind") not in ("exam_version", "task_profile")
           for r in canonical_records):
        return {"status": "FAIL", "diagnostics": [
            _diagnostic("FAIL", "CANONICAL_INVALID", "", "canonical_records")],
            "affected": [], "publicationEligible": False, "truncated": False}
    for record in canonical_records:
        if record.get("kind") in ("exam_version", "task_profile", "blueprint", "exam_item"):
            try:
                errors = schemas.errors(record)
            except Exception:
                errors = [None]
            if errors:
                return {"status": "BLOCKED", "diagnostics": [
                    _diagnostic("BLOCKED", "PRODUCT_EXAM_AUTHORITY_UNVERIFIED",
                                _label(record), "canonical_records")],
                    "affected": [], "publicationEligible": False, "truncated": False}
    diagnostics = []
    affected = set()
    truncated = False
    for index, record in enumerate(records):
        if not isinstance(record, dict) or record.get("kind") not in KINDS:
            if len(diagnostics) < limit:
                diagnostics.append(_diagnostic("FAIL", "SCHEMA_INVALID", "",
                                               f"records/{index}/kind"))
            else:
                truncated = True
            continue
        try:
            errors = schemas.errors(record)
        except Exception:
            errors = [None]
        if errors:
            entity = _label(record)
            if entity:
                affected.add(entity)
            # Preserve the per-record cap, while reporting all omitted diagnostics.
            capacity = min(4, limit - len(diagnostics))
            truncated |= len(errors) > capacity
            for error in errors[:capacity]:
                path = "/".join(map(str, error.absolute_path)) if error is not None else ""
                diagnostics.append(_diagnostic("FAIL", "SCHEMA_INVALID",
                                               entity, f"records/{index}/{path}"))
    if diagnostics:
        return {"status": "FAIL", "diagnostics": diagnostics,
                "affected": sorted(affected),
                "publicationEligible": False, "truncated": truncated}
    state = _Validation(records, list(canonical_records),
                        candidate_records=tuple(candidate_records), batch_id=batch_id,
                        trusted_product_refs=set(trusted_product_refs),
                        trusted_foundation_authorities=trusted_foundation_authorities,
                        trusted_exam_authorities=trusted_exam_authorities,
                        trusted_evidence=set(trusted_evidence),
                        limit=limit, require_eligibility=require_eligibility, schemas=schemas)
    state.make_index()
    for record in records:
        state.visit_record(record)
        from .whole_app_semantics import validate_semantics
        validate_semantics(record, state)
    if state.edges <= _MAX_EDGES:
        state.check_versions()
    if state.edges > _MAX_EDGES:
        state.add("INPUT_LIMIT", {}, "dependencies")
    else:
        state.check_cycles()
    state.propagate()
    state.check_authority()
    diagnostics = sorted(state.issues, key=lambda d: (d["status"] != "FAIL",
                                 d["code"], d["entity"], d["path"]))[:limit]
    return {"status": state.status, "diagnostics": diagnostics,
            "affected": sorted(state.affected), "publicationEligible": False,
            "truncated": state.dropped > 0}


def prepare_media_specification(record: dict, *, schemas: WholeAppSchemas,
                                canonical_records: tuple[dict, ...] = (),
                                image_context: dict | None = None) -> dict:
    """Validate preparation inputs, not generated assets or genuine content quality.

    Canonical inputs have the same independently verified exact-revision trust
    boundary as validate_whole_app. Historical DATA-04 records remain valid but
    are not implicitly upgraded to producer-ready specifications.
    """
    from copy import deepcopy
    from .spawn import _hash
    from .whole_app_semantics import audio_producer_inputs, image_semantic_claims

    result = {"schemaValidity": "FAIL", "sourceAndSemanticValidity": "NOT_VERIFIED",
              "specificationReadiness": "BLOCKED", "compatibilityKey": None,
              "useBindingDigest": None, "producerInputs": None,
              "acousticEvidence": "NOT_VERIFIED", "assetQuality": "NOT_VERIFIED",
              "contentEligibility": "HOLD", "publicationEligible": False,
              "diagnostics": []}
    if not isinstance(record, dict) or record.get("kind") not in ("audio_source", "image_source"):
        result["diagnostics"] = ["MEDIA_SPECIFICATION_INVALID"]
        return result
    try:
        if schemas.errors(record):
            result["diagnostics"] = ["MEDIA_SCHEMA_INVALID"]
            return result
    except (KeyError, ValueError):
        result["diagnostics"] = ["MEDIA_SCHEMA_INVALID"]
        return result
    result["schemaValidity"] = "PASS"
    validation = validate_whole_app([record], schemas=schemas, canonical_records=canonical_records)
    result["sourceAndSemanticValidity"] = validation["status"]
    result["diagnostics"] = [d["code"] for d in validation["diagnostics"]]
    if validation["status"] != "PASS":
        return result
    if "production" not in record:
        result["diagnostics"] = ["MEDIA_EXPLICIT_PRODUCTION_INPUTS_REQUIRED"]
        return result
    production = record["production"]
    binding = record["sourceBinding"]
    semantic_identity = None
    if binding["binding"] == "knowledge":
        index = {_key(r): r for r in canonical_records}
        ref = binding["ref"]
        entry_ref = binding["entryRef"]
        source = index[(ref["targetKind"], ref["id"], ref["revision"])]
        entry = index[(entry_ref["targetKind"], entry_ref["id"], entry_ref["revision"])]
        # Material source identity and facts, not mutable metadata or revision
        # numbers; exact use still binds the full immutable references below.
        semantic_identity = {"entry": {k: entry[k] for k in
                             ("_id", "lemma", "language", "pos", "entryKind",
                              "multiwordKind", "homographNumber") if k in entry},
                             "source": {k: source[k] for k in
                             ("_id", "form", "ipa", "stress", "locale", "pronunciationVariety",
                              "definition", "register", "usageRestrictions") if k in source}}
        if "exampleIndex" in binding:
            example = source["examples"][binding["exampleIndex"]]
            semantic_identity["example"] = {"locator": binding["exampleIndex"],
                                            **{k: example[k] for k in ("english", "vi", "register", "variety")
                                               if k in example}}
    if record["kind"] == "audio_source":
        try:
            inputs = audio_producer_inputs(record)
        except ValueError as exc:
            result["diagnostics"] = [str(exc)]
            return result
        speakers = {s["key"]: {k: s[k] for k in ("voice", "locale", "accent")}
                    for s in record["speakers"]}
        pauses = {p["afterTurn"]: p["milliseconds"] for p in record.get("pauses", ())}
        material = {"method": production["method"], "settings": production["settings"],
                    "semanticContext": production["semanticContext"],
                    "acousticRequirement": production["acousticRequirement"],
                    "utterances": [{"synthesisText": t["synthesisText"],
                                    "speaker": speakers[t["speakerKey"]],
                                    "pauseMs": t.get("pauseAfterMs", pauses.get(t["position"], 0))}
                                   for t in sorted(record["turns"], key=lambda t: t["position"])],
                    "pronunciation": record.get("pronunciation", []),
                    "sourceCriticalCues": record.get("sourceCriticalCues", []),
                    "turnCues": [t.get("requiredCue") for t in sorted(record["turns"],
                                                                  key=lambda t: t["position"])]}
        result["acousticEvidence"] = ("REQUIRED_UNVERIFIED"
                                      if production["acousticRequirement"] == "actual_output_verification"
                                      else "NOT_APPLICABLE")
    else:
        material = {k: v for k, v in record.items() if k not in
                    {"sourceBinding", "provenance", "intendedUse", "assetState"}}
        inputs = material
        result["acousticEvidence"] = "NOT_APPLICABLE"
    result.update(specificationReadiness="READY",
                  compatibilityKey=_hash({"kind": record["kind"], "semanticIdentity": semantic_identity,
                                          "material": material}),
                  useBindingDigest=_hash(record), producerInputs=deepcopy(inputs))
    if (image_context is not None and record["kind"] == "image_source"
            and record["renderingOrigin"] == "ai_pre_generated"):
        issues, claims = image_semantic_claims(record, image_context)
        if issues:
            result.update(specificationReadiness="BLOCKED", sourceAndSemanticValidity="BLOCKED",
                          compatibilityKey=None, useBindingDigest=None, producerInputs=None,
                          diagnostics=issues)
        else:
            # This is the keyed review input, not a generation handoff. A
            # separately authenticated exact review must unlock the frozen input.
            result.update(specificationReadiness="REVIEW_REQUIRED", producerInputs=None,
                          reviewInputs=deepcopy(inputs), semanticClaims=deepcopy(claims))
            # Exact semantic context changes invalidate current-use binding,
            # even when frozen physical input and instructional IDs are unchanged.
            result["useBindingDigest"] = _hash({"specification": record, "imageContext": image_context})
    return result


def select_media_target(target: dict) -> dict:
    """Project a caller-authority-checked planning requirement, not an asset.

    Consumer is an exact revision-bound locator or conditional planning key.
    The digest is a demand identity, not a new canonical lexical identifier.
    Required-use blocking applies until actual output and use evidence exist.
    """
    from .spawn import _hash

    result = {"targetValidity": "BLOCKED", "requirementKey": None,
              "generationDemand": False, "requiredUseBlocked": True,
              "specificationReadiness": "MISSING", "assetQuality": "NOT_VERIFIED",
              "publicationEligible": False}
    if not isinstance(target, dict):
        return result
    modality, requirement, selected = (target.get(k) for k in ("modality", "requirement", "selected"))
    if (modality not in ("audio", "image")
            or requirement not in ("REQUIRED", "OPTIONAL", "NOT_APPLICABLE")
            or type(selected) is not bool
            or any(not isinstance(target.get(k), str) or not target[k].strip()
                   for k in ("consumer", "slot"))):
        return result
    result["requirementKey"] = _hash({k: target[k] for k in ("consumer", "slot", "modality")})
    required = requirement == "REQUIRED"
    result["requiredUseBlocked"] = required
    if (requirement == "NOT_APPLICABLE" and selected) or (required and not selected):
        return result
    if not selected:
        result.update(targetValidity="PASS", specificationReadiness="NOT_APPLICABLE")
        return result
    if modality == "image":
        classification = target.get("classification")
        if classification == "NONE":
            if "imageSemanticContext" in target:
                from .whole_app_semantics import none_image_claims
                if none_image_claims(target.get("imageSemanticSelection"), target["imageSemanticContext"]) is None:
                    return result
            if not required:
                result.update(targetValidity="PASS", specificationReadiness="NOT_APPLICABLE")
            return result
        if classification not in ("DIRECT", "CONTEXTUAL"):
            return result
        fields = ("semanticTarget", "semanticAnchor") if classification == "CONTEXTUAL" else ("semanticTarget",)
        if any(not isinstance(target.get(k), str) or not target[k].strip() for k in fields):
            return result
    result.update(targetValidity="PASS", generationDemand=True)
    return result


def reconcile_media_targets(target_specs, *, schemas: WholeAppSchemas,
                            canonical_records: tuple[dict, ...] = ()) -> dict:
    """Count selected, authority-checked requirements and compatible ready specs.

    The caller supplies exact current source records and authority-checked uses.
    Missing assets/rights/actual-output review are deliberately not inferred from
    these inputs. Existing asset-verification and eligibility gates own those.
    """
    from collections import Counter
    from .spawn import _hash

    counts = Counter({"requirementBindings": 0, "generationRequirementBindings": 0,
                      "missingSpecifications": 0, "blockedTargets": 0,
                      "requiredUseBlocked": 0})
    classifications = Counter(dict.fromkeys(("DIRECT", "CONTEXTUAL", "NONE"), 0))
    unique, seen, requirements = {}, set(), []
    for target, specification in target_specs:
        row = select_media_target(target)
        key = row["requirementKey"]
        if key is None or key in seen:
            raise ValueError("MEDIA_REQUIREMENT_IDENTITY_INVALID")
        seen.add(key)
        counts["requirementBindings"] += 1
        row["requirement"] = target["requirement"]
        row["modality"] = target["modality"]
        row["selected"] = target["selected"]
        row["classification"] = target.get("classification")
        row["specificationDigest"] = None
        row["audioUtterances"] = None
        row["renderingOrigin"] = None
        row["compatibilityKey"] = None
        row["useBindingDigest"] = None
        if row["targetValidity"] == "PASS" and target["modality"] == "image" and target["selected"]:
            classifications[target["classification"]] += 1
        if not row["generationDemand"] and specification is not None:
            row.update(targetValidity="BLOCKED", specificationReadiness="BLOCKED")
        if row["targetValidity"] == "BLOCKED":
            counts["blockedTargets"] += 1
            if target["selected"] and target.get("classification") != "NONE":
                row["specificationReadiness"] = "BLOCKED" if specification is not None else "MISSING"
                if not row["generationDemand"]:
                    counts["missingSpecifications"] += 1
        if row["generationDemand"]:
            counts["generationRequirementBindings"] += 1
            bound = (isinstance(specification, dict)
                     and specification.get("kind") == target["modality"] + "_source"
                     and "sourceBinding" in target
                     and specification.get("sourceBinding") == target["sourceBinding"])
            if bound and target["modality"] == "image":
                production = specification.get("production", {})
                bound = (isinstance(production, dict)
                         and all(production.get(k) == target.get(k)
                                 for k in ("classification", "semanticTarget", "semanticAnchor")))
            if bound:
                prepared = prepare_media_specification(specification, schemas=schemas,
                                                       canonical_records=canonical_records,
                                                       image_context=target.get("imageSemanticContext"))
                row["specificationReadiness"] = prepared["specificationReadiness"]
                if ("imageSemanticContext" in target and prepared["specificationReadiness"] == "BLOCKED"
                        and row["targetValidity"] != "BLOCKED"):
                    row["targetValidity"] = "BLOCKED"
                    counts["blockedTargets"] += 1
                if prepared["specificationReadiness"] in ("READY", "REVIEW_REQUIRED"):
                    spec_key = prepared["compatibilityKey"]
                    if "compatibilityContext" in target:
                        spec_key = _hash({"material": spec_key, "context": target["compatibilityContext"]})
                    row["compatibilityKey"] = spec_key
                    row["specificationDigest"] = prepared["useBindingDigest"]
                    row["audioUtterances"] = (len(specification["turns"])
                                               if target["modality"] == "audio" else None)
                    row["renderingOrigin"] = specification.get("renderingOrigin")
                    row["useBindingDigest"] = _hash({"requirement": key,
                        "binding": prepared["useBindingDigest"],
                        **({"context": target["useContext"]} if "useContext" in target else {})})
                    if prepared["specificationReadiness"] == "READY":
                        unique.setdefault(spec_key, specification)
                    else:
                        counts["pendingSemanticReviewBindings"] += 1
            elif specification is not None:
                row["specificationReadiness"] = "BLOCKED"
            if row["specificationReadiness"] not in ("READY", "REVIEW_REQUIRED"):
                counts["missingSpecifications"] += 1
        if row["requiredUseBlocked"]:
            counts["requiredUseBlocked"] += 1
        requirements.append(row)
    audio = [spec for spec in unique.values() if spec["kind"] == "audio_source"]
    images = [spec for spec in unique.values() if spec["kind"] == "image_source"]
    return {"requirements": requirements, "counts": {**counts,
            "imageClassifications": dict(classifications),
            "uniqueReadySpecifications": len(unique), "uniqueReadyAudioSpecifications": len(audio),
            "uniqueReadyImageSpecifications": len(images),
            "audioUtterancesAcrossUniqueReadySpecs": sum(len(s["turns"]) for s in audio),
            "aiImageSpecifications": sum(s["renderingOrigin"] == "ai_pre_generated" for s in images),
            "deterministicImageSpecifications": sum(s["renderingOrigin"] == "deterministic_static_png_svg" for s in images),
            "eligibleReusableAssets": None, "missingAssets": None},
            "publicationEligible": False}
