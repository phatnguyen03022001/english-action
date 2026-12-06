"""Foundation authoring-time eligibility; not a publisher or learner grader.

The private caller supplies persisted Spawn state or an authenticated Factory
snapshot, and independent QA, source, rights, policy and dependency verifiers.
JSON labels and mechanical projection are not authority.
"""
from copy import deepcopy
from .whole_app_semantics import IMAGE_WORKFLOW_REVISION, reviewed_blank_sets
from datetime import datetime, timezone
import re
from typing import Callable

from .spawn import _hash, _n2_correction_rounds, prepare_text_review, validate_content

_FIELDS = ("context", "prompt", "key", "alternatives", "rationale")
_USE = "foundation_p0a_text"


def _fresh(record: dict, now: datetime) -> bool:
    try:
        if (not isinstance(record, dict) or not record.get("verifiedAt")
                or record.get("revokedAt") or record.get("disputed")
                or record.get("status") in ("revoked", "disputed", "expired")):
            return False
        observed = datetime.fromisoformat(record["verifiedAt"].replace("Z", "+00:00"))
        if observed.tzinfo is None or observed > now:
            return False
        if record.get("expiresAt") is not None:
            end = datetime.fromisoformat(record["expiresAt"].replace("Z", "+00:00"))
            if end.tzinfo is None or end <= now:
                return False
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _trusted(callback: Callable | None, **kwargs) -> bool:
    if not callable(callback):
        return False
    try:
        return callback(**kwargs) is True
    except Exception:
        return False


def assess_n2_cloze(state: dict, batch: dict, candidate_id: str, *,
                    qa_run: dict | None = None, claims: list[dict] | None = None,
                    rights: dict | None = None, policy: dict | None = None,
                    dependencies: list[dict] | None = None,
                    verify_qa: Callable | None = None,
                    verify_generation: Callable | None = None,
                    verify_closure: Callable | None = None,
                    verify_claim: Callable | None = None,
                    verify_rights: Callable | None = None,
                    verify_policy: Callable | None = None,
                    verify_dependency: Callable | None = None) -> dict:
    """Evaluate an exact persisted revision; missing external trust means HOLD.

    QA verifier authenticates a separate meaningful evaluation (blind optional),
    not merely a JSON record claiming independence. ELIGIBLE is not publication permission.
    """
    binding = {"candidateId": candidate_id, "recipe": "N2-06", "useScope": _USE}
    try:
        handoff = prepare_text_review(state, batch, candidate_id)
        item = state["candidates"][candidate_id]
        packet = handoff["blindPacket"]
        if item["recipe"] != "N2-06" or packet["responseBranch"] != "type_in":
            raise ValueError("UNSUPPORTED_RECIPE_OR_BRANCH")
        binding.update(candidateRevision=item["revision"], contentHash=item["contentHash"],
                       sourceRef=item["sourceRef"], sourceRevision=item["sourceRevision"],
                       blindPacketDigest=_hash(packet))
    except (KeyError, TypeError, ValueError):
        return _invalid_snapshot(binding)
    try:
        corrections, _ = _n2_correction_rounds(state.get("history", []), item["sourceRef"])
    except (ValueError, TypeError):
        corrections = None
    return _assess_n2(item, packet, binding, corrections, qa_run=qa_run, claims=claims,
                      rights=rights, policy=policy, dependencies=dependencies,
                      verify_qa=verify_qa, verify_generation=verify_generation,
                      verify_closure=verify_closure, verify_claim=verify_claim,
                      verify_rights=verify_rights, verify_policy=verify_policy,
                      verify_dependency=verify_dependency)


def _invalid_snapshot(binding: dict) -> dict:
    return {"outcome": "HOLD", "reasons": ["SNAPSHOT_INVALID"], "binding": binding,
            "consumerSnapshot": None, "qaRunId": None, "evidenceIds": []}


def prepare_factory_n2_review(snapshot: dict, *, verify_snapshot: Callable | None = None) -> dict:
    """Project a trusted private Factory snapshot, not a synthetic Spawn history.

    The verifier must independently resolve the exact current artifact, lineage,
    objective and dependency bindings. It authenticates those bytes, NOT generation,
    QA, claims, rights or eligibility. The caller supplies those separate proofs.
    sourceRevision for Factory means the actual family revision, not a Spawn seed.
    """
    snapshot = deepcopy(snapshot)
    if not isinstance(snapshot, dict) or not _trusted(verify_snapshot, snapshot=deepcopy(snapshot)):
        raise ValueError("FACTORY_SNAPSHOT_UNVERIFIED")
    revision = snapshot.get("candidateRevision")
    rounds = snapshot.get("correctionRoundsUsed")
    provenance = snapshot.get("provenance")
    authority = snapshot.get("productAuthority")
    policy_authority = snapshot.get("policyAuthority")
    def text(value):
        return isinstance(value, str) and bool(value.strip())
    def hex_digest(value, size):
        return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{size}}}", value) is not None
    if (not all(text(snapshot.get(k)) for k in ("candidateId", "sourceRef", "objective", "construct"))
            or not hex_digest(snapshot.get("factoryCommit"), 40)
            or not all(hex_digest(snapshot.get(k), 64) for k in ("snapshotDigest", "artifactDigest", "ledgerDigest"))
            or not isinstance(authority, dict)
            or not all(hex_digest(authority.get(k), 40) for k in ("commit", "recipeBlob", "objectiveBlob"))
            or not isinstance(policy_authority, dict)
            or policy_authority.get("commit") != authority["commit"]
            or not all(hex_digest(policy_authority.get(k), 40) for k in ("editorialBlob", "decisionsBlob"))
            or snapshot.get("recipe") != "N2-06" or snapshot.get("responseBranch") != "type_in"
            or snapshot.get("role") != "practice"
            or type(revision) is not int or revision < 1 or type(rounds) is not int or rounds != revision - 1
            or not isinstance(provenance, dict)
            or not isinstance(provenance.get("firstAuthor"), dict) or not provenance["firstAuthor"]
            or not isinstance(provenance.get("currentAuthoring"), dict) or not provenance["currentAuthoring"]
            or not isinstance(provenance.get("lineage"), list)
            or len(provenance["lineage"]) != revision
            or any(not isinstance(event, dict) or type(event.get("revision")) is not int
                   or event["revision"] != n or not hex_digest(event.get("digest"), 64)
                   for n, event in enumerate(provenance["lineage"], 1))
            or any(b.get("previousDigest") != a["digest"]
                   for a, b in zip(provenance["lineage"], provenance["lineage"][1:]))
            or provenance["lineage"][-1]["digest"] != snapshot["snapshotDigest"]
            or not isinstance(snapshot.get("difficulty"), dict)
            or not isinstance(snapshot.get("responseConstraints"), list)
            or not snapshot["responseConstraints"] or not all(text(x) for x in snapshot["responseConstraints"])
            or not isinstance(snapshot.get("dependencies"), list) or not snapshot["dependencies"]
            or any(not isinstance(dep, dict) or not text(dep.get("id"))
                   or type(dep.get("revision")) is not int or dep["revision"] < 1
                   or not hex_digest(dep.get("recordDigest"), 64) for dep in snapshot["dependencies"])
            or len({dep["id"] for dep in snapshot["dependencies"]}) != len(snapshot["dependencies"])
            or validate_content("N2-06", snapshot.get("content"))):
        raise ValueError("FACTORY_SNAPSHOT_INVALID")
    item = {"candidateId": snapshot["candidateId"], "recipe": "N2-06", "revision": revision,
            "sourceRef": snapshot["sourceRef"], "sourceRevision": revision, "status": "HOLD",
            "content": snapshot["content"], "contentHash": _hash(snapshot["content"]),
            "provenance": provenance, "factoryBindingDigest": _hash(snapshot)}
    packet = {"candidateId": item["candidateId"], "recipe": "N2-06", "sourceRef": item["sourceRef"],
              "sourceRevision": revision, "candidateRevision": revision, "contentHash": item["contentHash"],
              "objective": snapshot["objective"], "construct": snapshot["construct"],
              "responseBranch": "type_in", "responseConstraints": snapshot["responseConstraints"],
              "stimulus": {key: item["content"][key] for key in ("context", "prompt")},
              "factoryBindingDigest": item["factoryBindingDigest"], "role": snapshot["role"],
              "productAuthority": authority, "policyAuthority": policy_authority}
    binding = {"candidateId": item["candidateId"], "recipe": "N2-06", "useScope": _USE,
               "candidateRevision": revision, "contentHash": item["contentHash"],
               "sourceRef": item["sourceRef"], "sourceRevision": revision,
               "blindPacketDigest": _hash(packet), "factoryBindingDigest": item["factoryBindingDigest"],
               "correctionRoundsUsed": rounds,
               **{k: snapshot[k] for k in ("snapshotDigest", "factoryCommit", "artifactDigest", "ledgerDigest",
                                           "productAuthority", "policyAuthority", "role")}}
    return {"candidate": item, "blindPacket": packet, "binding": binding,
            "claimDigests": _claim_digests(item, packet), "dependencies": snapshot["dependencies"]}


