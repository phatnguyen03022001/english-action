"""Exact-SHA current-head CI and explicit read-only historical audit.

Only repository/SHA/pins and redacted outcomes may leave runner scratch.
No source writes, publication, cache or artifact upload.
"""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "targets.json").read_text())
SHA = re.compile(r"[0-9a-f]{40}")
CONTEXT = "central-ci/"


class Blocked(Exception):
    """Setup, permission or incomplete history; never a passing check."""


def valid_sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise Blocked("Full immutable lowercase SHA required")
    return value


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

    def status(self, repo, sha, suite, outcome, pin):
        states = {"PASS": "success", "FAIL": "failure",
                  "BLOCKED": "error", "RUNNING": "pending"}
        workflow = valid_sha(os.environ["GITHUB_SHA"])
        run = os.environ["GITHUB_RUN_ID"]
        url = f"https://github.com/{CONFIG['owner']}/english-action/actions/runs/{run}"
        return self.request(f"/repos/{CONFIG['owner']}/{repo}/statuses/{sha}", {
            "state": states[outcome], "context": CONTEXT + suite,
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
        r"(PASS|FAIL|BLOCKED|RUNNING) wf=([0-9a-f]{40}) pin=([0-9a-f]{40})",
        item.get("description") or "",
    )
    if not match:
        return None
    outcome, workflow, actual_pin = match.groups()
    if actual_pin != pin or (workflow_sha is not None and workflow != workflow_sha):
        return None
    if item.get("state") != {"PASS": "success", "FAIL": "failure",
                              "BLOCKED": "error", "RUNNING": "pending"}[outcome]:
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
    return result


def historical_audit(api, repo, target, history, creator, workflow_sha):
    targets = revision_targets(target, history)
    failures = []
    blocked = incomplete = 0
    for sha in history[:-1]:
        latest = latest_by_context(api.statuses(repo, sha))
        for suite in target["suites"]:
            item = latest.get(CONTEXT + suite)
            outcome = trusted_outcome(item, targets[sha]["pin"], creator)
            if outcome == "FAIL":
                failures.append((sha, suite, item))
            elif outcome == "BLOCKED":
                blocked += 1
            elif outcome != "PASS":
                incomplete += 1
    for sha, suite, item in failures:
        print(json.dumps({"kind": "HISTORICAL_TEST_FAILURE",
                          "repository": f"{CONFIG['owner']}/{repo}",
                          "source_sha": sha, "suite": suite,
                          "pin": targets[sha]["pin"],
                          "workflow_sha": item["description"].split()[1][3:],
                          "diagnostic_run": item["target_url"], "outcome": "FAIL"},
                         sort_keys=True), flush=True)
    result = ("BLOCKED" if blocked else "INCOMPLETE" if incomplete else
              "FAIL" if failures else "PASS")
    print(json.dumps({"kind": "HISTORICAL_COMPATIBILITY_AUDIT",
                      "repository": f"{CONFIG['owner']}/{repo}",
                      "workflow_sha": workflow_sha, "pin": target["pin"],
                      "pins": sorted({entry["pin"] for entry in targets.values()}),
                      "outcome": result, "status": "HISTORICAL_" + result,
                      "failed_suites": len(failures),
                      "blocked_suites": blocked, "incomplete_suites": incomplete},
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


def command(args, cwd, env=None, timeout=300, *, test_counts=None, expected_tests=None):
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


def checkout(repo, sha, path, token=None):
    path.mkdir()
    env = clean_env()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        encoded = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                   GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + encoded)
    for args in (["git", "init", "--quiet"],
                 ["git", "remote", "add", "origin", f"https://github.com/{CONFIG['owner']}/{repo}.git"],
                 ["git", "fetch", "--quiet", "--depth=1", "origin", sha],
                 ["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"]):
        if not command(args, path, env=env):
            raise Blocked("Exact-SHA checkout failed; details redacted")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path,
                                     env=clean_env(), text=True).strip()
    if actual != sha:
        raise Blocked("Checkout identity mismatch")


def verify(repo, sha, target, suite, token):
    f01_active = target.get("f01_active", True)
    with tempfile.TemporaryDirectory(prefix="central-ci-", dir=os.environ["RUNNER_TEMP"]) as tmp:
        root = Path(tmp)
        source, engine = root / "source", root / "engine"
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
            integration = source / "tests" / "integration"
            if (source / "tests").is_symlink() or integration.is_symlink():
                raise Blocked("Required version-bound private integration unavailable; details redacted")
            for filename in required:
                regression_path = integration / filename
                if not regression_path.is_file() or regression_path.is_symlink():
                    raise Blocked("Required version-bound private integration unavailable; details redacted")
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
        private_command = None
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
        # Execute every check, preserving failure even if a subsequent check passes.
        counts = []
        outcomes = [command(
            args, source,
            env=({**env, "ENGLISH_CONTENT_SCHEMA_ROOT": str(schema_root)}
                 if args is regression_command else
                 {**env, "ENGLISH_PRODUCT_AUTHORITY_ROOTS": json.dumps(product_roots)}
                 if (args is private_command or args is e02_command or args is e03_command
                     or args is e05_command or args is int02_command
                     or args is int01_command) and product_roots else env),
            test_counts=counts if args[1:3] == ["-m", "unittest"] else None,
            expected_tests=(9 if args is regression_command else 8 if args is e02_command
                            else 21 if args is e03_command or args is e04_command
                            else 23 if args is e05_command else 6 if args is int02_command
                            else 12 if args is int01_command else None),
        ) for args in commands]
        if counts:
            print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                              "source_sha": sha, "workflow_sha": os.environ["GITHUB_SHA"],
                              "pin": target["pin"], "suite": suite,
                              "check_outcomes": ["PASS" if ok else "FAIL" for ok in outcomes],
                              "test_counts": counts}, sort_keys=True), flush=True)
        return "PASS" if all(outcomes) else "FAIL"


