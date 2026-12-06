"""Run equivalent private unittest discovery once; publish numeric evidence only.

Invoked from the consumer working directory with its pinned interpreter and
identical integration environment. The parent redacts all child diagnostics.
"""
import json
import sys
import unittest


FIELDS = ("passed", "failed", "skipped", "errored", "expected_failures",
          "unexpected_successes")
PREFIX = "CENTRAL_GROUPED_RESULT "


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


class GroupResult(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.outcomes = {}
        self.invalid = False

    def startTest(self, test):
        super().startTest(test)
        key = test.id()
        if key in self.outcomes:
            self.invalid = True
        self.outcomes[key] = None

    def mark(self, test, outcome):
        key = getattr(test, "test_case", test).id()
        if key not in self.outcomes:
            # Includes module/class fixture errors or skips: not evidence that
            # the discovered test cases were executed.
            self.invalid = True
            return
        old = self.outcomes[key]
        # Multiple subtests may fail; count their parent exactly once, retaining
        # the most serious result.
        order = (None, "passed", "skipped", "expected_failures",
                 "unexpected_successes", "failed", "errored")
        if order.index(outcome) > order.index(old):
            self.outcomes[key] = outcome

    def addSuccess(self, test):
        super().addSuccess(test)
        self.mark(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.mark(test, "failed")

    def addError(self, test, err):
        super().addError(test, err)
        self.mark(test, "errored")

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.mark(test, "skipped")

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.mark(test, "expected_failures")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.mark(test, "unexpected_successes")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self.mark(test, "failed" if issubclass(err[0], test.failureException)
                      else "errored")

    def counts(self, ids):
        values = [self.outcomes.get(key) for key in ids]
        return {"discovered": len(ids), "executed": sum(v is not None for v in values),
                **{field: values.count(field) for field in FIELDS}}


def discover(start, pattern):
    loader = unittest.TestLoader()
    suite = loader.discover(start, pattern=pattern)
    ids = list(test_ids(suite))
    if loader.errors or not ids or len(ids) != len(set(ids)):
        raise ValueError("Incomplete or ambiguous unittest discovery")
    return suite, ids


def run(start, mandatory):
    # Discovery of the prior isolated patterns proves membership, order and
    # exact counts; only the full suite is executed. Membership mismatches
    # between isolated discovery and full integration block verification.
    suite, ids = discover(start, "test_*.py")
    groups = []
    seen = set()
    for pattern, expected in mandatory:
        _, selected = discover(start, pattern)
        members = set(selected)
        if (type(expected) is not int or expected < 1 or len(selected) != expected
                or members & seen or [key for key in ids if key in members] != selected):
            raise ValueError("Mandatory discovery differs from full integration")
        seen.update(members)
        groups.append(selected)
    result = GroupResult()
    suite.run(result)
    if (result.invalid or result.testsRun != len(ids)
            or set(result.outcomes) != set(ids)
            or any(value is None for value in result.outcomes.values())):
        raise ValueError("Incomplete unittest execution")
    integration = result.counts(ids)
    counts = [result.counts(group) for group in groups]
    ok = result.wasSuccessful() and all(c["passed"] == c["discovered"] for c in counts)
    return ok, {"integration": integration, "mandatory": counts}


def main():
    try:
        ok, counts = run(sys.argv[1], json.loads(sys.argv[2]))
    except Exception:
        return 2
    print(PREFIX + json.dumps(counts, sort_keys=True), file=sys.stderr, flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