def assess_factory_n2_cloze(snapshot: dict, *, verify_snapshot: Callable | None = None,
                            **evidence) -> dict:
    """Run existing eligibility gates on an authenticated practice-only N2 draft.

    Dependency membership is fixed by the authenticated snapshot, never an
    evidence argument. A positive test with synthetic callbacks is not production proof.
    """
    try:
        handoff = prepare_factory_n2_review(snapshot, verify_snapshot=verify_snapshot)
        if "dependencies" in evidence:
            raise ValueError("FACTORY_DEPENDENCIES_NOT_OVERRIDABLE")
    except (KeyError, TypeError, ValueError):
        candidate_id = snapshot.get("candidateId") if isinstance(snapshot, dict) else None
        return _invalid_snapshot({"candidateId": candidate_id, "recipe": "N2-06", "useScope": _USE})
    result = _assess_n2(handoff["candidate"], handoff["blindPacket"], handoff["binding"],
                        handoff["binding"]["correctionRoundsUsed"],
                        dependencies=handoff["dependencies"], **evidence)
    if (not _trusted(verify_snapshot, snapshot=deepcopy(snapshot))
            or _hash(snapshot) != handoff["candidate"]["factoryBindingDigest"]):
        return _invalid_snapshot({"candidateId": snapshot.get("candidateId"),
                                  "recipe": "N2-06", "useScope": _USE})
    return result


def _claim_digests(item: dict, packet: dict) -> dict:
    return {**{"/content/" + field: _hash(item["content"][field]) for field in _FIELDS},
            "/objective": _hash(packet["objective"]), "/construct": _hash(packet["construct"]),
            "/responseConditions": _hash([packet["responseBranch"], packet["responseConstraints"]])}


def _assess_n2(item: dict, packet: dict, binding: dict, corrections: int | None, *,
               qa_run=None, claims=None, rights=None, policy=None, dependencies=None,
               verify_qa=None, verify_generation=None, verify_closure=None,
               verify_claim=None, verify_rights=None, verify_policy=None, verify_dependency=None) -> dict:
    return _assess_bound(item, packet, binding, corrections, n2=True,
                         qa_run=qa_run, claims=claims, rights=rights, policy=policy,
                         dependencies=dependencies, verify_qa=verify_qa,
                         verify_generation=verify_generation, verify_closure=verify_closure,
                         verify_claim=verify_claim, verify_rights=verify_rights,
                         verify_policy=verify_policy, verify_dependency=verify_dependency)


