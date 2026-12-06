"""Revision-bound current CI obligations in the existing commit-status ledger.

Only direct successful hosted executions can supply reusable groups. A
scoped receipt may reference such an execution, never another reuse receipt.
"""
from functools import cache
import json
import os
from pathlib import Path
import re
import subprocess
import time

import central_ci as ci
from change_scope import changed_paths, digest, lexical_addition, product_authority, PRODUCT_DOCUMENTATION
from content_transition import LEDGER, immutable_candidates, lexical_batch, strict_json, supported_cohort

VERSION = 1
SUCCESS = {"FULL_PASS", "SCOPED_PASS", "REUSED_VERIFIED"}
FACTORY_DOCUMENTATION = frozenset({"docs/quality-stress-audit.md"})
# Exact reviewed public-only files not read by Central Private CI at runtime.
PUBLIC_ONLY = frozenset({"README.md", ".github/workflows/python-quality.yml",
    ".github/ci/public_route.py", ".github/ci/test_central_ci.py",
    ".github/ci/test_change_scope.py", ".github/ci/test_grouped_unittest.py",
    ".github/ci/test_public_route.py", ".github/ci/test_private_evidence.py",
    ".github/ci/test_content_transition.py"})
SHA256 = re.compile(r"[0-9a-f]{64}")
CANDIDATE = re.compile(r"data/candidates/[A-Za-z0-9][A-Za-z0-9._-]*[.]json")


def regular(tree, path):
    return tree.get(path, ())[:2] == ("100644", "blob")


def bounded_delta(repo, before, after, lexical_paths):
    paths = changed_paths(before, after)
    docs = PRODUCT_DOCUMENTATION if repo == "english" else FACTORY_DOCUMENTATION
    if repo == "english":
        return all(p in docs and regular(before, p) and regular(after, p) for p in paths)
    additions = set(lexical_paths)
    # Keep the original narrow helper, generalizing only to accumulated,
    # independently validated, ordinary lexical additions.
    single = lexical_addition(before, after)
    if single is not None and single in additions:
        return True
    return all((p in docs | {LEDGER} and regular(before, p) and regular(after, p))
               or (p in additions and p not in before and regular(after, p))
               for p in paths)


def select(tree, predicate):
    return {p: entry for p, entry in tree.items() if predicate(p)}


def fingerprints(*, repo, suite, target, tree, implementation, environment,
                 product_authority, bootstrap, lexical_paths):
    # Pin and complete effective adoption contract are inputs, not a moving
    # Engine branch. Shared verifier/config/authority changes invalidate
    # conservatively. Only reviewed independent inputs are projected out.
    common = {"version": VERSION, "repo": repo, "suite": suite, "target": target,
              "implementation": implementation, "environment": environment,
              "product_authority": product_authority}
    def fp(group, inputs):
        return digest({"common": common, "group": group, "inputs": inputs})
    if suite == "spec-validation":
        return {"spec": fp("spec", tree)}
    schemas = select(tree, lambda p: p.startswith("schemas/"))
    surface = select(tree, lambda p: not p.startswith(("data/", "docs/")))
    original_surface = select(bootstrap, lambda p: not p.startswith(("data/", "docs/")))
    # Current audited tests/tools use fixed candidate paths, not a glob of
    # candidate additions. Any executable/contract surface change disables
    # that exclusion. Ledger changes remain private integration inputs.
    # README is consumed by governance and pin checks: retain its full blob
    # in every existing group input. Only its regular-file revision may
    # differ for the fixed-candidate-path dependency audit comparison.
    comparison_ignored = {"README.md"} if (regular(surface, "README.md")
                                           and regular(original_surface, "README.md")) else set()
    equivalent = (select(surface, lambda p: p not in comparison_ignored)
                  == select(original_surface, lambda p: p not in comparison_ignored))
    omitted = set(lexical_paths) if equivalent else set()
    integration = select(tree, lambda p: p not in FACTORY_DOCUMENTATION | omitted)
    if suite == "content-quality":
        return {
            "schema": fp("schema", schemas),
            "engine": fp("engine", surface),
            "source-binding": fp("source-binding", schemas),
            "integration": fp("integration", integration),
            "content": fp("content", {"bootstrap": bootstrap, "inputs": integration | select(tree, lambda p: p.startswith("data/"))}),
            "documents": fp("documents", tree),
        }
    if suite == "spawn-draft":
        spawn = select(tree, lambda p: p.startswith(("schemas/", "data/spawn/"))
                       or p == "data/candidates/pilot-fanout-001.json")
        return {"spawn-regression": fp("spawn-regression", surface),
                "spawn-gate": fp("spawn-gate", {"surface": surface, "spawn": spawn})}
    raise ci.Blocked("Unknown current verification suite")


