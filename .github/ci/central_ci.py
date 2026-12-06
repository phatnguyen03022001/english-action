"""Exact-SHA current-head CI and explicit read-only historical audit.

Only repository/SHA/pins and redacted outcomes may leave runner scratch.
No source writes, publication, cache or artifact upload.
"""
import base64
from datetime import datetime
from functools import cache
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "targets.json").read_text())
SHA = re.compile(r"[0-9a-f]{40}")
CONTEXT = "central-ci/"
SUCCESS_OUTCOMES = {"PASS", "FULL_PASS", "SCOPED_PASS", "REUSED_VERIFIED"}
STATUS_STATES = dict.fromkeys(SUCCESS_OUTCOMES, "success") | {
    "FAIL": "failure", "BLOCKED": "error", "RUNNING": "pending"}
STATUS_PATTERN = r"(PASS|FULL_PASS|SCOPED_PASS|REUSED_VERIFIED|FAIL|BLOCKED|RUNNING) wf=([0-9a-f]{40}) pin=([0-9a-f]{40})"


class Blocked(Exception):
    """Setup, permission or incomplete history; never a passing check."""


def valid_sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise Blocked("Full immutable lowercase SHA required")
    return value


class LogRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub log downloads redirect to a signed URL, without API credentials."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise Blocked("Historical log redirect is not HTTPS")
        return urllib.request.Request(newurl, method="GET")