def record(repo, sha, suite, outcome, pin):
    # Deliberately metadata only; no private stdout/stderr, paths or test names.
    evidence = {"repository": f"{CONFIG['owner']}/{repo}", "source_sha": sha,
                "workflow_sha": os.environ["GITHUB_SHA"], "pin": pin,
                "suite": suite, "outcome": outcome}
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
                              "f01_active": sha in f01_revisions}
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
    if mode not in {"current", "historical"}:
        raise Blocked("Unsupported CI mode")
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
            history = api.history(repo, target)
            head = history[-1]
            current_target = revision_targets(target, history)[head]
            if mode == "historical":
                bad |= historical_audit(api, repo, target, history, creator, workflow_sha) != "PASS"
            else:
                print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                                  "status": "HISTORICAL_NOT_RUN"}), flush=True)
                work = select_work(api, repo, target, manual_sha, creator,
                                   history=history, workflow_sha=workflow_sha)
                bad |= run(api, repo, target, work, head_sha=head, history=history)
            snapshots[repo] = (head, current_target)
        except Blocked as error:
            print(f"BLOCKED: {repo}; {error}", flush=True)
            print(json.dumps({"repository": f"{CONFIG['owner']}/{repo}",
                              "status": "CURRENT_HEAD_BLOCKED" if mode == "current"
                              else "HISTORICAL_BLOCKED"}), flush=True)
            bad = True
    # Recheck after both repositories: a newly advanced main cannot inherit
    # another revision's PASS, including when main moves during the second repo.
    for repo, (head, current_target) in snapshots.items():
        try:
            if mode == "current":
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
                              "status": "CURRENT_HEAD_BLOCKED" if mode == "current"
                              else "HISTORICAL_BLOCKED"}), flush=True)
            bad = True
    return int(bad)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Blocked as error:
        print("BLOCKED: " + str(error), flush=True)
        sys.exit(2)