def disposition(fps, receipts):
    if (not fps or set(fps) != set(receipts)
            or any(not isinstance(receipts[g], dict) or receipts[g].get("fingerprint") != v
                   or "origin" not in receipts[g] for g, v in fps.items())):
        return "BLOCKED"
    reused = sum(receipts[g]["origin"] is not None for g in fps)
    return "FULL_PASS" if reused == 0 else "REUSED_VERIFIED" if reused == len(fps) else "SCOPED_PASS"


def group_names(suite):
    return {"spec-validation": {"spec"},
            "content-quality": {"schema", "engine", "source-binding", "integration", "content", "documents"},
            "spawn-draft": {"spawn-regression", "spawn-gate"}}[suite]


def environment_signature(python, source, env):
    # RECORD hashes cover resolved dependency wheel contents, not ephemeral
    # venv paths or direct_url metadata. Include actual Python/platform and
    # hosted image/toolchain identities; missing evidence never authorizes reuse.
    program = r'''
import importlib.metadata as md, json, os, platform, shutil, subprocess, sys
packages = []
for d in md.distributions():
    files = sorted((str(f), str(f.hash)) for f in (d.files or ())
                   if f.hash and ".." not in f.parts
                   and f.name not in {"direct_url.json", "INSTALLER", "REQUESTED"})
    packages.append([d.metadata["Name"].lower(), d.version, files])
tools = {}
for name, flag in (("git", "--version"), ("bash", "--version"), ("ffmpeg", "-version")):
    tools[name] = subprocess.check_output([name, flag], stderr=subprocess.DEVNULL,
                                          text=True, timeout=15).splitlines()[0] if shutil.which(name) else None
print(json.dumps({"python": sys.version, "platform": platform.platform(),
                  "machine": platform.machine(), "packages": sorted(packages),
                  "tools": tools, "env": {k: os.environ.get(k) for k in
                  ("ImageOS","ImageVersion","RUNNER_OS","RUNNER_ARCH","LANG","LC_ALL",
                   "TZ","PYTHONHASHSEED","PYTHONOPTIMIZE","PYTHONPATH","PYTHONUTF8")}},
                  sort_keys=True, allow_nan=False))
'''
    try:
        raw = subprocess.check_output([str(python), "-c", program], cwd=source, env=env,
                                      stderr=subprocess.DEVNULL, timeout=60)
        inputs = json.loads(raw)
        if env.get("GITHUB_ACTIONS") == "true" and not all(
                inputs["env"].get(k) for k in ("ImageOS", "ImageVersion", "RUNNER_OS", "RUNNER_ARCH")):
            inputs["nonreusable_run"] = [env.get("GITHUB_RUN_ID"), env.get("GITHUB_RUN_ATTEMPT")]
        return digest(inputs)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ci.Blocked("Verification environment fingerprint unavailable") from None