def _assess_bound(item, packet, binding, corrections, *, n2,
                  qa_run=None, claims=None, rights=None, policy=None, dependencies=None,
                  verify_qa=None, verify_generation=None, verify_closure=None,
                  verify_claim=None, verify_rights=None, verify_policy=None, verify_dependency=None):
    candidate_id = binding["candidateId"]
    recipe, use_scope = binding["recipe"], binding["useScope"]
    factory = "factoryBindingDigest" in binding
    def exact_factory_evidence(record):
        return not factory or (record.get("factoryBindingDigest") == binding["factoryBindingDigest"]
                               and record.get("candidateId") == candidate_id
                               and record.get("sourceRevision") == binding["sourceRevision"])
    reasons: list[str] = []
    if n2 and validate_content("N2-06", item["content"]):
        return {"outcome": "REJECTED", "reasons": ["CONTENT_STRUCTURALLY_INVALID"],
                "binding": binding, "consumerSnapshot": None, "qaRunId": None, "evidenceIds": []}
    if corrections is None:
        reasons.append("CORRECTION_LINEAGE_UNVERIFIED")
    else:
        binding["correctionRoundsUsed"] = corrections
        if corrections > 2:
            reasons.append("CORRECTION_ROUND_LIMIT")
    # Historical Spawn still requires real_ai. Factory preserves the original
    # authoring metadata verbatim; only an external verifier may authenticate it.
    if ((not factory and item.get("provenance", {}).get("mode") != "real_ai")
            or not _trusted(verify_generation, candidate=item, binding=binding)):
        reasons.append("GENERATOR_PROVENANCE_UNVERIFIED")

    policy_version = policy.get("version") if isinstance(policy, dict) else None
    if (not isinstance(policy, dict) or not isinstance(policy_version, str)
            or not policy_version or policy.get("recipe") != recipe
            or policy.get("useScope") != use_scope or policy.get("objective") != packet["objective"]
            or policy.get("status") != "active"
            or (factory and policy.get("authority") != binding["policyAuthority"])
            or not _trusted(verify_policy, policy=policy, binding=binding)):
        reasons.append("POLICY_UNVERIFIED")
    binding["policyVersion"] = policy_version

    qa_id = qa_run.get("runId") if isinstance(qa_run, dict) else None
    if not isinstance(qa_run, dict) or not all(isinstance(qa_run.get(k), str) and qa_run[k]
                                                  for k in ("runId", "actorId", "procedureVersion")):
        reasons.append("QA_RUN_MISSING")
    else:
        blind = qa_run.get("blind")
        comparison = qa_run.get("comparison")
        evaluation = qa_run.get("evaluation")
        if not n2:
            qa_content_valid = _foundation_qa(item, packet, evaluation, blind)
            solutions_valid = True
        else:
            proposed = [item["content"]["key"], *item["content"]["alternatives"]]
            # A single keyed evaluation is sufficient when authenticated and meaningful.
            # Keep the historical blind-before-keyed packet as an optional stricter path.
            if isinstance(evaluation, dict) and blind is None and comparison is None:
                solutions = evaluation.get("answers")
                checks = evaluation.get("checks")
                qa_content_valid = (
                    evaluation.get("status") == "supported"
                    and evaluation.get("uncertain") is False
                    and isinstance(evaluation.get("reasoning"), str)
                    and bool(evaluation["reasoning"].strip())
                    and isinstance(checks, dict)
                    and all(isinstance(checks.get(k), str) and bool(checks[k].strip())
                            for k in ("linguisticCorrectness", "answerCompleteness",
                                      "vietnameseExplanation", "suitability")))
            else:
                solutions = blind.get("answers") if isinstance(blind, dict) else None
                qa_content_valid = (
                    isinstance(blind, dict)
                    and isinstance(blind.get("reasoning"), str) and bool(blind["reasoning"].strip())
                    and blind.get("uncertain") is False
                    and isinstance(comparison, dict)
                    and comparison.get("status") == "supported"
                    and comparison.get("key") == item["content"]["key"]
                    and comparison.get("alternatives") == item["content"]["alternatives"]
                    and isinstance(comparison.get("reasoning"), str)
                    and bool(comparison["reasoning"].strip()))
            solutions_valid = (isinstance(solutions, list) and bool(solutions)
                               and all(isinstance(v, str) and v.strip() for v in solutions)
                               and {v.strip() for v in solutions} == {v.strip() for v in proposed})
        image_review_current = (n2 or not item["content"].get("curriculumContract", {}).get("imageSemanticClaims")
                                or (not qa_run.get("revokedAt") and not qa_run.get("disputed")
                                    and qa_run.get("status") not in ("revoked", "disputed", "expired")
                                    and (not any(k in qa_run for k in ("verifiedAt", "expiresAt"))
                                         or _fresh(qa_run, datetime.now(timezone.utc)))))
        valid = (image_review_current and exact_factory_evidence(qa_run)
                 and qa_run.get("candidateId") == candidate_id
                 and qa_run.get("candidateRevision") == item["revision"]
                 and qa_run.get("contentHash") == item["contentHash"]
                 and qa_run.get("blindPacketDigest") == _hash(packet)
                 and qa_run.get("sourceRevision") == item["sourceRevision"]
                 and qa_run.get("actorKind") == "ai" and qa_run.get("independence") == "separate_run"
                 and qa_content_valid
                 and solutions_valid
                 and _trusted(verify_qa, qa_run=qa_run, blind_packet=packet,
                              keyed_content=item["content"]))
        if not valid:
            reasons.append("INDEPENDENT_QA_UNVERIFIED_OR_DISPUTED")
    binding["qaRunId"] = qa_id

    now = datetime.now(timezone.utc)
    expected = _claim_digests(item, packet) if n2 else _foundation_claim_digests(item, packet)
    covered = set()
    evidence_ids = []
    if isinstance(claims, list):
        for ev in claims:
            if not isinstance(ev, dict):
                continue
            path = ev.get("fieldPath")
            if (not exact_factory_evidence(ev)
                    or path not in expected or path in covered
                    or ev.get("valueDigest") != expected[path]
                    or ev.get("candidateRevision") != item["revision"]
                    or ev.get("contentHash") != item["contentHash"]
                    or ev.get("policyVersion") != policy_version
                    or not all(isinstance(ev.get(k), str) and ev[k] for k in
                               ("evidenceId", "sourceId", "sourceVersion", "locator", "claim", "limitations"))
                    or not _fresh(ev, now)
                    or not _trusted(verify_claim, evidence=ev, path=path,
                                    candidate=item, use_scope=use_scope)):
                continue
            covered.add(path)
            evidence_ids.append(ev["evidenceId"])
    if covered != set(expected) or len(set(evidence_ids)) != len(evidence_ids):
        reasons.append("CLAIM_EVIDENCE_INCOMPLETE")

    if (not isinstance(rights, dict) or not exact_factory_evidence(rights)
            or rights.get("status") != "redistributable"
            or rights.get("candidateId") != candidate_id
            or rights.get("candidateRevision") != item["revision"]
            or rights.get("contentHash") != item["contentHash"]
            or rights.get("sourceRevision") != item["sourceRevision"]
            or rights.get("policyVersion") != policy_version
            or rights.get("useScope") != use_scope
            or not all(isinstance(rights.get(k), str) and rights[k] for k in
                       ("evidenceId", "origin", "rightsHolder", "rightsBasis", "territory"))
            or not _fresh(rights, now)
            or not _trusted(verify_rights, rights=rights, candidate=item, use_scope=use_scope)):
        reasons.append("SOURCE_OR_OUTPUT_RIGHTS_UNVERIFIED")

    if not isinstance(dependencies, list):
        reasons.append("DEPENDENCIES_UNVERIFIED")
    elif (len({d.get("id") for d in dependencies if isinstance(d, dict)}) != len(dependencies)
          or any(not isinstance(d, dict) or not isinstance(d.get("id"), str)
                 or type(d.get("revision")) is not int or d["revision"] < 1
                 or not _trusted(verify_dependency, dependency=d, binding=binding)
                 for d in dependencies)):
        reasons.append("DEPENDENCIES_UNVERIFIED")
    if not _trusted(verify_closure, dependencies=dependencies, candidate=item, binding=binding):
        reasons.append("DEPENDENCY_CLOSURE_UNVERIFIED")
    # An empty dependency closure must still be externally authenticated.

    decision = "HOLD" if reasons else "ELIGIBLE"
    snapshot = None
    if decision == "ELIGIBLE":
        snapshot = {
            "contractVersion": "content-quality-02/n2-06/v1" if n2 else "content-quality-02/foundation-text/v1",
            "binding": deepcopy(binding), "qaRunId": qa_id,
            "evidenceIds": sorted(evidence_ids), "rightsEvidenceId": rights["evidenceId"],
            "dependencies": deepcopy(dependencies), "objective": packet["objective"],
            "construct": packet["construct"], "responseBranch": packet["responseBranch"],
            "responseConstraints": deepcopy(packet["responseConstraints"]),
            "content": deepcopy(item["content"]),
        }
        if not n2 and "family" in packet:
            snapshot["family"] = deepcopy(packet["family"])
            snapshot["familyEquivalenceVerified"] = True
            snapshot["learnerExposureVerified"] = False
    return {"outcome": decision, "reasons": sorted(set(reasons)), "binding": binding,
            "qaRunId": qa_id, "evidenceIds": sorted(evidence_ids),
            "consumerSnapshot": snapshot}