class GitHub:
    def __init__(self, token):
        self.token = token

    def request(self, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            "https://api.github.com" + path, data=body,
            headers={"Authorization": "Bearer " + self.token,
                     "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # Method, allowlisted repository endpoint and HTTP code are metadata.
            # Response bodies can contain private data and are never surfaced.
            method = "GET" if payload is None else "POST"
            endpoint = path.split("?", 1)[0]
            raise Blocked(f"GitHub API {method} {endpoint}: HTTP {error.code}; response redacted") from None
        except (urllib.error.URLError, ValueError):
            # Never print API response bodies, private commit messages or tokens.
            raise Blocked("GitHub API unavailable or permission denied") from None

    def pages(self, path):
        separator = "&" if "?" in path else "?"
        for page in range(1, 1001):
            result = self.request(f"{path}{separator}per_page=100&page={page}")
            yield result
            items = result["commits"] if isinstance(result, dict) else result
            if len(items) < 100:
                return
        raise Blocked("History pagination safety limit reached; no results discarded")

    def history(self, repo, target):
        prefix = f"/repos/{CONFIG['owner']}/{repo}"
        baseline = valid_sha(target["baseline"])
        head = valid_sha(self.request(prefix + "/commits/main")["sha"])
        # Compare against one immutable snapshot, never a moving main.
        commits = [baseline]
        for result in self.pages(prefix + f"/compare/{baseline}...{head}"):
            if result["status"] not in {"ahead", "identical"}:
                raise Blocked("Migration baseline is no longer an ancestor of main")
            commits.extend(valid_sha(c["sha"]) for c in result["commits"])
        if commits[-1] != head:
            raise Blocked("Incomplete main history; refusing to skip commits")
        return list(dict.fromkeys(commits))

    def statuses(self, repo, sha):
        path = f"/repos/{CONFIG['owner']}/{repo}/commits/{sha}/statuses"
        return [item for page in self.pages(path) for item in page]

    @cache
    def public_history(self, workflow_sha):
        prefix = f"/repos/{CONFIG['owner']}/english-action/commits"
        commits = {valid_sha(item["sha"]) for page in self.pages(
            prefix + "?sha=" + valid_sha(workflow_sha)) for item in page}
        if workflow_sha not in commits:
            raise Blocked("Public workflow history unavailable")
        return commits

    @cache
    def workflow_config(self, workflow_sha):
        path = (f"/repos/{CONFIG['owner']}/english-action/contents/.github/ci/targets.json"
                f"?ref={valid_sha(workflow_sha)}")
        try:
            item = self.request(path)
            return json.loads(base64.b64decode(item["content"]))
        except (Blocked, ValueError, KeyError, TypeError):
            return None

    def run_logs(self, run_id, attempt):
        path = (f"/repos/{CONFIG['owner']}/english-action/actions/runs/"
                f"{run_id}/attempts/{attempt}/logs")
        request = urllib.request.Request("https://api.github.com" + path,
            headers={"Authorization": "Bearer " + self.token,
                     "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"})
        limit = 32 * 1024 * 1024
        try:
            with urllib.request.build_opener(LogRedirect()).open(request, timeout=30) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise Blocked("Historical log archive exceeds safety limit")
            return data
        except (OSError, ValueError):
            raise Blocked("Historical log unavailable; details redacted") from None

    @cache
    def historical_run(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]*", run_id):
            return None
        prefix = f"/repos/{CONFIG['owner']}/english-action/actions/runs/{run_id}"
        try:
            meta = self.request(prefix)
        except Blocked:
            return None
        if not isinstance(meta, dict):
            return None
        attempts = meta.get("run_attempt")
        records, unavailable = [], []
        if isinstance(attempts, int) and 1 <= attempts <= 1000:
            for attempt in range(1, attempts + 1):
                try:
                    records.extend(historical_log_records(self.run_logs(run_id, attempt), attempt))
                except Blocked:
                    unavailable.append(attempt)
        return {"meta": meta, "records": records, "unavailable_attempts": unavailable}

    def status(self, repo, sha, suite, outcome, pin):
        workflow = valid_sha(os.environ["GITHUB_SHA"])
        run = os.environ["GITHUB_RUN_ID"]
        url = f"https://github.com/{CONFIG['owner']}/english-action/actions/runs/{run}"
        return self.request(f"/repos/{CONFIG['owner']}/{repo}/statuses/{sha}", {
            "state": STATUS_STATES[outcome], "context": CONTEXT + suite,
            "description": f"{outcome} wf={workflow} pin={pin}",
            "target_url": url,
        })


def latest_by_context(statuses):
    latest = {}
    # GitHub returns newest first; never fall back behind a pending/untrusted run.
    for item in statuses:
        context = item.get("context")
        if context not in latest:
            latest[context] = item
    return latest


def trusted_outcome(item, pin, creator, workflow_sha=None):
    if not isinstance(item, dict) or (item.get("creator") or {}).get("login") != creator:
        return None
    match = re.fullmatch(
        STATUS_PATTERN,
        item.get("description") or "",
    )
    if not match:
        return None
    outcome, workflow, actual_pin = match.groups()
    if actual_pin != pin or (workflow_sha is not None and workflow != workflow_sha):
        return None
    if item.get("state") != STATUS_STATES[outcome]:
        return None
    url = item.get("target_url") or ""
    if not re.fullmatch(
        rf"https://github\.com/{re.escape(CONFIG['owner'])}/english-action/actions/runs/[1-9][0-9]*",
        url,
    ):
        return None
    return outcome


def completed_suites(statuses, target, creator, workflow_sha=None):
    latest = latest_by_context(statuses)
    return {suite for suite in target["suites"]
            if trusted_outcome(latest.get(CONTEXT + suite), target["pin"],
                               creator, workflow_sha) in {"PASS", "FAIL"}}


def current_head_gate(api, repo, head, target, creator, workflow_sha):
    latest = latest_by_context(api.statuses(repo, head))
    outcomes = {suite: trusted_outcome(latest.get(CONTEXT + suite),
                                      target["pin"], creator, workflow_sha)
                for suite in target["suites"]}
    current = valid_sha(api.request(
        f"/repos/{CONFIG['owner']}/{repo}/commits/main")["sha"])
    if current != head:
        raise Blocked("main advanced during verification")
    if any(value not in {"PASS", "FAIL"} for value in outcomes.values()):
        result = "BLOCKED"
    elif any(value == "FAIL" for value in outcomes.values()):
        result = "FAIL"
    else:
        result = "PASS"
    print(json.dumps({"kind": "CURRENT_HEAD_GATE",
                      "repository": f"{CONFIG['owner']}/{repo}",
                      "source_sha": head, "workflow_sha": workflow_sha,
                      "pin": target["pin"], "outcome": result,
                      "status": "CURRENT_HEAD_" + result,
                      "suites": {suite: outcome or "UNTRUSTED_OR_MISSING"
                                 for suite, outcome in outcomes.items()}},
                     sort_keys=True), flush=True)
    return result


def revision_targets(target, history):
    """Bind exact consumer revisions to their adopted Engine, not the latest pin."""
    fields = {"e02_from", "e02_pin", "e02_product_revisions"}
    e03_fields = {"e03_from", "e03_pin"}
    e04_fields = {"e04_from", "e04_pin"}
    e05_fields = {"e05_from", "e05_pin"}
    int02_fields = {"int02_from", "int02_pin"}
    int01_fields = {"int01_from", "int01_pin"}
    int03_fields = {"int03_from", "int03_pin"}
    gap_fields = {"contract_gap_from", "contract_gap_pin", "contract_gap_product_revision"}
    eligibility_fields = {"eligibility_from", "eligibility_pin", "eligibility_product_revision"}
    text_fields = {"text_foundation_from", "text_foundation_pin"}
    audit_fields = {"text_foundation_audit_from", "text_foundation_audit_pin"}
    shared_fields = {"shared_quality_from", "shared_quality_pin"}
    catalog_fields = {"full_catalog_from", "full_catalog_pin"}
    multimodal_fields = {"multimodal_from", "multimodal_pin"}
    production_target_fields = {"production_target_from", "production_target_pin"}
    curriculum_fields = {"curriculum_enforcement_from", "curriculum_enforcement_pin",
                         "curriculum_enforcement_product_revision"}
    if curriculum_fields.intersection(target):
        if not curriculum_fields.issubset(target) or not production_target_fields.issubset(target):
            raise Blocked("Incomplete curriculum enforcement adoption configuration")
    media_fix_fields = {"curriculum_media_fix_from", "curriculum_media_fix_pin"}
    if media_fix_fields.intersection(target):
        if not media_fix_fields.issubset(target) or not curriculum_fields.issubset(target):
            raise Blocked("Incomplete curriculum media remediation adoption configuration")
    contract_fix_fields = {"curriculum_contract_fix_from", "curriculum_contract_fix_pin"}
    if contract_fix_fields.intersection(target):
        if not contract_fix_fields.issubset(target) or not media_fix_fields.issubset(target):
            raise Blocked("Incomplete current curriculum contract adoption configuration")
    image_semantic_fields = {"curriculum_image_semantic_from", "curriculum_image_semantic_pin"}
    if image_semantic_fields.intersection(target):
        if not image_semantic_fields.issubset(target) or not contract_fix_fields.issubset(target):
            raise Blocked("Incomplete canonical image semantic adoption configuration")
    demand_reconciliation_fields = {
        "curriculum_demand_reconciliation_from",
        "curriculum_demand_reconciliation_pin",
        "curriculum_demand_reconciliation_product_revision",
    }
    if demand_reconciliation_fields.intersection(target):
        if not demand_reconciliation_fields.issubset(target) or not image_semantic_fields.issubset(target):
            raise Blocked("Incomplete production demand reconciliation adoption configuration")
    demand_accounting_fix_fields = {
        "curriculum_demand_accounting_fix_from",
        "curriculum_demand_accounting_fix_pin",
    }
    if demand_accounting_fix_fields.intersection(target):
        if not demand_accounting_fix_fields.issubset(target) or not demand_reconciliation_fields.issubset(target):
            raise Blocked("Incomplete demand accounting correction adoption configuration")
    semantic_evidence_fix_fields = {
        "curriculum_semantic_evidence_fix_from",
        "curriculum_semantic_evidence_fix_pin",
    }
    if semantic_evidence_fix_fields.intersection(target):
        if not semantic_evidence_fix_fields.issubset(target) or not demand_accounting_fix_fields.issubset(target):
            raise Blocked("Incomplete semantic evidence binding adoption configuration")
    transfer_horizon_fix_fields = {
        "curriculum_transfer_horizon_fix_from",
        "curriculum_transfer_horizon_fix_pin",
    }
    if transfer_horizon_fix_fields.intersection(target):
        if not transfer_horizon_fix_fields.issubset(target) or not semantic_evidence_fix_fields.issubset(target):
            raise Blocked("Incomplete transfer horizon correction adoption configuration")
    if production_target_fields.intersection(target):
        if not production_target_fields.issubset(target) or not multimodal_fields.issubset(target):
            raise Blocked("Incomplete production target adoption configuration")
    if multimodal_fields.intersection(target):
        if not multimodal_fields.issubset(target) or not catalog_fields.issubset(target):
            raise Blocked("Incomplete multimodal Foundation adoption configuration")
    if catalog_fields.intersection(target):
        if not catalog_fields.issubset(target) or not shared_fields.issubset(target):
            raise Blocked("Incomplete full Foundation catalog adoption configuration")
    if shared_fields.intersection(target):
        if not shared_fields.issubset(target) or not audit_fields.issubset(target):
            raise Blocked("Incomplete shared Foundation quality adoption configuration")

    if audit_fields.intersection(target):
        if not audit_fields.issubset(target) or not text_fields.issubset(target):
            raise Blocked("Incomplete text Foundation audit adoption configuration")

    if text_fields.intersection(target):
        if not text_fields.issubset(target) or not eligibility_fields.issubset(target):
            raise Blocked("Incomplete TEXT-FIRST-FOUNDATION adoption configuration")

    if eligibility_fields.intersection(target):
        if not eligibility_fields.issubset(target) or not gap_fields.issubset(target):
            raise Blocked("Incomplete CONTENT-ELIGIBILITY-01 adoption configuration")
    if gap_fields.intersection(target):
        if not gap_fields.issubset(target):
            raise Blocked("Incomplete CONTENT-CONTRACT-GAP-01 adoption configuration")
        if not int03_fields.issubset(target):
            raise Blocked("CONTENT-CONTRACT-GAP-01 adoption requires INT-03 history configuration")
    if int03_fields.intersection(target):
        if not int03_fields.issubset(target):
            raise Blocked("Incomplete INT-03 adoption configuration")
        if not int01_fields.issubset(target):
            raise Blocked("INT-03 adoption requires INT-01 history configuration")
    if int01_fields.intersection(target):
        if not int01_fields.issubset(target):
            raise Blocked("Incomplete INT-01 adoption configuration")
        if not int02_fields.issubset(target):
            raise Blocked("INT-01 adoption requires INT-02 history configuration")
    if int02_fields.intersection(target):
        if not int02_fields.issubset(target):
            raise Blocked("Incomplete INT-02 adoption configuration")
        if not e05_fields.issubset(target):
            raise Blocked("INT-02 adoption requires E05 history configuration")
    if e05_fields.intersection(target):
        if not e05_fields.issubset(target):
            raise Blocked("Incomplete E05 adoption configuration")
        if not e04_fields.issubset(target):
            raise Blocked("E05 adoption requires E04 history configuration")
    if e04_fields.intersection(target):
        if not e04_fields.issubset(target):
            raise Blocked("Incomplete E04 adoption configuration")
        if not e03_fields.issubset(target):
            raise Blocked("E04 adoption requires E03 history configuration")
    if not fields.intersection(target):
        if e03_fields.intersection(target):
            raise Blocked("E03 adoption requires E02 history configuration")
        return dict.fromkeys(history, target)
    if not fields.issubset(target):
        raise Blocked("Incomplete E02 adoption configuration")
    adoption = valid_sha(target["e02_from"])
    pin = valid_sha(target["e02_pin"])
    revisions = target["e02_product_revisions"]
    if (not isinstance(revisions, list) or not revisions
            or len(set(revisions)) != len(revisions)):
        raise Blocked("Invalid E02 product revision configuration")
    for revision in revisions:
        valid_sha(revision)
    if adoption not in history:
        raise Blocked("E02 adoption SHA absent from verified main history")
    index = history.index(adoption)
    current = {**target, "pin": pin, "e02_active": True}
    result = {sha: (target if n < index else current) for n, sha in enumerate(history)}
    if e03_fields.intersection(target):
        if not e03_fields.issubset(target):
            raise Blocked("Incomplete E03 adoption configuration")
        adoption_e03 = valid_sha(target["e03_from"])
        pin_e03 = valid_sha(target["e03_pin"])
        if adoption_e03 not in history or history.index(adoption_e03) <= index:
            raise Blocked("E03 adoption SHA absent or out of order in verified main history")
        adopted = {**current, "pin": pin_e03, "e03_active": True}
        for sha in history[history.index(adoption_e03):]:
            result[sha] = adopted
        if e04_fields.intersection(target):
            adoption_e04 = valid_sha(target["e04_from"])
            pin_e04 = valid_sha(target["e04_pin"])
            if adoption_e04 not in history or history.index(adoption_e04) <= history.index(adoption_e03):
                raise Blocked("E04 adoption SHA absent or out of order in verified main history")
            adopted = {**adopted, "pin": pin_e04, "e04_active": True}
            for sha in history[history.index(adoption_e04):]:
                result[sha] = adopted
            if e05_fields.intersection(target):
                adoption_e05 = valid_sha(target["e05_from"])
                pin_e05 = valid_sha(target["e05_pin"])
                if adoption_e05 not in history or history.index(adoption_e05) <= history.index(adoption_e04):
                    raise Blocked("E05 adoption SHA absent or out of order in verified main history")
                adopted = {**adopted, "pin": pin_e05, "e05_active": True}
                for sha in history[history.index(adoption_e05):]:
                    result[sha] = adopted
                if int02_fields.intersection(target):
                    adoption_int02 = valid_sha(target["int02_from"])
                    pin_int02 = valid_sha(target["int02_pin"])
                    if adoption_int02 not in history or history.index(adoption_int02) <= history.index(adoption_e05):
                        raise Blocked("INT-02 adoption SHA absent or out of order in verified main history")
                    adopted = {**adopted, "pin": pin_int02, "int02_active": True}
                    for sha in history[history.index(adoption_int02):]:
                        result[sha] = adopted
                    if int01_fields.intersection(target):
                        adoption_int01 = valid_sha(target["int01_from"])
                        pin_int01 = valid_sha(target["int01_pin"])
                        if adoption_int01 not in history or history.index(adoption_int01) <= history.index(adoption_int02):
                            raise Blocked("INT-01 adoption SHA absent or out of order in verified main history")
                        adopted = {**adopted, "pin": pin_int01, "int01_active": True}
                        for sha in history[history.index(adoption_int01):]:
                            result[sha] = adopted
                        if int03_fields.intersection(target):
                            adoption_int03 = valid_sha(target["int03_from"])
                            pin_int03 = valid_sha(target["int03_pin"])
                            if adoption_int03 not in history or history.index(adoption_int03) <= history.index(adoption_int01):
                                raise Blocked("INT-03 adoption SHA absent or out of order in verified main history")
                            adopted = {**adopted, "pin": pin_int03, "int03_active": True}
                            for sha in history[history.index(adoption_int03):]:
                                result[sha] = adopted
                            if gap_fields.intersection(target):
                                boundary = valid_sha(target["contract_gap_from"])
                                pin_gap = valid_sha(target["contract_gap_pin"])
                                product = valid_sha(target["contract_gap_product_revision"])
                                if boundary not in history or history.index(boundary) <= history.index(adoption_int03):
                                    raise Blocked("Contract gap adoption SHA absent or out of order in verified main history")
                                if product in revisions:
                                    raise Blocked("Contract gap Product revision must be a distinct reviewed adoption")
                                adopted = {**adopted, "pin": pin_gap, "contract_gap_active": True,
                                           "e02_product_revisions": [*revisions, product]}
                                for sha in history[history.index(boundary):]:
                                    result[sha] = adopted
    if eligibility_fields.issubset(target):
        boundary = valid_sha(target["eligibility_from"])
        pin_eligibility = valid_sha(target["eligibility_pin"])
        product_eligibility = valid_sha(target["eligibility_product_revision"])
        if (boundary not in history or history.index(boundary) <= history.index(target["contract_gap_from"])
                or pin_eligibility == target["contract_gap_pin"]
                or product_eligibility in result[boundary]["e02_product_revisions"]):
            raise Blocked("Eligibility adoption SHA or pin invalid for verified main history")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin_eligibility, "eligibility_active": True,
                           "e02_product_revisions": [*result[sha]["e02_product_revisions"], product_eligibility]}
    if text_fields.issubset(target):
        boundary = valid_sha(target["text_foundation_from"])
        pin_text = valid_sha(target["text_foundation_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["eligibility_from"])
                or pin_text == target["eligibility_pin"]):
            raise Blocked("Text Foundation adoption SHA or pin invalid for verified main history")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin_text, "text_foundation_active": True}
    if audit_fields.issubset(target):
        boundary = valid_sha(target["text_foundation_audit_from"])
        pin = valid_sha(target["text_foundation_audit_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["text_foundation_from"])
                or pin == target["text_foundation_pin"]):
            raise Blocked("Text Foundation audit adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin":pin, "text_foundation_audit_active":True}
    if shared_fields.issubset(target):
        boundary = valid_sha(target["shared_quality_from"])
        pin = valid_sha(target["shared_quality_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["text_foundation_audit_from"])
                or pin == target["text_foundation_audit_pin"]):
            raise Blocked("Shared Foundation quality adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin":pin, "shared_quality_active":True}
    if catalog_fields.issubset(target):
        boundary = valid_sha(target["full_catalog_from"])
        pin = valid_sha(target["full_catalog_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["shared_quality_from"])
                or pin == target["shared_quality_pin"]):
            raise Blocked("Full Foundation catalog adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin":pin, "full_catalog_active":True}
    if multimodal_fields.issubset(target):
        boundary = valid_sha(target["multimodal_from"])
        pin = valid_sha(target["multimodal_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["full_catalog_from"])
                or pin == target["full_catalog_pin"]):
            raise Blocked("Multimodal Foundation adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin":pin, "multimodal_active":True}
    if production_target_fields.issubset(target):
        boundary = valid_sha(target["production_target_from"])
        pin = valid_sha(target["production_target_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["multimodal_from"])
                or pin == target["multimodal_pin"]):
            raise Blocked("Production target adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin":pin}
    if curriculum_fields.issubset(target):
        boundary = valid_sha(target["curriculum_enforcement_from"])
        pin = valid_sha(target["curriculum_enforcement_pin"])
        product = valid_sha(target["curriculum_enforcement_product_revision"])
        if (boundary not in history or history.index(boundary) <= history.index(target["production_target_from"])
                or pin == target["production_target_pin"]
                or product in result[boundary]["e02_product_revisions"]):
            raise Blocked("Curriculum enforcement adoption SHA, pin or Product revision invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_enforcement_active": True,
                           "e02_product_revisions": [*result[sha]["e02_product_revisions"], product]}
    if media_fix_fields.issubset(target):
        boundary = valid_sha(target["curriculum_media_fix_from"])
        pin = valid_sha(target["curriculum_media_fix_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_enforcement_from"])
                or pin == target["curriculum_enforcement_pin"]):
            raise Blocked("Curriculum media remediation adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_media_fix_active": True}
    if contract_fix_fields.issubset(target):
        boundary = valid_sha(target["curriculum_contract_fix_from"])
        pin = valid_sha(target["curriculum_contract_fix_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_media_fix_from"])
                or pin == target["curriculum_media_fix_pin"]):
            raise Blocked("Current curriculum contract adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_contract_fix_active": True}
    if image_semantic_fields.issubset(target):
        boundary = valid_sha(target["curriculum_image_semantic_from"])
        pin = valid_sha(target["curriculum_image_semantic_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_contract_fix_from"])
                or pin == target["curriculum_contract_fix_pin"]):
            raise Blocked("Canonical image semantic adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_image_semantic_active": True}
    if demand_reconciliation_fields.issubset(target):
        boundary = valid_sha(target["curriculum_demand_reconciliation_from"])
        pin = valid_sha(target["curriculum_demand_reconciliation_pin"])
        product = valid_sha(target["curriculum_demand_reconciliation_product_revision"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_image_semantic_from"])
                or pin == target["curriculum_image_semantic_pin"]
                or product in result[boundary]["e02_product_revisions"]):
            raise Blocked("Production demand reconciliation adoption SHA, pin or Product revision invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_demand_reconciliation_active": True,
                           "e02_product_revisions": [*result[sha]["e02_product_revisions"], product]}
    if demand_accounting_fix_fields.issubset(target):
        boundary = valid_sha(target["curriculum_demand_accounting_fix_from"])
        pin = valid_sha(target["curriculum_demand_accounting_fix_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_demand_reconciliation_from"])
                or pin == target["curriculum_demand_reconciliation_pin"]):
            raise Blocked("Demand accounting correction adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_demand_accounting_fix_active": True}
    if semantic_evidence_fix_fields.issubset(target):
        boundary = valid_sha(target["curriculum_semantic_evidence_fix_from"])
        pin = valid_sha(target["curriculum_semantic_evidence_fix_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_demand_accounting_fix_from"])
                or pin == target["curriculum_demand_accounting_fix_pin"]):
            raise Blocked("Semantic evidence binding adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_semantic_evidence_fix_active": True}
    if transfer_horizon_fix_fields.issubset(target):
        boundary = valid_sha(target["curriculum_transfer_horizon_fix_from"])
        pin = valid_sha(target["curriculum_transfer_horizon_fix_pin"])
        if (boundary not in history or history.index(boundary) <= history.index(target["curriculum_semantic_evidence_fix_from"])
                or pin == target["curriculum_semantic_evidence_fix_pin"]):
            raise Blocked("Transfer horizon correction adoption SHA or pin invalid")
        for sha in history[history.index(boundary):]:
            result[sha] = {**result[sha], "pin": pin, "curriculum_transfer_horizon_fix_active": True}
    return result


def historical_log_records(data, attempt):
    """Read only the central job's structured records; never emit raw log text."""
    limit = 32 * 1024 * 1024
    records = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            size = 0
            found = False
            for member in archive.infolist():
                name = member.filename
                if not re.fullmatch(r"[0-9]+_(?:central-private-verification _ )?verify-private-revisions\.txt", name):
                    continue
                found = True
                size += member.file_size
                if size > limit:
                    raise Blocked("Historical log contents exceed safety limit")
                with archive.open(member) as stream:
                    for line in stream:
                        if b'"source_sha"' not in line or b'"outcome"' not in line:
                            continue
                        try:
                            prefix, body = line.split(b"{", 1)
                            timestamp = prefix.decode().strip()
                            if evidence_time(timestamp) is None:
                                continue
                            record = json.loads(b"{" + body)
                            keys = ("repository", "source_sha", "workflow_sha", "pin", "suite", "outcome")
                            records.append({**{key: record[key] for key in keys},
                                            "timestamp": timestamp, "attempt": attempt,
                                            **({"verification": record["verification"]}
                                               if "verification" in record else {})})
                        except (ValueError, KeyError, TypeError):
                            continue
            if not found:
                raise Blocked("Central historical job log unavailable")
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
        raise Blocked("Historical log archive unavailable; details redacted") from None
    return records


def evidence_time(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z", value):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def historical_declared_pins(target, history, public_history):
    """Documented source pin intervals are distinct from required CI compatibility."""
    boundaries = target.get("historical_pins")
    if boundaries is None:
        return dict.fromkeys(history, None)
    if not isinstance(boundaries, list) or not boundaries:
        raise Blocked("Invalid historical pin boundaries")
    pairs = list(boundaries)
    for name in ("e02", "e03", "e04", "e05", "int02", "int01", "int03", "contract_gap", "eligibility", "text_foundation", "text_foundation_audit", "shared_quality", "full_catalog", "multimodal", "production_target", "curriculum_enforcement", "curriculum_media_fix", "curriculum_contract_fix", "curriculum_image_semantic", "curriculum_demand_reconciliation", "curriculum_demand_accounting_fix", "curriculum_semantic_evidence_fix", "curriculum_transfer_horizon_fix"):
        if f"{name}_from" in target:
            pairs.append([target[f"{name}_from"], target.get(f"{name}_pin")])
    previous = -1
    result = {}
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2:
            raise Blocked("Invalid historical pin boundary")
        boundary, pin = map(valid_sha, pair)
        if boundary not in history or history.index(boundary) <= previous:
            raise Blocked("Historical pin boundary absent or out of order in verified main history")
        if pin not in public_history:
            raise Blocked("Historical Engine pin absent from verified public history")
        index = history.index(boundary)
        if previous < 0 and index != 0:
            raise Blocked("Historical pin boundaries do not cover migration baseline")
        for sha in history[index:]:
            result[sha] = pin
        previous = index
    if boundaries[-1][1] != target["pin"]:
        raise Blocked("Historical pin boundaries do not reach F01 compatibility pin")
    f01_from = target.get("f01_from")
    if f01_from is not None and (valid_sha(f01_from) not in history
            or history.index(f01_from) > history.index(boundaries[-1][0])):
        raise Blocked("F01 schema adoption absent or out of order in verified main history")
    return result


def historical_status(api, repo, sha, suite, item, creator, public_history):
    """Validate a status against the originating immutable workflow and execution log."""
    description = item.get("description")
    match = re.fullmatch(STATUS_PATTERN,
                         description) if isinstance(description, str) else None
    url = item.get("target_url")
    run_match = (re.fullmatch(rf"https://github\.com/{re.escape(CONFIG['owner'])}/english-action/actions/runs/([1-9][0-9]*)", url)
                 if isinstance(url, str) else None)
    run_id = run_match[1] if run_match else None
    timestamp = evidence_time(item.get("created_at"))
    outcome, workflow, pin = match.groups() if match else (None, None, None)

    def gap(classification, reason):
        return classification, pin, None, {"reason": reason, "workflow_sha": workflow,
            "run_id": run_id, "status_timestamp": item["created_at"] if timestamp else None}

    if match is None:
        return gap("INVALID_ATTRIBUTION", "MALFORMED_DESCRIPTION")
    if (not isinstance(item.get("creator"), dict) or run_id is None
            or trusted_outcome(item, pin, creator, workflow) != outcome or timestamp is None):
        return gap("INVALID_ATTRIBUTION", "STATUS_INTEGRITY")
    if item.get("url") != f"https://api.github.com/repos/{CONFIG['owner']}/{repo}/statuses/{sha}":
        return gap("INVALID_ATTRIBUTION", "SOURCE_MISMATCH")
    if not {workflow, pin} <= public_history:
        return gap("INVALID_ATTRIBUTION", "UNKNOWN_PUBLIC_REVISION")
    config = api.workflow_config(workflow)
    if config is None:
        return gap("UNVERIFIED", "WORKFLOW_CONFIG_UNAVAILABLE")
    configured = config.get("targets") if isinstance(config, dict) else None
    configured = configured.get(repo) if isinstance(configured, dict) else None
    if not isinstance(configured, dict) or not isinstance(configured.get("suites"), list):
        return gap("INVALID_ATTRIBUTION", "INVALID_WORKFLOW_CONFIG")
    pins = {value for key, value in configured.items()
            if (key == "pin" or key.endswith("_pin")) and isinstance(value, str)}
    if pin not in pins or suite not in configured["suites"]:
        return gap("INVALID_ATTRIBUTION", "WORKFLOW_CONTRACT_MISMATCH")
    run = api.historical_run(run_id)
    if run is None:
        return gap("UNVERIFIED", "RUN_UNAVAILABLE")
    meta = run.get("meta", {})
    if (not isinstance(meta, dict) or meta.get("id") != int(run_id) or meta.get("head_sha") != workflow
            or meta.get("head_branch") != "main"
            or meta.get("path") not in {".github/workflows/central-private-ci.yml",
                                       ".github/workflows/python-quality.yml"}
            or meta.get("event") not in {"push", "schedule", "workflow_dispatch"}):
        return gap("INVALID_ATTRIBUTION", "RUN_IDENTITY_MISMATCH")
    if outcome == "RUNNING":
        # Pending is not proof of execution or a terminal outcome.
        return "RUNNING", pin, None, None
    if meta.get("status") != "completed" or not isinstance(meta.get("run_attempt"), int):
        return gap("UNVERIFIED", "RUN_NOT_COMPLETE")
    expected = {"repository": f"{CONFIG['owner']}/{repo}", "source_sha": sha,
                "workflow_sha": workflow, "pin": pin, "suite": suite, "outcome": outcome}
    matching = []
    for record in run.get("records", []):
        if not all(record.get(key) == value for key, value in expected.items()):
            continue
        logged_at = evidence_time(record.get("timestamp"))
        attempt = record.get("attempt")
        if (logged_at is not None and isinstance(attempt, int)
                and 1 <= attempt <= meta["run_attempt"]
                # Status creation precedes record(); allow bounded API/runner clock skew.
                and abs((logged_at - timestamp).total_seconds()) <= 60):
            matching.append((abs((logged_at - timestamp).total_seconds()), record))
    if not matching:
        if run.get("unavailable_attempts"):
            return gap("UNVERIFIED", "EXECUTION_LOG_UNAVAILABLE")
        return gap("INVALID_ATTRIBUTION", "EXECUTION_RECORD_MISMATCH")
    record = min(matching, key=lambda pair: pair[0])[1]
    if outcome in {"FULL_PASS", "SCOPED_PASS", "REUSED_VERIFIED"}:
        manifest = record.get("verification")
        if (config.get("verification_evidence_version") != 1
                or not isinstance(manifest, dict)
                or manifest.get("attempt") != record["attempt"]
                or manifest.get("baseline_sha") != configured.get("verification_baseline")
                or meta.get("path") != ".github/workflows/central-private-ci.yml"
                or (meta.get("head_repository") or {}).get("full_name") != f"{CONFIG['owner']}/english-action"):
            return gap("INVALID_ATTRIBUTION", "VERIFICATION_MANIFEST_MISMATCH")
    return outcome, pin, {**expected, "status_context": CONTEXT + suite,
                          "status_creator": creator, "status_state": item["state"],
                          "status_timestamp": item["created_at"], "execution_timestamp": record["timestamp"],
                          "diagnostic_run": url, "run_attempt": record["attempt"],
                          **({"verification": record["verification"]}
                             if outcome in {"FULL_PASS", "SCOPED_PASS", "REUSED_VERIFIED"} else {})}, None


def historical_audit(api, repo, target, history, creator, workflow_sha):
    targets = revision_targets(target, history)
    public_history = api.public_history(workflow_sha)
    declared = historical_declared_pins(target, history, public_history)
    counts = dict.fromkeys(("trusted_pass_suites", "failed_suites", "historical_blocked_suites",
                            "trusted_pass_statuses", "trusted_fail_statuses", "trusted_blocked_statuses",
                            "scoped_statuses", "reused_statuses",
                            "blocked_suites", "incomplete_suites", "invalid_attribution_suites",
                            "missing_evidence_suites", "missing_status_suites", "unverified_suites", "other_pin_evidence_suites",
                            "wrong_pin_only_suites", "compatibility_passed_suites",
                            "compatibility_failed_suites", "compatibility_not_verified"), 0)
    for sha in history[:-1]:
        statuses = api.statuses(repo, sha)
        for suite in target["suites"]:
            items = [item for item in statuses if item.get("context") == CONTEXT + suite]
            required_pin = targets[sha]["pin"]
            outcomes, evidence_pins = set(), set()
            invalid = unverified = False
            compatible = None
            for item in items:
                outcome, pin, evidence, gap = historical_status(api, repo, sha, suite, item, creator, public_history)
                if evidence is not None and outcome in {"FULL_PASS", "SCOPED_PASS", "REUSED_VERIFIED"}:
                    from private_evidence import manifest_valid
                    if not manifest_valid(evidence.get("verification"), suite, targets[sha], outcome):
                        outcome, evidence = "UNVERIFIED", None
                # Statuses are newest first; newer evidence under a different pin
                # cannot erase the original execution or supersede this contract.
                if pin == required_pin and compatible is None:
                    compatible = outcome
                invalid |= outcome == "INVALID_ATTRIBUTION"
                unverified |= outcome == "UNVERIFIED"
                if gap is not None:
                    print(json.dumps({"kind": "HISTORICAL_EVIDENCE_GAP",
                                      "repository": f"{CONFIG['owner']}/{repo}", "source_sha": sha,
                                      "suite": suite, "pin": pin, "required_pin": required_pin,
                                      "classification": outcome, **gap}, sort_keys=True), flush=True)
                if evidence is not None:
                    outcomes.add(outcome)
                    evidence_pins.add(pin)
                    counts[{"PASS": "trusted_pass_statuses", "FULL_PASS": "trusted_pass_statuses",
                            "SCOPED_PASS": "scoped_statuses", "REUSED_VERIFIED": "reused_statuses",
                            "FAIL": "trusted_fail_statuses", "BLOCKED": "trusted_blocked_statuses"}[outcome]] += 1
                    print(json.dumps({"kind": "HISTORICAL_TEST_FAILURE" if outcome == "FAIL"
                                      else "HISTORICAL_EXECUTION", **evidence,
                                      "declared_pin": declared[sha], "required_pin": required_pin},
                                     sort_keys=True), flush=True)
            missing = not items or not outcomes and not invalid and not unverified
            other_pin = bool(evidence_pins - {required_pin})
            wrong_pin_only = other_pin and required_pin not in evidence_pins
            compatibility = ("FULL_PASS" if compatible == "FULL_PASS" else
                             compatible if compatible in {"PASS", "FAIL"} else "COMPATIBILITY_NOT_VERIFIED")
            blocked = compatible == "BLOCKED"
            incomplete = invalid or unverified or missing or (compatibility == "COMPATIBILITY_NOT_VERIFIED" and not blocked)
            for key, value in {
                "trusted_pass_suites": bool(outcomes & {"PASS", "FULL_PASS"}), "failed_suites": "FAIL" in outcomes,
                "historical_blocked_suites": "BLOCKED" in outcomes, "blocked_suites": blocked,
                "incomplete_suites": incomplete, "invalid_attribution_suites": invalid,
                "missing_evidence_suites": missing, "missing_status_suites": not items, "unverified_suites": unverified,
                "other_pin_evidence_suites": other_pin, "wrong_pin_only_suites": wrong_pin_only,
                "compatibility_passed_suites": compatibility in {"PASS", "FULL_PASS"},
                "compatibility_failed_suites": compatibility == "FAIL",
                "compatibility_not_verified": compatibility == "COMPATIBILITY_NOT_VERIFIED",
            }.items():
                counts[key] += int(value)
            print(json.dumps({"kind": "HISTORICAL_SUITE_EVIDENCE",
                              "repository": f"{CONFIG['owner']}/{repo}", "source_sha": sha,
                              "suite": suite, "declared_pin": declared[sha], "required_pin": required_pin,
                              "execution_outcomes": sorted(outcomes), "execution_pins": sorted(evidence_pins),
                              "compatibility": compatibility, "invalid_attribution": invalid,
                              "missing_evidence": missing, "missing_status": not items, "unverified": unverified,
                              "wrong_pin_only": wrong_pin_only}, sort_keys=True), flush=True)
    result = ("BLOCKED" if counts["blocked_suites"] else "INCOMPLETE" if counts["incomplete_suites"] else
              "FAIL" if counts["failed_suites"] else "PASS")
    print(json.dumps({"kind": "HISTORICAL_COMPATIBILITY_AUDIT",
                      "repository": f"{CONFIG['owner']}/{repo}",
                      "workflow_sha": workflow_sha, "pin": target["pin"],
                      "pins": sorted({entry["pin"] for entry in targets.values()}),
                      "outcome": result, "status": "HISTORICAL_" + result,
                      "historical_revisions": len(history) - 1, **counts},
                     sort_keys=True), flush=True)
    return result


def select_work(api, repo, target, manual_sha, creator, *, history=None, workflow_sha=None):
    history = api.history(repo, target) if history is None else history
    targets = revision_targets(target, history)
    if manual_sha:
        valid_sha(manual_sha)
        if manual_sha not in history:
            raise Blocked("Manual SHA must belong to main at/after migration baseline")
        return [(manual_sha, target["suites"])]
    # Only the immutable current head is eligible for automatic execution.
    # Historical evidence is inspected separately; exact-SHA dispatch is explicit.
    latest = history[-1]
    done = completed_suites(api.statuses(repo, latest), targets[latest], creator, workflow_sha)
    pending = [suite for suite in target["suites"] if suite not in done]
    return [(latest, pending)] if pending else []


def lock_revisions(api, repo, target, *, history=None):
    """Only enforce newer Owner decisions on descendants of their adoption SHA."""
    baseline = target.get("lock_from")
    if baseline is None:
        return frozenset()
    valid_sha(baseline)
    history = api.history(repo, target) if history is None else history
    if baseline not in history:
        raise Blocked("Contract lock adoption SHA absent from verified main history")
    return frozenset(history[history.index(baseline):])


def clean_env():
    # Private commands have no API credentials, and cannot persist git auth.
    return {key: value for key, value in os.environ.items()
            if not any(word in key.upper() for word in
                       ("TOKEN", "PRIVATE_KEY", "SECRET", "PASSWORD"))
            and not key.startswith("GIT_CONFIG_")
            and key not in {"GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_PATH",
                            "GITHUB_STEP_SUMMARY", "GITHUB_STATE"}}


def command(args, cwd, env=None, timeout=600, *, test_counts=None, expected_tests=None):
    if expected_tests is not None and test_counts is None:
        raise Blocked("Mandatory unittest count requires summary collection")
    try:
        # Only unittest's numeric terminal summary may leave private scratch.
        # All stdout and the raw diagnostic bytes remain redacted.
        with tempfile.TemporaryFile() as diagnostics:
            result = subprocess.run(args, cwd=cwd, env=clean_env() if env is None else env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=(diagnostics if test_counts is not None
                                            else subprocess.DEVNULL),
                                    timeout=timeout, check=False)
            if test_counts is not None:
                diagnostics.seek(0, os.SEEK_END)
                diagnostics.seek(max(0, diagnostics.tell() - 4096))
                tail = diagnostics.read()
                totals = re.findall(rb"(?m)^Ran ([0-9]{1,12}) tests? in [0-9.]+s\r?$", tail)
                if not totals:
                    raise Blocked("Test discovery summary unavailable; details redacted")
                total = int(totals[-1])
                if total == 0 or (expected_tests is not None and total != expected_tests):
                    raise Blocked("Unexpected unittest discovery count; details redacted")
                if expected_tests is not None:
                    # Require one complete terminal unittest summary, not a
                    # stray discovery count or an arbitrary diagnostic counter.
                    summary = re.search(
                        rb"(?m)^Ran [0-9]{1,12} tests? in [0-9]+(?:\.[0-9]+)?s\r?\n"
                        rb"(?:\r?\n)*(OK|FAILED)(?: \(([^\r\n]+)\))?\s*\Z", tail)
                    if len(totals) != 1 or summary is None:
                        raise Blocked("Incomplete unittest summary; details redacted")
                    counters = {}
                    for field in (summary[2] or b"").split(b", ") if summary[2] else ():
                        match = re.fullmatch(
                            rb"(skipped|failures|errors|expected failures|unexpected successes)=([0-9]{1,12})",
                            field)
                        if match is None or match[1] in counters:
                            raise Blocked("Invalid unittest summary; details redacted")
                        counters[match[1]] = int(match[2])
                    test_counts.append({"tests": total, **{
                        key.decode(): counters.get(key, 0)
                        for key in (b"skipped", b"failures", b"errors")}})
                    if summary[1] != b"OK" or any(counters.values()):
                        return False
                else:
                    skipped = re.findall(rb"skipped=([0-9]{1,12})", tail)
                    failures = re.findall(rb"failures=([0-9]{1,12})", tail)
                    errors = re.findall(rb"errors=([0-9]{1,12})", tail)
                    test_counts.append({"tests": total,
                                        "skipped": int(skipped[-1]) if skipped else 0,
                                        "failures": int(failures[-1]) if failures else 0,
                                        "errors": int(errors[-1]) if errors else 0})
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        raise Blocked("Command unavailable or timed out; details redacted") from None


def grouped_command(python, cwd, env, start, mandatory):
    """Execute the full integration discovery once with strict group accounting."""
    fields = {"discovered", "executed", "passed", "failed", "skipped",
              "errored", "expected_failures", "unexpected_successes"}
    args = [str(python), "-c",
            "import runpy,sys;runpy.run_path(sys.argv.pop(1),run_name='__main__')",
            str(ROOT / "grouped_unittest.py"), start, json.dumps(mandatory)]
    try:
        with tempfile.TemporaryFile() as diagnostics:
            result = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                                    stderr=diagnostics, timeout=600, check=False)
            diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, diagnostics.tell() - 16384))
            lines = diagnostics.read().splitlines()
        prefix = b"CENTRAL_GROUPED_RESULT "
        summaries = [line[len(prefix):] for line in lines if line.startswith(prefix)]
        if len(summaries) != 1 or not lines[-1].startswith(prefix):
            raise Blocked("Grouped unittest execution evidence unavailable; details redacted")
        counts = json.loads(summaries[0])
        if set(counts) != {"integration", "mandatory"} or len(counts["mandatory"]) != len(mandatory):
            raise ValueError
        def complete(row, expected=None):
            return (set(row) == fields and all(type(v) is int and v >= 0 for v in row.values())
                    and row["discovered"] > 0 and row["discovered"] == row["executed"]
                    and (expected is None or row["discovered"] == expected)
                    and sum(row[k] for k in fields - {"discovered", "executed"}) == row["executed"])
        total, groups = counts["integration"], counts["mandatory"]
        if (not complete(total)
                or not all(complete(row, expected) for row, (_, expected) in zip(groups, mandatory))
                or any(sum(row[k] for row in groups) > total[k] for k in fields)):
            raise ValueError
        passed = (not any(total[k] for k in ("failed", "errored", "unexpected_successes"))
                  and all(row["passed"] == row["discovered"] for row in groups))
        if result.returncode != (0 if passed else 1):
            raise Blocked("Grouped unittest exit and outcomes disagree; details redacted")
        return passed, counts
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        raise Blocked("Invalid grouped unittest evidence; details redacted") from None