def valid_receipt(group, row, target):
    if (not isinstance(row, dict) or not isinstance(row.get("fingerprint"), str)
            or not SHA256.fullmatch(row["fingerprint"])):
        return False
    if "origin" not in row:
        return False
    if row["origin"] is not None:
        origin = row["origin"]
        return (isinstance(origin, dict) and set(origin) == {"source_sha", "workflow_sha", "run_id", "attempt"}
                and all(isinstance(origin[k], str) and ci.SHA.fullmatch(origin[k])
                        for k in ("source_sha", "workflow_sha"))
                and isinstance(origin["run_id"], str) and re.fullmatch(r"[1-9][0-9]*", origin["run_id"])
                and type(origin["attempt"]) is int and origin["attempt"] > 0
                and set(row) == {"fingerprint", "origin"})
    if set(row) != {"fingerprint", "origin", "details"} or not isinstance(row["details"], dict):
        return False
    details = row["details"]
    if group in {"engine", "source-binding", "spawn-regression"}:
        counts = details.get("test_counts")
        return (set(details) == {"test_counts"} and isinstance(counts, list) and len(counts) == 1
                and numeric_counts(counts[0], expected=9 if group == "source-binding" else None,
                                   mandatory=group == "source-binding"))
    if group == "integration":
        counts = details.get("grouped_test_counts")
        names = details.get("mandatory_group_ids")
        expected = ci.mandatory_group_counts(target)
        if (set(details) != {"grouped_test_counts", "mandatory_group_ids"}
                or not isinstance(counts, dict) or set(counts) != {"mandatory", "integration"}
                or names != list(expected)):
            return False
        rows = counts.get("mandatory")
        total = counts.get("integration")
        return (isinstance(rows, list) and len(rows) == len(expected)
                and complete_counts(total)
                and all(complete_counts(r, n) for r, n in zip(rows, expected.values()))
                and all(sum(r[k] for r in rows) <= total[k] for k in total))
    return details == {"checks": 2 if group in {"content", "documents"} else 1}


def numeric_counts(row, expected=None, mandatory=False):
    return (isinstance(row, dict) and set(row) == {"tests", "skipped", "failures", "errors"}
            and all(type(v) is int and v >= 0 for v in row.values())
            and row["tests"] > 0 and row["skipped"] < row["tests"]
            and not row["failures"] and not row["errors"]
            and (expected is None or row["tests"] == expected)
            and (not mandatory or not row["skipped"]))


def complete_counts(row, expected=None):
    fields = {"discovered", "executed", "passed", "failed", "skipped", "errored",
              "expected_failures", "unexpected_successes"}
    return (isinstance(row, dict) and set(row) == fields
            and all(type(v) is int and v >= 0 for v in row.values())
            and row["discovered"] == row["executed"] > 0
            and sum(row[k] for k in fields - {"discovered", "executed"}) == row["executed"]
            and not any(row[k] for k in ("failed", "errored", "unexpected_successes"))
            and (expected is None or row["discovered"] == row["passed"] == expected))


def manifest_valid(manifest, suite, target, outcome):
    if (not isinstance(manifest, dict)
            or set(manifest) != {"version", "attempt", "product_sha", "baseline_sha", "groups", "seconds"}
            or type(manifest["version"]) is not int or manifest["version"] != VERSION
            or type(manifest["attempt"]) is not int or manifest["attempt"] < 1
            or any(not isinstance(manifest[k], str) or not ci.SHA.fullmatch(manifest[k])
                   for k in ("product_sha", "baseline_sha"))
            or type(manifest["seconds"]) not in {int, float}
            or not 0 <= manifest["seconds"] < 3600):
        return False
    rows = manifest["groups"]
    if (not isinstance(rows, dict) or set(rows) != group_names(suite)
            or not all(valid_receipt(g, row, target) for g, row in rows.items())):
        return False
    return disposition({g: r["fingerprint"] for g, r in rows.items()}, rows) == outcome