def _foundation_qa(item, packet, evaluation, blind=None):
    """Malformed or unsupported editorial evidence holds only its candidate."""
    try:
        return _foundation_qa_findings(item, packet, evaluation, blind)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return False


def _foundation_qa_findings(item, packet, evaluation, blind):
    """Require substantive, exact-revision judgments; never infer truth from a digest."""
    answer = item["content"]["answerSpec"]["answer"]
    core = item["content"]["item"]
    def rationale(value):
        return isinstance(value, str) and bool(value.strip()) and value.strip().lower() not in {
            "pass", "passed", "ok", "supported", "correct", "yes", "true"}
    def finding(value, expected):
        return (isinstance(value, dict) and value.get("status") == "supported"
                and value.get("observed") == expected and rationale(value.get("reason")))
    if (not isinstance(evaluation, dict) or evaluation.get("status") != "supported"
            or evaluation.get("uncertain") is not False or evaluation.get("unresolved") != []
            or not rationale(evaluation.get("reasoning"))):
        return False
    checks = evaluation.get("checks")
    if not isinstance(checks, dict):
        return False
    common = {"linguisticCorrectness": {"prompt":core["prompt"],"sources":core["sources"]},
              "vietnameseExplanation": item["content"]["answerSpec"]["explanationVi"],
              "suitability": {"objective":packet["objective"],"construct":packet["construct"],
                              "knowledge":core["knowledgeBindings"],"role":packet["role"]},
              "responseConditions": {"response":core["response"],
                  "comparison":{k:answer[k] for k in ("normalization","spelling","wordCount",
                      "ambiguity","optionReuse","minSelections","maxSelections","relationMode","reviewMode","formattingNotAssessed")
                      if k in answer}}}
    if not all(finding(checks.get(k), v) for k,v in common.items()):
        return False
    if "family" in packet:
        if not finding(checks.get("familyEquivalence"), packet.get("family")):
            return False
    curriculum = item["content"].get("curriculumContract")
    if curriculum is not None:
        # An authenticated reviewer must judge each distinct semantic claim;
        # matching a hash or declaring that a construction has the same type is
        # not evidence that it realizes the target.
        for key in ("semanticTarget", "member", "membership", "supportTargets",
                    "prerequisites", "learningContent", "evaluationCriteria", "curriculumContext",
                    "mediaReconciliation", "exposureHistory"):
            if not finding(checks.get("curriculum:" + key), curriculum[key]):
                return False
        for slot, claims in curriculum.get("imageSemanticClaims", {}).items():
            for rule, value in claims.items():
                if not finding(checks.get("imageSemantic:" + slot + ":" + rule), value):
                    return False
        if curriculum.get("imageSemanticClaims") and not finding(
                checks.get("curriculum:mediaPreparation"), curriculum["mediaPreparation"]):
            return False
        metadata = curriculum.get("consumerMetadata")
        if metadata is None:
            return False
        for key, value in metadata.items():
            if key != "version" and not finding(checks.get("consumer:" + key), value):
                return False
        if not finding(checks.get("curriculum:retrievalBinding"), curriculum["retrievalBinding"]):
            return False
    shared = item["content"].get("sharedSources", [])
    media = item["content"].get("mediaSpecifications", [])
    if shared and not finding(checks.get("sharedSourceReview"), shared):
        return False
    if media and not finding(checks.get("mediaSpecificationReview"), media):
        return False
    if "sourceModalities" in packet and not finding(checks.get("sourceModalities"), packet["sourceModalities"]):
        return False
    structured = [source["content"] for source in core["sources"]
                  if source.get("binding") == "embedded"
                  and source["content"].get("kind") in ("table", "chart_facts", "diagram_facts")]
    structured.extend(source["content"] for source in shared
                      if source["content"].get("kind") in ("table", "chart_facts", "diagram_facts"))
    if structured and not finding(checks.get("sourceInterpretation"), structured):
        return False
    kind = answer["kind"]
    if answer.get("reviewMode") == "self_review" or kind in ("extended_text", "speech_response"):
        # Examples are not exhaustive keys. Speech recording is learner evidence,
        # not proof of an acoustic construct or an automatic scoring capability.
        reviewed = {k:answer[k] for k in ("requirements","checklist","rubricRef",
                     "reviewedExamples","limitations","reviewPolicyRef","evidenceRequired") if k in answer}
        return (not any(k in evaluation for k in ("solutions","solutionFindings","optionFindings"))
                and blind is None
                and finding(checks.get("openReview"), reviewed)
                and finding(checks.get("permissibleFeedback"), "self_review_only"))

    if kind == "choice":
        expected = [sorted(answer["correctKeys"])]
    elif kind == "short_text":
        expected = answer["acceptedValues"]
    elif kind == "fill_blank":
        # Current producer supports independent blanks only; contextual cross-blank
        # alternatives must not silently be reduced to a Cartesian key.
        contextual = any(v.get("contextAlternatives") for v in answer["blanks"].values())
        sets = reviewed_blank_sets(answer)
        if answer.get("ambiguity") != "none" or ((contextual or "acceptedResponseSets" in answer) and sets is None):
            return False
        field = "acceptedValues" if answer["mode"] == "typed" else "acceptedOptionIds"
        expected = sets if sets is not None else {k:v[field] for k,v in answer["blanks"].items()}
        if sets is not None and not finding(checks.get("contextualAlternativesReview"),
                {"blanks": answer["blanks"], "acceptedResponseSets": sets}):
            return False
        if field == "acceptedOptionIds":
            findings = evaluation.get("blankOptionFindings")
            allowed = ({k: {row[k] for row in sets} for k in answer["blanks"]}
                       if sets is not None else expected)
            if not isinstance(findings, dict) or set(findings) != set(allowed):
                return False
            for blank, keys in allowed.items():
                options = findings[blank]
                if not isinstance(options, dict) or set(options) != set(answer["options"]):
                    return False
                for key, label in answer["options"].items():
                    row = options[key]
                    if (not isinstance(row, dict) or row.get("option") != label
                            or row.get("valid") is not (key in keys) or not rationale(row.get("reason"))):
                        return False
    elif kind == "matching_ordering":
        if answer["relationMode"] == "complete_order":
            expected = [answer["sequence"], *answer.get("alternativeSequences", [])]
        elif answer["relationMode"] == "pairing":
            expected = answer["relations"]
        else:
            # Adjacency partial credit needs a separately verified evaluator policy.
            return False
    else:
        return False
    def canonical_solutions(value):
        if isinstance(value, dict):
            return {k:canonical_solutions(v) for k,v in value.items()}
        if isinstance(value, list):
            return sorted(_hash(v) for v in value)
        return None
    solutions = evaluation.get("solutions")
    if (canonical_solutions(solutions) != canonical_solutions(expected)
            or not finding(checks.get("answerCompleteness"), solutions)):
        return False
    individual = ([{"blank":k,"value":v} for k,values in expected.items() for v in values]
                  if isinstance(expected,dict) else expected)
    reviewed = evaluation.get("solutionFindings")
    if (not isinstance(reviewed,list) or len(reviewed)!=len(individual)
            or any(not isinstance(v,dict) or not rationale(v.get("reason")) or "solution" not in v
                   for v in reviewed)
            or sorted(_hash(v["solution"]) for v in reviewed)!=sorted(_hash(v) for v in individual)):
        return False
    # One meaningful keyed evaluation suffices. A supplied blind challenge
    # must agree with it, not be ignored when it reveals an alternative.
    if blind is not None and (not isinstance(blind, dict)
            or blind.get("uncertain") is not False
            or canonical_solutions(blind.get("solutions")) != canonical_solutions(expected)
            or not rationale(blind.get("reasoning"))):
        return False
    if kind == "choice":
        if answer.get("mode") == "position_set" and not finding(
                checks.get("positionBindings"), answer["positions"]):
            return False
        options = evaluation.get("optionFindings")
        if not isinstance(options, dict) or set(options) != set(answer["options"]):
            return False
        for k,v in options.items():
            if (not isinstance(v, dict) or v.get("option") != answer["options"][k]
                    or v.get("valid") is not (k in answer["correctKeys"])
                    or not rationale(v.get("reason"))):
                return False
    return True