def checkout(repo, sha, path, token=None, *, history=False):
    path.mkdir()
    env = clean_env()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        encoded = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                   GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + encoded)
    for args in (["git", "init", "--quiet"],
                 ["git", "remote", "add", "origin", f"https://github.com/{CONFIG['owner']}/{repo}.git"],
                 ["git", "fetch", "--quiet", *([] if history else ["--depth=1"]), "origin", sha],
                 ["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"]):
        if not command(args, path, env=env):
            raise Blocked("Exact-SHA checkout failed; details redacted")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path,
                                     env=clean_env(), text=True).strip()
    if actual != sha:
        raise Blocked("Checkout identity mismatch")


def mandatory_group_counts(target):
    """Exact adoption-specific mandatory private unittest counts."""
    curriculum_count = (86 if target.get("curriculum_transfer_horizon_fix_active")
                        else 84 if target.get("curriculum_semantic_evidence_fix_active")
                        else 76 if target.get("curriculum_demand_accounting_fix_active")
                        else 69 if target.get("curriculum_demand_reconciliation_active")
                        else 55 if target.get("curriculum_image_semantic_active")
                        else 44 if target.get("curriculum_contract_fix_active")
                        else 30 if target.get("curriculum_media_fix_active") else 23)
    groups = (
        ("E02", "e02_active", 12 if target.get("eligibility_active") else
         11 if target.get("contract_gap_active") else 8),
        ("E03", "e03_active", 21), ("E04", "e04_active", 21),
        ("E05", "e05_active", 23), ("INT-02", "int02_active", 6),
        ("INT-01", "int01_active", 12), ("INT-03", "int03_active", 18),
        ("ELIGIBILITY", "eligibility_active", 6),
        ("CURRICULUM", "curriculum_enforcement_active", curriculum_count),
    )
    return {group: count for group, flag, count in groups if target.get(flag)}