class EvidenceContext:
    def __init__(self, api, creator, workflow, histories):
        self.api, self.creator, self.workflow, self.histories = api, creator, workflow, histories
        self.public = api.public_history(workflow)
        public_tree = self.tree("english-action", workflow)
        # Changes to runtime CI, tests, Engine, dependencies or unknown public
        # authority invalidate; unrelated root navigation does not.
        self.implementation = digest(select(public_tree, lambda p: p not in PUBLIC_ONLY))
        self.product_sha = histories["english"][-1]
        self.product_authority = product_authority(self.tree("english", self.product_sha))

    @cache
    def tree(self, repo, sha):
        prefix = f"/repos/{ci.CONFIG['owner']}/{repo}/git"
        commit = self.api.request(prefix + f"/commits/{ci.valid_sha(sha)}")
        if commit.get("sha") != sha:
            raise ci.Blocked("Immutable source commit identity mismatch")
        tree_sha = ci.valid_sha(commit.get("tree", {}).get("sha"))
        result = self.api.request(prefix + f"/trees/{tree_sha}?recursive=1")
        if (result.get("sha") != tree_sha or result.get("truncated") is not False
                or not isinstance(result.get("tree"), list)):
            raise ci.Blocked("Incomplete immutable source tree")
        tree = {}
        for item in result["tree"]:
            if item["type"] == "tree":
                continue
            path = item["path"]
            if (not isinstance(path, str) or path in tree or not path or path.startswith("/")
                    or any(p in {"", ".", ".."} for p in path.split("/"))):
                raise ci.Blocked("Invalid immutable source tree")
            tree[path] = (item["mode"], item["type"], ci.valid_sha(item["sha"]))
        return tree

    @cache
    def latest(self, repo, sha, suite):
        return ci.latest_by_context(self.api.statuses(repo, sha)).get(ci.CONTEXT + suite)

    @cache
    def authenticated(self, repo, sha, suite):
        item = self.latest(repo, sha, suite)
        if item is None:
            return None
        outcome, pin, evidence, _ = ci.historical_status(self.api, repo, sha, suite, item,
                                                         self.creator, self.public)
        if outcome not in SUCCESS | {"PASS"} or evidence is None:
            return None
        run_id = item["target_url"].rsplit("/", 1)[-1]
        meta = self.api.historical_run(run_id)["meta"]
        if (meta.get("conclusion") != "success" or meta.get("run_attempt") != evidence["run_attempt"]
                or (meta.get("head_repository") or {}).get("full_name") != f"{ci.CONFIG['owner']}/english-action"):
            return None
        return evidence | {"run_id": run_id, "item": item}

    def target_at(self, repo, sha):
        history = self.histories[repo]
        target = ci.CONFIG["targets"][repo]
        return ci.revision_targets(target, history)[sha]

    @cache
    def manifest(self, repo, sha, suite):
        if sha not in self.histories[repo]:
            return None
        proof = self.authenticated(repo, sha, suite)
        if proof is None or proof["outcome"] not in SUCCESS:
            return None
        manifest = proof.get("verification")
        if not isinstance(manifest, dict) or manifest.get("version") != VERSION:
            return None
        config = self.api.workflow_config(proof["workflow_sha"])
        if (not isinstance(config, dict) or config.get("verification_evidence_version") != VERSION
                or (config.get("targets", {}).get(repo) or {}).get("verification_baseline") != manifest.get("baseline_sha")
                or manifest.get("baseline_sha") != self.bootstrap(repo)
                or self.api.historical_run(proof["run_id"])["meta"].get("path") != ".github/workflows/central-private-ci.yml"
                or manifest.get("attempt") != proof["run_attempt"]
                or not isinstance(manifest.get("product_sha"), str)
                or manifest["product_sha"] not in self.histories["english"]):
            return None
        target = self.target_at(repo, sha)
        if (proof["pin"] != target["pin"]
                or not manifest_valid(manifest, suite, target, proof["outcome"])):
            return None
        return proof

    def identity(self, proof):
        return {"source_sha": proof["source_sha"], "workflow_sha": proof["workflow_sha"],
                "run_id": proof["run_id"], "attempt": proof["run_attempt"]}

    def direct_origin(self, repo, suite, prior, group):
        row = prior["verification"]["groups"][group]
        if row["origin"] is None:
            return self.identity(prior)
        origin = row["origin"]
        sha = origin["source_sha"]
        history = self.histories[repo]
        if sha not in history or history.index(sha) >= history.index(prior["source_sha"]):
            return None
        executed = self.manifest(repo, sha, suite)
        if executed is None or self.identity(executed) != origin:
            return None
        original = executed["verification"]["groups"][group]
        if original["origin"] is not None or original["fingerprint"] != row["fingerprint"]:
            return None
        return origin

    def prior(self, repo, suite):
        # No fallback behind a newer failed, pending, foreign or incomplete
        # status. Bound the search; absent evidence means actual verification.
        for sha in reversed(self.histories[repo][-24:]):
            if self.latest(repo, sha, suite) is not None:
                return self.manifest(repo, sha, suite)
        return None

    def bootstrap_verified(self, repo):
        base = self.bootstrap(repo)
        old = self.authenticated(repo, base, "content-quality")
        if (old is not None and old["outcome"] == "PASS"
                and old["pin"] == self.target_at(repo, base)["pin"]):
            return True
        if old is not None and old["outcome"] in SUCCESS:
            current = self.manifest(repo, base, "content-quality")
            if current is not None and current["verification"]["groups"]["content"]["origin"] is None:
                return True
        # If legacy hosted logs expired, a recent direct content execution
        # that actually replayed from this immutable anchor is sufficient.
        for sha in reversed(self.histories[repo][-24:]):
            prior = self.manifest(repo, sha, "content-quality")
            if (prior is not None and prior["verification"]["baseline_sha"] == base
                    and prior["verification"]["groups"]["content"]["origin"] is None):
                return True
        return False

    def bootstrap(self, repo):
        target = ci.CONFIG["targets"][repo]
        sha = ci.valid_sha(target["verification_baseline"])
        if sha not in self.histories[repo]:
            raise ci.Blocked("Verification baseline absent from verified main history")
        return sha