def _foundation_claim_digests(item, packet):
    core, answer = item["content"]["item"], item["content"]["answerSpec"]
    # Bind material assertions and reviewed response alternatives separately.
    metadata = item["content"].get("curriculumContract", {}).get("consumerMetadata", {})
    def pointer(key):
        return key.replace("~", "~0").replace("/", "~1")
    image_claims = item["content"].get("curriculumContract", {}).get("imageSemanticClaims", {})
    return {**{"/content/curriculumContract/imageSemanticClaims/" + pointer(slot) + "/" + pointer(rule): _hash(value)
                for slot, claims in image_claims.items() for rule, value in claims.items()},
            **{"/content/curriculumContract/consumerMetadata/" + k: _hash(v)
                for k, v in metadata.items() if k != "version"},
            **{"/content/curriculumContract/" + k: _hash(v)
                for k, v in item["content"].get("curriculumContract", {}).items()
                if k in {"binding", "authority", "semanticTarget", "member", "membership",
                         "supportTargets", "prerequisites", "membershipDigest", "learningContent",
                         "evaluationCriteria", "curriculumContext", "mediaPreparation", "mediaReconciliation",
                         "exposureHistory", "retrievalBinding"}},
            **{"/content/" + k: _hash(item["content"][k])
                for k in ("sharedSources", "mediaSpecifications") if k in item["content"]},
            **({"/sourceModalities": _hash(packet["sourceModalities"])} if "sourceModalities" in packet else {}),
            **{"/content/item/" + k: _hash(core[k]) for k in
               ("prompt", "sources", "knowledgeOperation", "knowledgeBindings", "response")},
            **{"/content/answerSpec/answer/" + k: _hash(v) for k, v in answer["answer"].items()},
            "/content/answerSpec/explanationVi": _hash(answer["explanationVi"]),
            "/objective": _hash(packet["objective"]), "/construct": _hash(packet["construct"]),
            "/responseConditions": _hash([packet["responseBranch"], packet["responseConstraints"]]),
            **({"/family":_hash(packet["family"])} if "family" in packet else {}),
            **({"/qualificationScope":_hash(packet["qualificationScope"])}
               if "qualificationScope" in packet else {})}


