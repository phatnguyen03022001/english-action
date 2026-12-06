"""Read-only CI adapter for exact lexical ledger transitions.

All schema, graph, CAS, binding and publication rules belong to the pinned
Engine. Only replay of the existing public operations is supported here.
Unrecognized content contracts must not obtain a scoped success.
"""
from copy import deepcopy
from hashlib import sha256
import os
import json
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

LEDGER = "data/state/candidates-state.json"


def strict_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("Duplicate JSON property")
            value[key] = item
        return value
    def constant(_):
        raise ValueError("Non-finite JSON")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def lexical_batch(batch):
    return (isinstance(batch, dict) and {"batchId", "records"} <= set(batch)
            <= {"batchId", "records", "supersedesBatchId"}
            and isinstance(batch["batchId"], str)
            and isinstance(batch["records"], list))


def supported_cohort(artifact):
    """Only current text-cohort shape with an existing exact adapter.

    Mixed legacy production cohorts and independently admitted rights/QA
    evidence are deliberately not inferred from candidate-provided labels.
    """
    required = {"productRevision", "briefs", "drafts", "curriculumMemberships"}
    allowed = required | {"artifactType", "previousArtifact", "knowledgeBatch",
                          "knowledgeEvidenceBatch", "evidenceBindings", "publicationEligible"}
    return (isinstance(artifact, dict) and required <= set(artifact) <= allowed
            and isinstance(artifact["briefs"], list) and isinstance(artifact["drafts"], list)
            and isinstance(artifact["curriculumMemberships"], dict)
            and artifact.get("publicationEligible", False) is False)


def verify_transition(before, after, batches, schemas):
    from english_action.content import ledger
    from english_action.content.contracts import digest, validate_dataset

    def equal(left, right):
        # Digest is order-sensitive for Engine request/history payloads.
        return digest(left) == digest(right)

    try:
        if not ledger.state_valid(before) or not ledger.state_valid(after):
            return "FAIL"
        if not validate_dataset(after["records"], schemas, publication_issue_limit=0)["valid"]:
            return "FAIL"
        if any(not lexical_batch(b) for b in batches):
            return "BLOCKED"
        remaining = {b["batchId"]: b for b in batches}
        if len(remaining) != len(batches):
            return "FAIL"
        n = len(before["history"])
        if not equal(after["history"][:n], before["history"]):
            return "FAIL"
        state = deepcopy(before)
        for event in after["history"][n:]:
            action = event["action"]
            if action == "batch_prepared":
                batch = remaining.pop(event["batchId"], None)
                if batch is None:
                    # Exact admitted request bytes are necessary; a history
                    # record alone does not prove a valid prepare operation.
                    return "BLOCKED"
                ids = event["createdRecordIds"]
                if (len(ids) != len(set(ids)) or any(not re.fullmatch(
                        r"[a-z]+_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", i)
                        for i in ids)):
                    return "FAIL"
                # Random UUID issuance is the only nondeterministic part of
                # prepare. Replay the exact recorded UUIDs; Engine validates
                # prefix, collision, identity, and the reconstructed graph.
                with patch.object(ledger, "uuidv7", side_effect=[i.split("_", 1)[1] for i in ids]) as issued:
                    state, report = ledger.prepare_batch(batch, state, schemas)
                    if issued.call_count != len(ids):
                        return "FAIL"
                expected = "prepared"
            elif action == "draft_revision":
                if len(event["before"]) != len(event["after"]):
                    return "FAIL"
                changes = []
                for old, new in zip(event["before"], event["after"]):
                    if old["_id"] != new["_id"] or not old.keys() <= new.keys():
                        return "FAIL"
                    changes.append({"canonicalId": old["_id"], "expectedRevision": old.get("revision", 1),
                                    "set": {k: v for k, v in new.items()
                                            if k != "revision" and (k not in old or not equal(old[k], v))}})
                request = {"revisionId": event["revisionId"], "changes": changes}
                if digest(request) != event["digest"]:
                    # The Engine hashes request key order. Without exact
                    # original request bytes other encodings cannot be replayed.
                    return "BLOCKED"
                state, report = ledger.revise_candidates(state, request, schemas)
                expected = "revised"
            elif action == "evidence_binding":
                old, = event["before"]
                request = {"bindingId": event["bindingId"], "subjectId": old["_id"],
                           "expectedRevision": old.get("revision", 1),
                           "evidenceIds": [e["evidenceId"] for e in event["evidence"]]}
                if digest(request) != event["digest"]:
                    return "BLOCKED"
                state, report = ledger.bind_evidence(state, request, schemas)
                expected = "bound"
            else:
                return "BLOCKED"
            if report["status"] != expected or not equal(state["history"][-1], event):
                return "FAIL"
        if not equal(state, after):
            return "FAIL"
        # Unapplied immutable request artifacts must be valid against the
        # current ledger, together, not individually against an empty ledger.
        for batch in remaining.values():
            state, report = ledger.prepare_batch(batch, state, schemas)
            if report["status"] != "prepared":
                return "FAIL"
        return "PASS"
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration):
        return "FAIL"