def verify(repo, sha, target, suite, token):
    f01_active = target.get("f01_active", True)
    with tempfile.TemporaryDirectory(prefix="central-ci-", dir=os.environ["RUNNER_TEMP"]) as tmp:
        root = Path(tmp)
        source, engine = root / "source", root / "engine"
        if repo == "english-content" and suite == "content-quality" and target.get("eligibility_active"):
            # Immutable cohort qualification verifies historical artifact bytes
            # and ancestry. Keep other checkouts shallow and credentials ephemeral.
            checkout(repo, sha, source, token, history=True)
        else:
            checkout(repo, sha, source, token)
        checkout("english-action", target["pin"], engine)
        if suite == "content-quality" and f01_active:
            schema_root = source / "schemas"
            regression = engine / "tests" / "english-content" / "test_source_bindings.py"
            if not schema_root.is_dir() or schema_root.is_symlink():
                raise Blocked("Actual consumer schemas unavailable; details redacted")
            if not regression.is_file():
                raise Blocked("Pinned Engine F01 regression unavailable; details redacted")
        product_roots = {}
        if repo == "english-content" and suite == "content-quality" and target.get("e02_active"):
            required = ["foundation_authority.py", "test_foundation_recipe_authority.py"]
            if target.get("e03_active"):
                required.extend(("exam_authority.py", "test_exam_composition.py"))
            if target.get("e04_active"):
                required.append("test_audio_alignment.py")
            if target.get("e05_active"):
                required.append("test_structured_facts.py")
            if target.get("int02_active"):
                required.append("test_diagnostic_limits.py")
            if target.get("int01_active"):
                required.append("test_answer_ownership.py")
            if target.get("int03_active"):
                required.append("test_canonical_answer_compatibility.py")
            integration = source / "tests" / "integration"
            if (source / "tests").is_symlink() or integration.is_symlink():
                raise Blocked("Required version-bound private integration unavailable; details redacted")
            for filename in required:
                regression_path = integration / filename
                if not regression_path.is_file() or regression_path.is_symlink():
                    raise Blocked("Required version-bound private integration unavailable; details redacted")
            if target.get("eligibility_active"):
                for path in (source / "tools" / "factory_n2_eligibility.py",
                             integration / "test_factory_n2_eligibility.py",
                             engine / "tests" / "test_factory_n2_eligibility.py"):
                    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                        raise Blocked("Required eligibility implementation or regression unavailable; details redacted")
            if target.get("text_foundation_active"):
                for path in (source / "tools" / "factory_evidence.py",
                             source / "tools" / "factory_text.py",
                             source / "tools" / "foundation_authority.py",
                             integration / "test_text_foundation.py",
                             engine / "english_action" / "content" / "foundation_text.py"):
                    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                        raise Blocked("Required text Foundation implementation unavailable; details redacted")
            if target.get("shared_quality_active"):
                path = engine / "tests" / "test_shared_foundation_eligibility.py"
                if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                    raise Blocked("Required shared Foundation quality regression unavailable; details redacted")
            if target.get("full_catalog_active"):
                for path in (integration / "test_foundation_catalog.py",
                             engine / "tests" / "test_foundation_text_responses.py"):
                    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                        raise Blocked("Required full Foundation catalog regression unavailable; details redacted")
            if target.get("multimodal_active"):
                path = integration / "test_multimodal_foundation.py"
                if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                    raise Blocked("Required multimodal Foundation regression unavailable; details redacted")
            if target.get("curriculum_enforcement_active"):
                for path in (integration / "test_curriculum_contract.py",
                             source / "tools" / "foundation_authority.py",
                             engine / "english_action" / "content" / "foundation_authority.py"):
                    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                        raise Blocked("Required curriculum enforcement implementation unavailable; details redacted")
            if target.get("curriculum_contract_fix_active"):
                path = integration / "current_catalog_cases.py"
                if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                    raise Blocked("Required current R02 catalog fixtures unavailable; details redacted")
            if target.get("curriculum_demand_reconciliation_active"):
                path = source / "data" / "reviews" / "content-foundation" / "content-bank-plan-01" / "foundation-44-r02-adoption.json"
                if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
                    raise Blocked("Required R02 adoption artifact unavailable; details redacted")
            for n, revision in enumerate(target["e02_product_revisions"]):
                product = root / f"product-authority-{n}"
                checkout("english", valid_sha(revision), product, token)
                product_roots[revision] = str(product)
        # A venv for every suite avoids pin/dependency bleed between consumers.
        python = root / "venv/bin/python"
        for args in ([sys.executable, "-m", "venv", str(root / "venv")],
                     [str(python), "-m", "pip", "install", "--disable-pip-version-check",
                      "--no-input", str(engine)]):
            if not command(args, root):
                raise Blocked("Pinned tool installation failed; details redacted")
        env = clean_env()
        env.pop("ENGLISH_PRODUCT_AUTHORITY_ROOTS", None)
        if suite == "content-quality":
            env.pop("ENGLISH_CONTENT_SCHEMA_ROOT", None)
        env["RUNNER_TEMP"] = str(root)
        regression_command = None
        e02_command = None
        e03_command = None
        e04_command = None
        e05_command = None
        int02_command = None
        int01_command = None
        int03_command = None
        private_command = None
        eligibility_command = None
        curriculum_command = None
        if suite == "spec-validation":
            spec_command = [str(python), "-m", "english_action.english.spec_validate",
                            "--root", str(source)]
            if target.get("product_lock_active"):
                spec_command.append("--product-locks")
            commands = [spec_command]
        elif suite == "content-quality":
            commands = [
                [str(python), "-m", "english_action.content.cli", "schemas-check", "--schemas", "schemas"],
                [str(python), "-m", "unittest", "discover", "-s", str(engine / "tests"), "-p", "test_*.py", "-v"],
            ]
            if f01_active:
                regression_command = [str(python), "-m", "unittest", "discover",
                                      "-s", str(regression.parent), "-p", regression.name, "-v"]
                commands.append(regression_command)
            if repo == "english-content" and target.get("e02_active"):
                e02_command = [str(python), "-m", "unittest", "discover",
                               "-s", "tests/integration", "-p", "test_foundation_recipe_authority.py", "-v"]
                commands.append(e02_command)
            if repo == "english-content" and target.get("e03_active"):
                e03_command = [str(python), "-m", "unittest", "discover",
                               "-s", "tests/integration", "-p", "test_exam_composition.py", "-v"]
                commands.append(e03_command)
            if repo == "english-content" and target.get("e04_active"):
                e04_command = [str(python), "-m", "unittest", "discover",
                               "-s", "tests/integration", "-p", "test_audio_alignment.py", "-v"]
                commands.append(e04_command)
            if repo == "english-content" and target.get("e05_active"):
                e05_command = [str(python), "-m", "unittest", "discover",
                               "-s", "tests/integration", "-p", "test_structured_facts.py", "-v"]
                commands.append(e05_command)
            if repo == "english-content" and target.get("int02_active"):
                int02_command = [str(python), "-m", "unittest", "discover",
                                 "-s", "tests/integration", "-p", "test_diagnostic_limits.py", "-v"]
                commands.append(int02_command)
            if repo == "english-content" and target.get("int01_active"):
                int01_command = [str(python), "-m", "unittest", "discover",
                                 "-s", "tests/integration", "-p", "test_answer_ownership.py", "-v"]
                commands.append(int01_command)
            if repo == "english-content" and target.get("int03_active"):
                int03_command = [str(python), "-m", "unittest", "discover",
                                 "-s", "tests/integration", "-p", "test_canonical_answer_compatibility.py", "-v"]
                commands.append(int03_command)
            if repo == "english-content" and target.get("eligibility_active"):
                eligibility_command = [str(python), "-m", "unittest", "discover",
                                       "-s", "tests/integration", "-p", "test_factory_n2_eligibility.py", "-v"]
                commands.append(eligibility_command)
            if repo == "english-content" and target.get("curriculum_enforcement_active"):
                curriculum_command = [str(python), "-m", "unittest", "discover",
                                      "-s", "tests/integration", "-p", "test_curriculum_contract.py", "-v"]
                commands.append(curriculum_command)
            private_command = [str(python), "-m", "unittest", "discover",
                               "-s", "tests/integration", "-p", "test_*.py", "-v"]
            commands.append(private_command)
        elif suite == "spawn-draft":
            commands = [
                [str(python), "-m", "unittest", "discover", "-s", str(engine / "tests"), "-p", "test_spawn.py", "-v"],
                ["bash", str(ROOT / "spawn-gate.sh")],
            ]
            env["PATH"] = str(python.parent) + os.pathsep + env["PATH"]
        else:
            raise Blocked("Unknown suite")
        # Separate F01 uses the real schema environment; its semantics differ
        # from the generic public Engine discovery. The private subsets and
        # full integration share the same interpreter, cwd and authority roots.
        required_counts = mandatory_group_counts(target)
        mandatory = [(group, args, required_counts[group]) for group, args in (
            ("E02", e02_command), ("E03", e03_command), ("E04", e04_command), ("E05", e05_command),
            ("INT-02", int02_command), ("INT-01", int01_command), ("INT-03", int03_command),
            ("ELIGIBILITY", eligibility_command), ("CURRICULUM", curriculum_command),
        ) if args is not None]
        private_env = ({**env, "ENGLISH_PRODUCT_AUTHORITY_ROOTS": json.dumps(product_roots)}
                       if product_roots else env)
        grouped = bool(target.get("group_private") and mandatory and private_command)
        if grouped:
            commands = [args for args in commands if args is not private_command
                        and not any(args is subset for _, subset, _ in mandatory)]
        # Current-head evidence routing executes the same existing commands,
        # skipping only complete, authenticated, input-equivalent obligations.
        plan = target.get("_plan")
        if plan is not None:
            return verify_planned(plan, python, source, env, private_env, commands,
                                  regression_command, private_command, mandatory)
        # Execute every check, preserving failure even if a subsequent check passes.
        counts = []
        outcomes = [command(
            args, source,
            env=({**env, "ENGLISH_CONTENT_SCHEMA_ROOT": str(schema_root)}
                 if args is regression_command else private_env
                 if args is private_command or any(args is subset for _, subset, _ in mandatory)
                 else env),
            test_counts=counts if args[1:3] == ["-m", "unittest"] else None,
            expected_tests=(9 if args is regression_command else
                            next((expected for _, subset, expected in mandatory
                                  if args is subset), None)),
        ) for args in commands]
        grouped_counts = None
        if grouped:
            ok, grouped_counts = grouped_command(
                python, source, private_env, private_command[5],
                [(args[7], expected) for _, args, expected in mandatory])
            outcomes.append(ok)
            total = grouped_counts["integration"]
            counts.append({"tests": total["executed"], "skipped": total["skipped"],
                           "failures": total["failed"], "errors": total["errored"]})
        if counts:
            print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                              "source_sha": sha, "workflow_sha": os.environ["GITHUB_SHA"],
                              "pin": target["pin"], "suite": suite,
                              "check_outcomes": ["PASS" if ok else "FAIL" for ok in outcomes],
                              "test_counts": counts,
                              **({"grouped_test_counts": grouped_counts,
                                  "mandatory_group_ids": [group for group, _, _ in mandatory]}
                                 if grouped else {})},
                             sort_keys=True), flush=True)
        return "PASS" if all(outcomes) else "FAIL"