def prepare_foundation_text_review(snapshot, *, verify_snapshot):
    """Review an independently authenticated current, validated producer output.

    Legacy drafts retain their original packet/binding. Expanded producers must
    authenticate the selected Product construct, response and qualification scope
    as part of snapshot verification, not merely accept a candidate's declaration.
    This entry point never qualifies a final activity that requires media.
    """
    from .foundation_text import TEXT_BRANCHES, independent_family_valid
    snapshot = deepcopy(snapshot)
    if not isinstance(snapshot, dict) or not _trusted(verify_snapshot, snapshot=deepcopy(snapshot)):
        raise ValueError("FACTORY_SNAPSHOT_UNVERIFIED")
    draft = snapshot["draft"]
    digest = draft["snapshotDigest"]
    if (digest != _hash({k: v for k, v in draft.items() if k != "snapshotDigest"})
            or draft["status"] != "HOLD" or draft["publicationEligible"] is not False
            or (draft["validation"]["status"] != "PASS" and not (
                "curriculumContract" in draft and draft["validation"]["status"] == "BLOCKED"
                and not draft["validation"].get("truncated")
                and draft["validation"]["diagnostics"]
                and all(d["status"] == "BLOCKED" and d["code"].startswith("MEDIA_")
                        for d in draft["validation"]["diagnostics"])))
            or draft["role"] not in (("practice", "independent", "self_review") if "curriculumContract" in draft else ("practice", "independent"))
            or draft["correctionRoundsUsed"] != draft["revision"] - 1
            or not isinstance(draft["provenance"].get("currentAuthoring"), dict)):
        raise ValueError("FACTORY_SNAPSHOT_INVALID")
    core, answer, *extras = draft["records"]
    branch = core["response"]["interactionKind"]
    shared = [record for record in extras if record["kind"] == "stimulus"]
    media = [record for record in extras if record["kind"] in ("audio_source", "image_source")]
    if len(shared) + len(media) != len(extras):
        raise ValueError("FACTORY_SOURCE_RECORD_INVALID")
    modes = draft.get("sourceModalities")
    if modes is not None:
        index = {(record["id"], record["revision"]): record for record in shared}
        if (not isinstance(modes, list) or len(modes) != len(core["sources"])
                or len(index) != len(shared)):
            raise ValueError("FACTORY_SOURCE_MODALITY_INVALID")
        consumed, expected_media = set(), []
        for n, (mode, source) in enumerate(zip(modes, core["sources"])):
            if source["binding"] == "shared":
                identity = (source["ref"]["id"], source["ref"]["revision"])
                if identity not in index:
                    raise ValueError("FACTORY_SHARED_SOURCE_MISSING")
                consumed.add(identity)
                content = index[identity]["content"]
                media_binding = source
            elif source["binding"] == "embedded":
                content = source["content"]
                media_binding = {"binding": "embedded", "itemRef": answer["itemRef"], "sourceIndex": n}
            else:
                raise ValueError("FACTORY_SOURCE_BINDING_INVALID")
            allowed = {"text": {"text", "segments", "transcript"},
                       "structured_text": {"table", "chart_facts", "diagram_facts"},
                       "audio": {"text", "transcript", "segments"},
                       "image": {"scene", "table", "chart_facts", "diagram_facts"}}
            if content["kind"] not in allowed.get(mode, ()):
                raise ValueError("FACTORY_SOURCE_CONSTRUCT_INVALID")
            if mode in ("audio", "image"):
                expected_media.append((mode + "_source", media_binding))
        actual_media = [(record["kind"], record["sourceBinding"]) for record in media
                        if record.get("assetState") == "not_generated"]
        if consumed != set(index) or actual_media != expected_media or len(actual_media) != len(media):
            raise ValueError("FACTORY_MEDIA_BINDING_INVALID")
        derived_scope = ("text_source_preparation" if media or branch == "speech_response" else "text_activity")
        if draft.get("qualificationScope") != derived_scope:
            raise ValueError("FACTORY_QUALIFICATION_SCOPE_INVALID")
    elif extras:
        raise ValueError("FACTORY_SOURCE_MODALITY_REQUIRED")
    scope = draft.get("qualificationScope")
    if scope is None:
        if (draft["recipe"], branch) not in TEXT_BRANCHES:
            raise ValueError("FACTORY_QUALIFICATION_SCOPE_REQUIRED")
    elif (scope not in ("text_activity", "text_source_preparation")
          or draft.get("contractVersion") != "foundation-text/v2"
          or not core["sources"]
          or (modes is None and any(source.get("binding") != "embedded" or
                 source["content"].get("kind") not in ("text","segments","transcript","table","chart_facts","diagram_facts")
                 for source in core["sources"]))):
        raise ValueError("FACTORY_QUALIFICATION_SCOPE_INVALID")
    if (branch == "speech_response" and scope != "text_source_preparation"):
        raise ValueError("FACTORY_MEDIA_REQUIRED")
    if (branch not in ("choice","fill_blank","short_text","matching_ordering","extended_text","speech_response")
            or core["response"] != answer["response"]
            or answer["answer"]["kind"] != branch
            or answer["answer"]["mode"] != core["response"]["variant"]
            or core["recipeCode"] != draft["recipe"]
            or core["revision"] != answer["revision"] or core["revision"] != draft["revision"]
            or snapshot["productAuthority"]["commit"] != core["objectiveRefs"][0]["productRef"]["sourceCommit"]
            or snapshot["policyAuthority"]["commit"] != snapshot["productAuthority"]["commit"]):
        raise ValueError("FACTORY_CONSTRUCT_MISMATCH")
    if draft["role"] == "independent" and (draft.get("contractVersion") != "foundation-text/v2"
            or (scope == "text_source_preparation" and "curriculumContract" not in draft) or branch in ("extended_text","speech_response")
            or not independent_family_valid(draft["recipe"], answer["answer"], draft.get("family"))):
        raise ValueError("INDEPENDENT_FAMILY_INVALID")
    content = {"item": core, "answerSpec": answer}
    if "curriculumContract" in draft:
        content["curriculumContract"] = deepcopy(draft["curriculumContract"])
    if shared:
        content["sharedSources"] = shared
    if media:
        content["mediaSpecifications"] = media
    item = {"candidateId": draft["candidateId"], "recipe": draft["recipe"],
            "revision": draft["revision"], "sourceRef": core["provenance"]["sourceRef"],
            "sourceRevision": draft["revision"], "status": "HOLD",
            "content": content, "contentHash": _hash(content), "provenance": draft["provenance"],
            "factoryBindingDigest": _hash(snapshot)}
    # A keyed evaluation is supported; options are part of the stimulus, not the key.
    packet = {"candidateId": item["candidateId"], "recipe": item["recipe"],
              "sourceRef": item["sourceRef"], "sourceRevision": item["sourceRevision"],
              "candidateRevision": item["revision"], "contentHash": item["contentHash"],
              "objective": draft["objective"], "construct": draft["construct"],
              "responseBranch": branch, "responseConstraints": [core["response"]],
              "stimulus": {"prompt": core["prompt"], "sources": core["sources"],
                           **{k: answer["answer"][k] for k in ("options", "tokens") if k in answer["answer"]}},
              "factoryBindingDigest": item["factoryBindingDigest"], "role": draft["role"],
              "productAuthority": snapshot["productAuthority"], "policyAuthority": snapshot["policyAuthority"]}
    if "curriculumContract" in draft:
        packet["curriculumContractDigest"] = _hash(draft["curriculumContract"])
        metadata = draft["curriculumContract"].get("consumerMetadata")
        if not isinstance(metadata, dict):
            raise ValueError("CURRICULUM_CONSUMER_METADATA_REQUIRED")
        packet["consumerConditions"] = {"level": metadata["difficulty"]["level"],
                                        "listening": deepcopy(metadata["listening"])}
        packet["consumerConditions"]["assistance"] = {
            "reveal": metadata["assistance"]["reveal"],
            "hintAnswerBearing": [h["answerBearing"] for h in metadata["assistance"]["hints"]]}

    if shared:
        packet["stimulus"]["sharedSources"] = shared
    if media:
        # Preparation review sees scripts and source specs, not keyed regions.
        packet["stimulus"]["mediaSpecifications"] = [
            {k:v for k,v in record.items() if k != "answerRegions"} for record in media]
        if draft["recipe"] == "N3-14" and "curriculumContract" in draft:
            # Planned prominence would reveal the proposed key without an
            # audible stimulus. Preserve it in the exact editorial candidate,
            # not in the blind challenge; keep the acoustic gate visible.
            for record in packet["stimulus"]["mediaSpecifications"]:
                if record["kind"] == "audio_source":
                    record.pop("sourceCriticalCues", None)
                    record["turns"] = [{k:v for k,v in turn.items() if k != "requiredCue"}
                                       for turn in record["turns"]]
    if modes is not None:
        packet["sourceModalities"] = modes
    if "family" in draft:
        packet["family"] = deepcopy(draft["family"])
    if scope is not None:
        packet["qualificationScope"] = scope
        if answer["answer"].get("mode") == "position_set":
            packet["stimulus"]["positions"] = [p["key"] for p in answer["answer"]["positions"]]
    use_scope = ("foundation_text_source_preparation" if scope == "text_source_preparation" else
                 "foundation_text_independent" if draft["role"] == "independent" else "foundation_text")
    binding = {"candidateId": item["candidateId"], "recipe": item["recipe"],
               "useScope": use_scope, "candidateRevision": item["revision"],
               "contentHash": item["contentHash"], "sourceRef": item["sourceRef"],
               "sourceRevision": item["sourceRevision"], "blindPacketDigest": _hash(packet),
               "factoryBindingDigest": item["factoryBindingDigest"],
               "correctionRoundsUsed": draft["correctionRoundsUsed"], "snapshotDigest": digest,
               "productAuthority": packet["productAuthority"], "policyAuthority": packet["policyAuthority"],
               "role": draft["role"]}
    return {"candidate": item, "blindPacket": packet, "binding": binding,
            "claimDigests": _foundation_claim_digests(item, packet),
            "dependencies": deepcopy(draft["dependencies"])}


