"""Version-bound Exam applicability supplied by an independent offline caller.

Descriptors are reviewed metadata, not persisted profiles or provider claims.
An absent descriptor is unresolved; matching locator text alone is not evidence.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class ExamProfileAuthority:
    version: tuple[str, str, str]
    format_ref: tuple[str, str, str, str]
    profile_ref: tuple[str, str, str, str]
    section: str
    operations: frozenset[tuple[str, str]]
    policies: frozenset[tuple[str, str, str, str]] = frozenset()
    grouping_mode: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "operations", frozenset(self.operations))
        object.__setattr__(self, "policies", frozenset(self.policies))


def _ref(value):
    return (isinstance(value, tuple) and len(value) == 4
            and all(isinstance(v, str) and v for v in value)
            and value[0] == "english" and re.fullmatch(r"[0-9a-f]{40}", value[2]))


def index_exam_authorities(authorities):
    result = {}
    if not isinstance(authorities, (tuple, list)):
        return result
    for authority in authorities:
        if not isinstance(authority, ExamProfileAuthority):
            continue
        if (not isinstance(authority.version, tuple) or len(authority.version) != 3
                or not all(isinstance(v, str) and v for v in authority.version)
                or not _ref(authority.format_ref) or not _ref(authority.profile_ref)):
            continue
        key = (authority.version, authority.format_ref, authority.profile_ref)
        valid = (isinstance(authority.section, str) and bool(authority.section)
                 and bool(authority.operations)
                 and all(isinstance(op, tuple) and len(op) == 2
                         and all(isinstance(v, str) and v for v in op)
                         for op in authority.operations)
                 and all(_ref(policy) for policy in authority.policies)
                 and authority.grouping_mode in (None, "individual", "shared_stimulus", "ordered_group"))
        if not valid or (key in result and result[key] != authority):
            result[key] = None
        else:
            result[key] = authority
    return result