def verify_planned(plan, python, source, env, private_env, commands,
                   regression_command, private_command, mandatory):
    """Execute existing verification commands under complete current obligations."""
    from private_evidence import FACTORY_DOCUMENTATION
    plan.prepare(python, source, env)
    outcomes = []
    if plan.suite == "spec-validation":
        groups = ("spec",)
    elif plan.suite == "content-quality":
        if (not mandatory or private_command is None or regression_command is None
                or private_command in commands or len(commands) != 3
                or commands[-1] is not regression_command):
            raise Blocked("Current integration obligations unavailable")
        groups = ("schema", "engine", "source-binding")
    elif plan.suite == "spawn-draft":
        groups = ("spawn-regression", "spawn-gate")
    else:
        raise Blocked("Unknown current verification suite")
    if len(groups) != len(commands):
        raise Blocked("Verification command/obligation mismatch")
    for group, args in zip(groups, commands):
        if not plan.needs(group):
            continue
        counts = []
        test_command = args[1:3] == ["-m", "unittest"]
        ok = command(
            args, source,
            env=({**env, "ENGLISH_CONTENT_SCHEMA_ROOT": str(source / "schemas")}
                 if args is regression_command else env),
            test_counts=counts if test_command else None,
            expected_tests=9 if args is regression_command else None,
        )
        outcomes.append(ok)
        if ok:
            plan.passed(group, {"test_counts": counts} if test_command else {"checks": 1})
    blocked_content = False
    if plan.suite == "content-quality":
        if plan.needs("integration"):
            ok, counts = grouped_command(
                python, source, private_env, private_command[5],
                [(args[7], expected) for _, args, expected in mandatory])
            outcomes.append(ok)
            if ok:
                plan.passed("integration", {"grouped_test_counts": counts,
                            "mandatory_group_ids": [group for group, _, _ in mandatory]})
        if plan.needs("content"):
            ok = command([str(python), "-m", "english_action.content.cli", "check",
                          "--schemas", "schemas", "--state", "data/state/candidates-state.json"],
                         source, env=env)
            outcomes.append(ok)
            if ok:
                try:
                    result = subprocess.run(
                        [str(python), "-c",
                         "import runpy,sys;runpy.run_path(sys.argv.pop(1),run_name='__main__')",
                         str(ROOT / "content_transition.py"), plan.base, plan.sha,
                         json.dumps(plan.additions)], cwd=source, env=private_env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=600, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    raise Blocked("Content transition verification unavailable") from None
                if result.returncode not in {0, 1, 2}:
                    raise Blocked("Content transition verifier execution incomplete")
                if result.returncode == 1:
                    outcomes.append(False)
                elif plan.content_invalid:
                    outcomes.append(False)
                elif result.returncode == 2 or plan.content_blocked:
                    blocked_content = True
                else:
                    plan.passed("content", {"checks": 2})
        if plan.needs("documents"):
            doc_program = (
                "import sys; from pathlib import Path; "
                "from english_action.english.spec_validate import Validator; "
                "root=Path.cwd(); v=Validator(root); "
                "[(v.links(root/p,v.read(root/p) or [])) for p in sys.argv[1:]]; "
                "sys.exit(bool(v.errors))"
            )
            ok = command([str(python), "-c", doc_program, *sorted(FACTORY_DOCUMENTATION)],
                         source, env=env)
            outcomes.append(ok)
            consistent = command(["git", "--no-replace-objects", "diff", "--check",
                                  plan.base, plan.sha, "--", *sorted(FACTORY_DOCUMENTATION)],
                                 source, env=env)
            outcomes.append(consistent)
            if ok and consistent:
                plan.passed("documents", {"checks": 2})
    if not all(outcomes):
        return "FAIL"
    if blocked_content:
        return "BLOCKED"
    return plan.outcome()


def record(repo, sha, suite, outcome, pin, *, verification=None):
    # Deliberately metadata only; no private stdout/stderr, paths or test names.
    evidence = {"repository": f"{CONFIG['owner']}/{repo}", "source_sha": sha,
                "workflow_sha": os.environ["GITHUB_SHA"], "pin": pin,
                "suite": suite, "outcome": outcome}
    if verification is not None:
        evidence["verification"] = verification
    line = json.dumps(evidence, sort_keys=True)
    print(line, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as stream:
            stream.write(line + "\n\n")


def run(api, repo, target, work, *, head_sha=None, history=None):
    bad = False
    history = api.history(repo, target) if history is None else history
    head_sha = history[-1] if head_sha is None else head_sha
    targets = revision_targets(target, history)
    product_history = None
    locked = lock_revisions(api, repo, target, history=history)
    f01_from = target.get("f01_from")
    if f01_from is None:
        f01_revisions = frozenset(history)
    else:
        valid_sha(f01_from)
        if f01_from not in history:
            raise Blocked("F01 adoption SHA absent from verified main history")
        f01_revisions = frozenset(history[history.index(f01_from):])
    for sha, suites in work:
        blocked = False
        revision_target = targets[sha]
        for suite in suites:
            try:
                # This also proves statuses:write before executing private code.
                api.status(repo, sha, suite, "RUNNING", revision_target["pin"])
                configured = {**revision_target, "product_lock_active": sha in locked,
                              "f01_active": sha in f01_revisions,
                              "group_private": sha == head_sha}
                if configured.get("e02_active") and repo == "english-content" and suite == "content-quality":
                    if product_history is None:
                        product_history = frozenset(api.history("english", CONFIG["targets"]["english"]))
                    if not set(configured["e02_product_revisions"]) <= product_history:
                        raise Blocked("E02 product revision absent from verified product main history")
                outcome = verify(repo, sha, configured, suite, api.token)
            except Blocked as error:
                print(f"BLOCKED: {repo} {sha} {suite}; {error}", flush=True)
                outcome = "BLOCKED"
            try:
                api.status(repo, sha, suite, outcome, revision_target["pin"])
            except Blocked:
                outcome = "BLOCKED"
            record(repo, sha, suite, outcome, revision_target["pin"])
            bad |= outcome == "BLOCKED" or (sha == head_sha and outcome != "PASS")
            blocked |= outcome == "BLOCKED"
        if blocked:
            # No advancing past incomplete permission/setup/results in this batch.
            break
    return bad


def main():
    token = os.environ.get("CENTRAL_CI_TOKEN", "")
    if not token:
        raise Blocked("Configure the english Actions secret in english-action")
    repository = os.environ.get("SOURCE_REPOSITORY", "all") or "all"
    manual_sha = os.environ.get("SOURCE_SHA", "")
    mode = os.environ.get("CI_MODE", "current")
    if mode not in {"current", "full", "historical"}:
        raise Blocked("Unsupported CI mode")
    if mode == "full" and (repository != "all" or manual_sha):
        raise Blocked("Full verification requires all current repositories and no manual SHA")
    if mode == "historical" and manual_sha:
        raise Blocked("Historical audit does not accept an exact SHA")
    if repository not in {"all", *CONFIG["targets"]}:
        raise Blocked("Unsupported repository")
    if manual_sha and repository == "all":
        raise Blocked("Manual SHA requires one repository")
    api = GitHub(token)
    creator = api.request("/user").get("login")
    if not isinstance(creator, str) or not creator:
        raise Blocked("Token identity could not be verified")
    workflow_sha = valid_sha(os.environ.get("GITHUB_SHA", ""))
    if CONFIG.get("verification_evidence_version") == 1 and mode != "historical":
        from private_evidence import run_current
        try:
            return run_current(api, creator, workflow_sha, repository, manual_sha, mode)
        except (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError):
            raise Blocked("Current verification unavailable; details redacted") from None
    bad = False
    snapshots = {}
    for repo, target in CONFIG["targets"].items():
        if repository not in {"all", repo}:
            continue
        try:
            valid_sha(target["pin"])
            if repo == "english-content" and not {"int02_from", "int02_pin"}.issubset(target):
                raise Blocked("Incomplete INT-02 adoption configuration")
            if repo == "english-content" and not {"int01_from", "int01_pin"}.issubset(target):
                raise Blocked("Incomplete INT-01 adoption configuration")
            if repo == "english-content" and not {"int03_from", "int03_pin"}.issubset(target):
                raise Blocked("Incomplete INT-03 adoption configuration")
            if repo == "english-content" and not {
                    "contract_gap_from", "contract_gap_pin", "contract_gap_product_revision"}.issubset(target):
                raise Blocked("Incomplete CONTENT-CONTRACT-GAP-01 adoption configuration")
            history = api.history(repo, target)
            head = history[-1]
            current_target = revision_targets(target, history)[head]
            if mode == "historical":
                bad |= historical_audit(api, repo, target, history, creator, workflow_sha) != "PASS"
            else:
                print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                                  "status": "HISTORICAL_NOT_RUN"}), flush=True)
                work = ([(head, target["suites"])] if mode == "full" else
                        select_work(api, repo, target, manual_sha, creator,
                                    history=history, workflow_sha=workflow_sha))
                bad |= run(api, repo, target, work, head_sha=head, history=history)
            snapshots[repo] = (head, current_target)
        except Blocked as error:
            print(f"BLOCKED: {repo}; {error}", flush=True)
            print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                              "status": "CURRENT_HEAD_BLOCKED" if mode != "historical"
                              else "HISTORICAL_BLOCKED"}), flush=True)
            bad = True
    # Recheck after both repositories: a newly advanced main cannot inherit
    # another revision's PASS, including when main moves during the second repo.
    for repo, (head, current_target) in snapshots.items():
        try:
            if mode != "historical":
                # Independent of work selection, even on a no-op or manual
                # rerun of an older revision. Never accept a stale head.
                bad |= current_head_gate(api, repo, head, current_target, creator, workflow_sha) != "PASS"
            else:
                current = valid_sha(api.request(
                    f"/repos/{CONFIG['owner']}/{repo}/commits/main")["sha"])
                if current != head:
                    raise Blocked("main advanced during verification")
        except (Blocked, KeyError, TypeError) as error:
            reason = str(error) if isinstance(error, Blocked) else "main identity or gate unavailable"
            print(f"BLOCKED: {repo}; {reason}", flush=True)
            print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                              "status": "CURRENT_HEAD_BLOCKED" if mode != "historical"
                              else "HISTORICAL_BLOCKED"}), flush=True)
            bad = True
    return int(bad)


if __name__ == "__main__":
    # Use the same module/Blocked class when the current evidence adapter
    # imports the runner during direct script execution.
    sys.modules["central_ci"] = sys.modules[__name__]
    try:
        sys.exit(main())
    except Blocked as error:
        print("BLOCKED: " + str(error), flush=True)
        sys.exit(2)