def assess_foundation_text(snapshot, *, verify_snapshot=None, **evidence):
    try:
        handoff = prepare_foundation_text_review(snapshot, verify_snapshot=verify_snapshot)
        if "dependencies" in evidence:
            raise ValueError("FACTORY_DEPENDENCIES_NOT_OVERRIDABLE")
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return _invalid_snapshot({"useScope": "foundation_text"})
    result = _assess_bound(handoff["candidate"], handoff["blindPacket"], handoff["binding"],
                           handoff["binding"]["correctionRoundsUsed"], n2=False,
                           dependencies=handoff["dependencies"], **evidence)
    answer = handoff["candidate"]["content"]["answerSpec"]["answer"]
    limitation = None
    if answer["kind"] == "fill_blank" and (answer.get("ambiguity") != "none" or
            ((any(v.get("contextAlternatives") for v in answer["blanks"].values())
              or "acceptedResponseSets" in answer) and reviewed_blank_sets(answer) is None)):
        limitation = "CONTEXTUAL_ANSWER_POLICY_UNRESOLVED"
    elif answer.get("relationMode") == "adjacency":
        limitation = "PARTIAL_CREDIT_POLICY_UNVERIFIED"
    if limitation:
        if result["outcome"] != "REJECTED":
            result["outcome"] = "HOLD"
        result["consumerSnapshot"] = None
        result["reasons"] = sorted(set(result["reasons"] + [limitation]))
    if snapshot["draft"].get("contractVersion") != "foundation-text/v2":
        result["outcome"] = "HOLD"
        result["consumerSnapshot"] = None
        result["reasons"] = sorted(set(result["reasons"] + ["LEGACY_CONTRACT_REQUIRES_REQUALIFICATION"]))
    if not _trusted(verify_snapshot, snapshot=deepcopy(snapshot)):
        return _invalid_snapshot({"useScope": "foundation_text"})
    curriculum = snapshot["draft"].get("curriculumContract")
    if curriculum is not None:
        if snapshot["draft"]["role"] == "independent" and curriculum["exposureHistory"]["status"] != "UNSEEN":
            result["outcome"] = "HOLD" if result["outcome"] != "REJECTED" else "REJECTED"
            result["consumerSnapshot"] = None
            result["reasons"] = sorted(set(result["reasons"] + ["CURRICULUM_EXPOSURE_EVIDENCE_UNRESOLVED"]))
        media = curriculum["mediaReconciliation"]["counts"]
        if media["missingSpecifications"] or media["blockedTargets"]:
            result["outcome"] = "HOLD" if result["outcome"] != "REJECTED" else "REJECTED"
            result["consumerSnapshot"] = None
            result["reasons"] = sorted(set(result["reasons"] + ["CURRICULUM_MEDIA_SPECIFICATION_UNRESOLVED"] +
                [d for p in curriculum["mediaPreparation"] for d in p["diagnostics"]]))
        if snapshot["draft"]["validation"]["status"] == "BLOCKED":
            result["outcome"] = "HOLD" if result["outcome"] != "REJECTED" else "REJECTED"
            result["consumerSnapshot"] = None
            result["reasons"] = sorted(set(result["reasons"] +
                [d["code"] for d in snapshot["draft"]["validation"]["diagnostics"]]))
        technical = result["outcome"]
        image_claims = curriculum.get("imageSemanticClaims", {})
        if image_claims or any(t.get("imageSemanticContext") for t in curriculum["mediaReconciliation"]["targets"]):
            rows = dict(zip((t["slot"] for t in curriculum["mediaReconciliation"]["targets"]),
                            curriculum["mediaReconciliation"]["requirements"], strict=True))
            ready = []
            if technical == "ELIGIBLE":
                for preparation in curriculum["mediaPreparation"]:
                    slot = preparation["slot"]
                    if preparation["specificationReadiness"] == "REVIEW_REQUIRED":
                        row = rows[slot]
                        ready.append({"slot": slot, "specificationReadiness": "READY",
                                      "compatibilityKey": row["compatibilityKey"],
                                      "specificationDigest": row["specificationDigest"],
                                      "useBindingDigest": row["useBindingDigest"],
                                      "producerInputs": deepcopy(preparation["reviewInputs"]),
                                      "sourceBinding": deepcopy(image_claims[slot]["identity"]["sourceBinding"]),
                                      "semanticClaims": deepcopy(image_claims[slot])})
            result["imageSemanticPreparation"] = {
                "status": "READY" if technical == "ELIGIBLE" else "HOLD",
                "workflowRevision": IMAGE_WORKFLOW_REVISION,
                "specifications": ready,
                "uniqueReadyImageSpecifications": len({r["compatibilityKey"] for r in ready}),
                "reviewedNoneSlots": sorted(slot for slot, claims in image_claims.items()
                    if isinstance(claims["imageability"], dict)) if technical == "ELIGIBLE" else [],
                "binding": deepcopy(result["binding"]), "qaRunId": result.get("qaRunId"),
                "evidenceIds": deepcopy(result.get("evidenceIds", [])),
                "evidenceScope": snapshot["draft"].get("evidenceScope", curriculum.get("evidenceScope")),
                "generationAuthorized": False, "publicationEligible": False}
        result["curriculumReview"] = {"status": "SUPPORTED" if technical == "ELIGIBLE" else technical,
                                      "reasons": list(result["reasons"]),
                                      "contractDigest": _hash(curriculum),
                                      "productionAuthorized": False}
    if handoff["binding"]["useScope"] == "foundation_text_source_preparation":
        preparation = result["consumerSnapshot"]
        if preparation is not None:
            preparation["contractVersion"] = "content-quality-02/foundation-text-preparation/v1"
        result["textPreparation"] = {"status": result["outcome"], "snapshot": preparation}
        result["consumerSnapshot"] = None
        result["outcome"] = "HOLD"
        result["reasons"] = sorted(set(result["reasons"] + ["FINAL_ACTIVITY_MEDIA_OR_USE_UNVERIFIED"]))
    if snapshot["draft"].get("evidenceScope") == "TEST_ONLY" and result["consumerSnapshot"] is not None:
        result["consumerSnapshot"]["evidenceScope"] = "TEST_ONLY"
    if "curriculumContract" in snapshot["draft"]:
        if result["outcome"] != "REJECTED":
            result["outcome"] = "HOLD"
        result["consumerSnapshot"] = None
        result.pop("textPreparation", None)
        result["reasons"] = sorted(set(result["reasons"] + ["CURRICULUM_PRODUCTION_NOT_AUTHORIZED"] +
            (["CURRICULUM_SEMANTIC_REVIEW_REQUIRED"] if result["curriculumReview"]["status"] != "SUPPORTED" else [])))
    return result