class SuitePlan:
    def __init__(self, context, repo, sha, target, suite, *, full=False):
        self.context, self.repo, self.sha, self.target, self.suite = context, repo, sha, target, suite
        self.full = full
        self.receipts = {}
        self.fps = {}
        self.written = False
        self.preserved = None
        self.terminal = None
        self.content_blocked = False
        self.content_invalid = False
        self.additions = []
        self.lexical_paths = []
        self.terminal_outcome = None
        self.base = None
        self.started = time.monotonic()

    def prepare(self, python, source, env):
        ctx = self.context
        self.base = ctx.bootstrap(self.repo)
        bootstrap = ctx.tree(self.repo, self.base)
        tree = ctx.tree(self.repo, self.sha)
        if self.repo == "english-content":
            # Bootstrap is the authenticated pre-cutover source anchor. Every
            # later content verification replays all additions from that ledger,
            # including previously verified but still unapplied batches.
            if not ctx.bootstrap_verified(self.repo):
                raise ci.Blocked("Authenticated content transition baseline unavailable")
            if self.suite == "content-quality" and not immutable_candidates(source, self.base, self.sha):
                self.content_invalid = True
            if not regular(tree, LEDGER):
                self.content_invalid = True
            for path in sorted(changed_paths(bootstrap, tree)):
                if not path.startswith("data/") or path == LEDGER:
                    continue
                if path in bootstrap and CANDIDATE.fullmatch(path):
                    self.content_invalid = True
                    continue
                if path in bootstrap or not regular(tree, path) or not CANDIDATE.fullmatch(path):
                    self.content_blocked = True
                    continue
                try:
                    batch = strict_json((source / path).read_bytes())
                except (ValueError, OSError):
                    # Do not classify invalid JSON as a harmless document.
                    self.additions.append(path)
                    self.content_invalid = True
                    continue
                if lexical_batch(batch):
                    self.additions.append(path)
                    self.lexical_paths.append(path)
                elif supported_cohort(batch):
                    self.additions.append(path)
                else:
                    self.content_blocked = True
        environment = environment_signature(python, source, env)
        self.fps = fingerprints(repo=self.repo, suite=self.suite, target=self.target,
                                tree=tree, implementation=ctx.implementation, environment=environment,
                                product_authority=ctx.product_authority, bootstrap=bootstrap,
                                lexical_paths=self.lexical_paths)
        prior = None if self.full else ctx.prior(self.repo, self.suite)
        if (prior is not None and not self.content_blocked and not self.content_invalid
                and bounded_delta(self.repo, ctx.tree(self.repo, prior["source_sha"]), tree, self.lexical_paths)):
            for group, fp in self.fps.items():
                old = prior["verification"]["groups"][group]
                if old["fingerprint"] == fp:
                    origin = ctx.direct_origin(self.repo, self.suite, prior, group)
                    if origin is not None:
                        self.receipts[group] = {"fingerprint": fp, "origin": origin}
            if prior["source_sha"] == self.sha:
                # Don't supersede a direct origin on the same source SHA
                # with a reuse status that would invalidate that origin.
                if len(self.receipts) == len(self.fps):
                    self.preserved = prior["item"]
                    return
                self.receipts.clear()
        self.context.api.status(self.repo, self.sha, self.suite, "RUNNING", self.target["pin"])
        self.written = True

    def needs(self, group):
        if group not in self.fps:
            raise ci.Blocked("Unrecognized verification obligation")
        return group not in self.receipts

    def passed(self, group, details):
        row = {"fingerprint": self.fps[group], "origin": None, "details": details}
        if not valid_receipt(group, row, self.target):
            raise ci.Blocked("Incomplete execution evidence")
        self.receipts[group] = row

    def outcome(self):
        return disposition(self.fps, self.receipts)

    def manifest(self):
        return {"version": VERSION, "attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
                "product_sha": self.context.product_sha, "baseline_sha": self.base,
                "groups": self.receipts, "seconds": round(time.monotonic() - self.started, 3)}

    def finalize(self, outcome):
        self.terminal_outcome = outcome
        if self.preserved is not None and outcome == "REUSED_VERIFIED":
            self.terminal = self.preserved
        else:
            self.terminal = self.context.api.status(self.repo, self.sha, self.suite, outcome, self.target["pin"])
            ci.record(self.repo, self.sha, self.suite, outcome, self.target["pin"],
                      verification=self.manifest() if outcome in SUCCESS else None)
        return outcome

    def gate(self):
        latest = ci.latest_by_context(self.context.api.statuses(self.repo, self.sha)).get(ci.CONTEXT + self.suite)
        if (self.terminal is None or latest is None or type(latest.get("id")) is not int
                or latest.get("id") != self.terminal.get("id")
                or any(latest.get(k) != self.terminal.get(k) for k in ("description", "target_url", "state"))
                or (latest.get("creator") or {}).get("login") != self.context.creator
                or latest.get("url") != f"https://api.github.com/repos/{ci.CONFIG['owner']}/{self.repo}/statuses/{self.sha}"):
            return "BLOCKED"
        expected_status = (ci.trusted_outcome(latest, self.target["pin"], self.context.creator)
                           if self.preserved is not None else
                           ci.trusted_outcome(latest, self.target["pin"], self.context.creator,
                                              self.context.workflow))
        if self.preserved is not None:
            if expected_status not in SUCCESS:
                return "BLOCKED"
        elif expected_status != self.terminal_outcome:
            return "BLOCKED"
        if self.terminal_outcome not in SUCCESS:
            return self.terminal_outcome if self.terminal_outcome in {"FAIL", "BLOCKED"} else "BLOCKED"
        if self.outcome() != self.terminal_outcome:
            return "BLOCKED"
        # Re-read each direct origin at the gate, not the planning cache.
        # Newer failed/pending/foreign or superseding statuses invalidate it.
        checked = set()
        for row in self.receipts.values():
            origin = row["origin"]
            if origin is None:
                continue
            key = (origin["source_sha"], origin["run_id"], origin["attempt"])
            if key in checked:
                continue
            checked.add(key)
            proof = self.context.manifest(self.repo, origin["source_sha"], self.suite)
            if proof is None or self.context.identity(proof) != origin:
                return "BLOCKED"
            actual = ci.latest_by_context(self.context.api.statuses(self.repo, origin["source_sha"])).get(ci.CONTEXT + self.suite)
            if (actual is None or actual.get("id") is None or actual.get("id") != proof["item"].get("id")
                    or any(actual.get(k) != proof["item"].get(k) for k in
                           ("description", "target_url", "state", "created_at", "creator"))):
                return "BLOCKED"
            meta = self.context.api.request(f"/repos/{ci.CONFIG['owner']}/english-action/actions/runs/{origin['run_id']}")
            if (meta.get("id") != int(origin["run_id"])
                    or meta.get("head_sha") != origin["workflow_sha"]
                    or meta.get("run_attempt") != origin["attempt"]
                    or meta.get("status") != "completed" or meta.get("conclusion") != "success"
                    or meta.get("head_branch") != "main"
                    or meta.get("path") != ".github/workflows/central-private-ci.yml"
                    or meta.get("event") not in {"schedule", "workflow_dispatch", "push"}
                    or (meta.get("head_repository") or {}).get("full_name") != f"{ci.CONFIG['owner']}/english-action"):
                return "BLOCKED"
        return self.outcome()


