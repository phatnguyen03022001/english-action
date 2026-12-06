"""Public-only routing from an actual successful full hosted regression."""
import json
import os
from pathlib import Path
import subprocess
import sys

from central_ci import Blocked, CONFIG, GitHub, valid_sha
from change_scope import public_scope

WORKFLOW = ".github/workflows/python-quality.yml"
ROUTING_INPUTS = (WORKFLOW, ".github/ci/public_route.py", ".github/ci/change_scope.py",
                  ".github/ci/central_ci.py")
FULL_STEP = "Run public synthetic tests with measured line and branch coverage"
SMOKE_STEP = "Run public synthetic specification validator smoke"


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL, timeout=60)


def baseline(api, head, run_id):
    prefix = f"/repos/{CONFIG['owner']}/english-action"
    result = api.request(prefix + "/actions/workflows/python-quality.yml/runs?branch=main&event=push&status=success&per_page=100")
    for run in result["workflow_runs"]:
        if (run.get("id") == run_id or run.get("path") != WORKFLOW
                or run.get("head_branch") != "main" or run.get("event") != "push"
                or run.get("status") != "completed" or run.get("conclusion") != "success"
                or (run.get("head_repository") or {}).get("full_name") !=
                f"{CONFIG['owner']}/english-action"):
            continue
        sha = valid_sha(run.get("head_sha"))
        if sha == head:
            continue
        try:
            git("merge-base", "--is-ancestor", sha, head)
            # No carryover across changes to the verification workflow itself.
            if any(git("show", f"{sha}:{path}") != git("show", f"{head}:{path}")
                   for path in ROUTING_INPUTS):
                continue
        except subprocess.CalledProcessError:
            continue
        jobs = api.request(prefix + f"/actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs?per_page=100")
        matching = [j for j in jobs["jobs"] if j.get("name") == "synthetic-quality-tests"]
        if len(matching) != 1:
            continue
        job = matching[0]
        steps = {step.get("name"): step.get("conclusion") for step in job.get("steps", [])}
        if (job.get("head_sha") == sha and job.get("status") == "completed"
                and job.get("conclusion") == "success" and steps.get(FULL_STEP) == "success"
                and steps.get(SMOKE_STEP) == "success"):
            return sha
    return None


def classify(api, head, run_id, event):
    if event != "push":
        return "full", None
    try:
        head = valid_sha(head)
        if git("rev-parse", "HEAD").decode().strip() != head:
            return "full", None
        verified = baseline(api, head, run_id)
        if verified is None:
            return "full", None
        raw = git("diff", "--name-only", "-z", "--no-renames", verified, head, "--")
        paths = set(raw.decode("utf-8").rstrip("\0").split("\0")) if raw else set()
        scope = public_scope(paths)
        return scope, verified
    except (Blocked, OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        # No provenance or bounded delta means full tests, not an unchecked pass.
        return "full", None


def main():
    api = GitHub(os.environ.get("PUBLIC_CI_TOKEN", ""))
    scope, verified = classify(api, os.environ["GITHUB_SHA"],
                               int(os.environ["GITHUB_RUN_ID"]), os.environ["GITHUB_EVENT_NAME"])
    print(json.dumps({"scope": scope, "verified_baseline": verified}))
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        out.write(f"scope={scope}\n")
        out.write(f"baseline={verified or ''}\n")


if __name__ == "__main__":
    main()