def git_blob(root, sha, path):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "cat-file", "blob", f"{sha}:{path}"],
        cwd=root, stderr=subprocess.DEVNULL, timeout=30)


def verify_text_cohort(root, head, artifact_commit, path, raw, product_roots):
    from tools import factory_text
    verified = frozenset(product_roots)
    # Authority selection is owned by the existing adapter and the runner's
    # authenticated checkout map, never the candidate's proposed revision.
    product_root = Path(product_roots[factory_text.R06])
    curriculum_root = Path(product_roots[factory_text.R02_PRODUCT])
    snapshots, verify, _ = factory_text.load_text_cohort(
        root, product_root, verified_factory_head=head, artifact_path=path,
        artifact_commit=artifact_commit, artifact_sha256=sha256(raw).hexdigest(),
        verified_product_revisions=verified, curriculum_product_root=curriculum_root,
        include_coverage=True)
    if not snapshots:
        return False
    state = {}
    for n, snapshot in enumerate(snapshots.values()):
        if not verify(snapshot=snapshot):
            return False
        # The real eligibility adapter, without manufactured admissions,
        # must retain HOLD and no consumer publication snapshot.
        state, report = factory_text.qualify_text_family(
            state, f"ci-content-verification:{n}", snapshot, product_root=product_root,
            verified_product_revisions=verified, verify_snapshot=verify)
        assessment = report["assessment"]
        if assessment["outcome"] != "HOLD" or assessment.get("consumerSnapshot") is not None:
            return False
    return True


def immutable_candidates(root, base, head):
    # Candidate artifacts are immutable snapshots. A successor uses a new
    # artifact with explicit lineage; in-place edits/deletes cannot be waived
    # by a later passing regression or a net-tree classification.
    changed_history = subprocess.check_output(
        ["git", "--no-replace-objects", "log", "--format=%H", "--full-history", "-m",
         "--no-renames", "--diff-filter=DMRT", f"{base}..{head}", "--", "data/candidates/"],
        cwd=root, stderr=subprocess.DEVNULL, timeout=30)
    return not changed_history.strip()


def verify_files(root, base, head, additions, schemas):
    if not immutable_candidates(root, base, head):
        return "FAIL"
    before = strict_json(git_blob(root, base, LEDGER))
    after = strict_json(git_blob(root, head, LEDGER))
    batches, cohorts = [], []
    for path in additions:
        raw = git_blob(root, head, path)
        artifact = strict_json(raw)
        if lexical_batch(artifact):
            batches.append(artifact)
        elif supported_cohort(artifact):
            commits = subprocess.check_output(
                ["git", "--no-replace-objects", "log", "--format=%H", "--full-history", "--diff-filter=A",
                 f"{base}..{head}", "--", path], cwd=root, stderr=subprocess.DEVNULL,
                timeout=30).decode().splitlines()
            if len(commits) != 1 or git_blob(root, commits[0], path) != raw:
                return "FAIL"
            for key in ("knowledgeBatch", "knowledgeEvidenceBatch"):
                if key in artifact:
                    if not lexical_batch(artifact[key]):
                        return "BLOCKED"
                    batches.append(artifact[key])
            # Binding requests in the artifact must match the exact
            # Engine-recorded ledger requests, not self-asserted proof.
            from english_action.content.contracts import digest
            bindings = artifact.get("evidenceBindings", [])
            if (not isinstance(bindings, list) or any(
                    after.get("evidenceBindings", {}).get(req.get("bindingId"), {}).get("digest") != digest(req)
                    for req in bindings)):
                return "FAIL"
            cohorts.append((commits[0], path, raw))
        else:
            return "BLOCKED"
    result = verify_transition(before, after, batches, schemas)
    if result != "PASS":
        return result
    if cohorts:
        roots = json.loads(os.environ.get("ENGLISH_PRODUCT_AUTHORITY_ROOTS", "{}"))
        if not roots:
            return "BLOCKED"
        for commit, path, raw in cohorts:
            if not verify_text_cohort(root, head, commit, path, raw, roots):
                return "FAIL"
    return "PASS"


def main():
    from english_action.content.contracts import SchemaDirectory
    try:
        root = Path.cwd()
        base, head = sys.argv[1:3]
        paths = json.loads(sys.argv[3])
        outcome = verify_files(root, base, head, paths, SchemaDirectory(root / "schemas"))
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError, AttributeError, ImportError):
        outcome = "FAIL"
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[outcome]


if __name__ == "__main__":
    sys.exit(main())