def aggregate(outcomes):
    if not outcomes or "BLOCKED" in outcomes:
        return "BLOCKED"
    if "FAIL" in outcomes:
        return "FAIL"
    if not set(outcomes) <= SUCCESS:
        return "BLOCKED"
    if all(o == "FULL_PASS" for o in outcomes):
        return "FULL_PASS"
    if all(o == "REUSED_VERIFIED" for o in outcomes):
        return "REUSED_VERIFIED"
    return "SCOPED_PASS"


def run_current(api, creator, workflow, repository, manual_sha, mode):
    """Existing central current-head gate, with explicit complete group evidence."""
    histories = {}
    targets = ci.CONFIG["targets"]
    if set(targets) != {"english", "english-content"}:
        raise ci.Blocked("Unexpected private verification targets")
    for repo, target in targets.items():
        ci.valid_sha(target["pin"])
        if repo == "english-content" and not {
                "int02_from", "int02_pin", "int01_from", "int01_pin", "int03_from",
                "int03_pin", "contract_gap_from", "contract_gap_pin",
                "contract_gap_product_revision"}.issubset(target):
            raise ci.Blocked("Incomplete required Factory adoption configuration")
        histories[repo] = api.history(repo, target)
    context = EvidenceContext(api, creator, workflow, histories)
    heads = {repo: history[-1] for repo, history in histories.items()}
    def unchanged():
        for repo, sha in {**heads, "english-action": workflow}.items():
            current = ci.valid_sha(api.request(f"/repos/{ci.CONFIG['owner']}/{repo}/commits/main")["sha"])
            if current != sha:
                return False
        return True
    if not unchanged():
        raise ci.Blocked("main advanced before verification")
    plans = {}
    bad = False
    for repo, target in targets.items():
        if repository not in {"all", repo}:
            continue
        history = histories[repo]
        sha = heads[repo]
        configured = ci.revision_targets(target, history)[sha]
        locked = ci.lock_revisions(api, repo, target, history=history)
        f01_from = target.get("f01_from")
        if f01_from is not None and ci.valid_sha(f01_from) not in history:
            raise ci.Blocked("F01 adoption SHA absent from verified main history")
        configured = {**configured, "product_lock_active": sha in locked,
                      "f01_active": f01_from is None or history.index(sha) >= history.index(f01_from),
                      "group_private": True}
        if configured["pin"] not in context.public:
            raise ci.Blocked("Engine pin absent from verified public history")
        if repo == "english-content" and not set(configured.get("e02_product_revisions", [])) <= set(histories["english"]):
            raise ci.Blocked("Product authority absent from verified history")
        print(json.dumps({"repository": f"{ci.CONFIG['owner']}/{repo}",
                          "status": "HISTORICAL_NOT_RUN"}), flush=True)
        if manual_sha:
            ci.valid_sha(manual_sha)
            if manual_sha not in history:
                raise ci.Blocked("Manual SHA must belong to main at/after migration baseline")
            if manual_sha != sha:
                bad |= ci.run(api, repo, target, [(manual_sha, target["suites"])],
                              head_sha=sha, history=history)
        repo_plans = {}
        plans[repo] = (sha, configured, repo_plans)
        for suite in configured["suites"]:
            plan = SuitePlan(context, repo, sha, configured, suite,
                             full=mode == "full" or manual_sha == sha)
            repo_plans[suite] = plan
            try:
                outcome = ci.verify(repo, sha, {**configured, "_plan": plan}, suite, api.token)
                if outcome not in SUCCESS | {"FAIL", "BLOCKED"}:
                    raise ci.Blocked("Unrecognized verification outcome")
                if outcome in SUCCESS and (outcome != plan.outcome()
                                           or plan.full and outcome != "FULL_PASS"):
                    raise ci.Blocked("Incomplete current verification obligations")
            except ci.Blocked as error:
                print(f"BLOCKED: {repo} {sha} {suite}; {error}", flush=True)
                outcome = "BLOCKED"
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
                print(f"BLOCKED: {repo} {sha} {suite}; verification unavailable; details redacted",
                      flush=True)
                outcome = "BLOCKED"
            try:
                plan.finalize(outcome)
            except (ci.Blocked, OSError, ValueError, KeyError, TypeError):
                ci.record(repo, sha, suite, "BLOCKED", configured["pin"])
                plan.terminal = None
                outcome = "BLOCKED"
            bad |= outcome not in SUCCESS
    # Recheck all source identities, then the exact terminal status for each
    # obligation, then source identities again before emitting any PASS.
    stable = unchanged()
    results = {}
    for repo, (sha, configured, repo_plans) in plans.items():
        try:
            outcomes = {suite: plan.gate() for suite, plan in repo_plans.items()}
        except (ci.Blocked, OSError, ValueError, KeyError, TypeError):
            outcomes = {suite: "BLOCKED" for suite in configured["suites"]}
        if set(outcomes) != set(configured["suites"]):
            outcomes = {suite: "BLOCKED" for suite in configured["suites"]}
        results[repo] = outcomes
    stable = stable and unchanged()
    for repo, (sha, configured, repo_plans) in plans.items():
        outcomes = results[repo]
        result = aggregate(list(outcomes.values())) if stable else "BLOCKED"
        if mode == "full" and result != "FULL_PASS":
            result = "BLOCKED" if result in SUCCESS else result
        print(json.dumps({"kind": "CURRENT_HEAD_GATE", "repository": f"{ci.CONFIG['owner']}/{repo}",
                          "source_sha": sha, "workflow_sha": workflow, "pin": configured["pin"],
                          "product_sha": context.product_sha, "outcome": result,
                          "status": "CURRENT_HEAD_" + result, "suites": outcomes,
                          "groups": {suite: {"executed": sum(r.get("origin") is None for r in plan.receipts.values()),
                                             "reused": sum(r.get("origin") is not None for r in plan.receipts.values()),
                                             "required": len(plan.fps)}
                                     for suite, plan in repo_plans.items()}},
                         sort_keys=True), flush=True)
        bad |= result not in SUCCESS
    return int(bad)