def record_foundation_text_decision(state, decision_id, snapshot, *, verify_snapshot=None, **evidence):
    assessment = assess_foundation_text(snapshot, verify_snapshot=verify_snapshot, **evidence)
    if "factoryBindingDigest" not in assessment["binding"]:
        return state, {"status": "conflict", "code": "DECISION_REVISION_STALE"}
    updated, receipt = _record_n2_decision(state, decision_id, assessment,
                                          lambda binding: binding == assessment["binding"])
    if receipt["status"] == "recorded":
        updated["qualityDecisionHistory"][-1]["recordedAt"] = datetime.now(timezone.utc).isoformat()
    return updated, receipt


def record_n2_decision(state: dict, decision_id: str, assessment: dict) -> tuple[dict, dict]:
    """Append-only, conflict-aware QA decision history; no promotion/publication."""
    def current(binding):
        if not isinstance(binding, dict) or "factoryBindingDigest" in binding:
            return False
        candidate = state.get("candidates", {}).get(binding.get("candidateId"))
        return (isinstance(candidate, dict)
                and candidate.get("revision") == binding.get("candidateRevision")
                and candidate.get("contentHash") == binding.get("contentHash")
                and candidate.get("sourceRevision") == binding.get("sourceRevision")
                and candidate.get("status") == "HOLD")
    return _record_n2_decision(state, decision_id, assessment, current)


def record_factory_n2_decision(state: dict, decision_id: str, snapshot: dict, *,
                               verify_snapshot: Callable | None = None, **evidence) -> tuple[dict, dict]:
    """Reassess the authenticated current Factory revision before recording.

    No fabricated Spawn candidates or history, no mutation of source snapshots,
    and no acceptance of caller-supplied eligibility assertions.
    """
    assessment = assess_factory_n2_cloze(snapshot, verify_snapshot=verify_snapshot, **evidence)
    if "factoryBindingDigest" not in assessment["binding"]:
        return state, {"status": "conflict", "code": "DECISION_REVISION_STALE"}
    updated, receipt = _record_n2_decision(state, decision_id, assessment,
                                            lambda binding: binding == assessment["binding"])
    if receipt["status"] == "recorded":
        updated["qualityDecisionHistory"][-1]["recordedAt"] = datetime.now(timezone.utc).isoformat()
    return updated, receipt


def _record_n2_decision(state: dict, decision_id: str, assessment: dict, current: Callable) -> tuple[dict, dict]:
    if not isinstance(decision_id, str) or not decision_id or len(decision_id) > 128:
        raise ValueError("INVALID_DECISION_ID")
    if assessment.get("outcome") not in ("ELIGIBLE", "HOLD", "REJECTED"):
        raise ValueError("INVALID_DECISION")
    immutable = deepcopy(assessment)
    proof = _hash(immutable)
    previous = state.get("qualityDecisions", {}).get(decision_id)
    if previous:
        if previous["digest"] != proof:
            return state, {"status": "conflict", "code": "DECISION_ID_CONFLICT"}
        return state, {"status": "replayed", "decisionId": decision_id, "digest": proof}
    binding = assessment.get("binding")
    if not current(binding):
        return state, {"status": "conflict", "code": "DECISION_REVISION_STALE"}
    consumer = assessment.get("consumerSnapshot")
    if ((assessment["outcome"] == "ELIGIBLE"
         and (not isinstance(consumer, dict) or consumer.get("binding") != binding))
        or (assessment["outcome"] != "ELIGIBLE" and consumer is not None)):
        return state, {"status": "conflict", "code": "DECISION_CONSUMER_INVALID"}
    output = deepcopy(state)
    output.setdefault("qualityDecisions", {})[decision_id] = {"digest": proof, "assessment": immutable}
    output.setdefault("qualityDecisionHistory", []).append({"action": "content_quality_decision",
                                               "decisionId": decision_id, "digest": proof,
                                               "binding": deepcopy(assessment.get("binding"))})
    return output, {"status": "recorded", "decisionId": decision_id, "digest": proof}
