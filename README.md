# english-action

**Current (TASK 07):** public Python Content Quality Engine, deterministic V1/V2 schema generation, regression tests and reusable GitHub-hosted CI. **Approved target (M1-A/M1-B):** production-parity Python engine, shareable test implementations, synthetic fixtures and reusable CI. Private english-content owns content/data, contracts/schemas, private quality evidence, editorial/rights decisions, confidential fixtures, revisioned publication and withdrawal. Private english owns pedagogy, learner assessment/progress and P1 direct database authoring-time AI drafts. R04-02 moves workflow ownership and execution here; private consumers retain source, private tests, schemas and product authority. The central migration and credential/cutover requirements below supersede historical private-caller execution descriptions.

## Repository guidance

- [AGENTS.md](AGENTS.md) is the canonical repository contract and security boundary.
- [Codex skills](.agents/skills/) provide task-specific guidance for test design, workflow security and verification, and measured CI performance.
- [ECC provenance](third_party/ecc/manifest.json) records the pinned upstream sources and adapted files.

## Feature modules and compatibility

- `english_action/english/` owns independent Spec Kit specification validation for `english`. It does not import the content feature.
- `english_action/content/` owns the Python Quality Engine, schema generation, candidate ledger/review and draft-only Spawn Engine for `english-content`. It does not import the English specification feature.
- Legacy `english_action.*` imports, `python -m english_action`, `python -m english_action.spec_validate`, `python -m english_action.spawn`, `english-quality` and `english-spawn` remain available; the legacy Python modules delegate to the feature implementations. New direct module paths are `english_action.english.spec_validate`, `english_action.content.cli` and `english_action.content.spawn`.
- Both existing reusable workflows stay in `.github/workflows/` and keep their inputs. Consumers may remain pinned to previous verified SHAs; no private consumer change is implied by this refactor.

## DATA-05 — opt-in whole-app contract validation

The consumer supplies four local Draft 2020-12 schemas at `schemas/{core,assessment,exam,media}/*-v1.schema.json`; public code never embeds private data or retrieves remote `$ref`.

```python
from english_action.content.whole_app import WholeAppSchemas, validate_whole_app

contracts = WholeAppSchemas("schemas")
result = validate_whole_app(
    records, schemas=contracts,
    canonical_records=tuple(verified_canonical_revisions),
    require_eligibility=True,
)
# result: status PASS / FAIL / BLOCKED, deterministic bounded diagnostics,
# affected entities, truncated, publicationEligible=False (always)
```

`require_eligibility=False` means only deterministic **contract** validation; PASS does **not** mean independent semantic quality, legal rights, valid official scoring or publication approval. `require_eligibility=True` blocks missing provider/source/evidence authority and ungenerated media. Optional `trusted_product_refs`, `trusted_evidence` and `candidate_records` must come from independently verified caller state; same-batch candidate references also require an explicit `batch_id`. The API is pure and does not issue IDs, grade learner responses, synthesize media, persist state or publish content.

## Current status

The private [english-content consumer at Python-only cutover](https://github.com/phatnguyen03022001/english-content/commit/79e7e1c74d98f6a4b57c9d9b75f3bb25d06048b5) invokes the pinned Python Engine for schema/candidate commands and Python historical/private regressions. Node/Ajv is no longer its runtime or CI dependency; retired Node source/tests remain recoverable in Git history, not as an active fallback. **Real publication stays disabled** without independently authenticated appointments, evidence, rights and editorial authority. R04-02 permits bounded ephemeral private verification with redacted outcomes; it makes no claim about private-source billing exemptions.


## Approved target versus current implementation

- **Producer boundary:** exactly seven approved Foundation P0-a recipes (N1-01, N2-06, N3-11, K1-16, K1-17, K2-21, N2-10); the three P0-b recipes are reserved. The private producer owns publication, semantic correctness, rights, editorial authority and dependency/withdrawal evidence. Public Python implementation checks transferable rules using consumer-supplied schema directories, without copying confidential producer artifacts.
- **Status:** TASK 07 moved schema/candidate ownership to pinned Python; the subsequent private cutover preserved historical QA in Python and retired Node executable code/tests. Existing historical Node/parity evidence is retained. This consumer cutover does not remove a public engine API/CLI or prove a live producer, learner-app integration or publication approval.
- **Safety:** public or synthetic fixture data only; never expose private evidence, proprietary content, customer/learner data, credentials or confidential tests in public code, logs, caches, artifacts or issues. Content-quality PASS does not approve editorial claims, distribution rights, learner scoring or release.
- **Identity and policy:** preserve lexical prefixed UUIDv7 with revision CAS/history, consumer prefixed UUIDv4 as a different namespace, versioned dependency-closed and fail-closed use eligibility, correction and withdrawal. Follow INV-01–INV-06, including P0 runtime AI Assessment OFF.
- **Execution/storage:** GitHub-first Mac-independent work, hosted GitHub Actions CI with central ownership under R04-02 and no mandatory Factory MongoDB. Initial Google Drive media storage with migration capability is an unimplemented target, **not a commercial media/voice license**. No autonomous AI worker is implied by a CI runner.


## TASK 08 — Foundation P0-a Spawn Engine (draft-only)

`english_action.spawn` implements a bounded asynchronous Seed → Worker → Generate → Merge → Private Contract → Python Quality Engine → DRAFT/HOLD pipeline. It covers exactly N1-01, N2-06, N3-11, K1-16, K1-17, K2-21 and N2-10. Worker fanout is 1–16, per-attempt timeout is 0–120 seconds, retry count 0–3, and each batch contains at most 100 seeds. Persistent private JSON drafts use the existing atomic state-file locking mechanism, stable candidate identity, CAS revision checks, replay safety and before/after history. Conflicting or invalid outputs are rejected and never eligible for publication.

The public module exposes the async `Worker` protocol plus an explicit synthetic fixture worker and opt-in OpenAI Chat Completions adapter. The adapter is **not verified against a live provider** by synthetic CI. Real invocation requires a configured compatible model, `OPENAI_API_KEY`, and explicit `--provider openai --allow-real-ai`; requests are bounded by timeout and completion-token limit. GitHub Actions neither supplies nor authorizes AI credentials automatically. No real provider is used by default.

Cross-batch HOLD reports include conservative `possibleReuse` signals for exact content repeats and same-recipe shared source references in persisted drafts. These signals do not reject legitimate variations, identify paraphrases, certify semantic novelty, or prove that material is unseen by a learner.

The private consumer supplies the versioned producer JSON Schema, lexical schemas, lexical candidate fixture, source references and media. Example:

```sh
python -m english_action.spawn \
  --input data/spawn/seeds/foundation-p0a-synthetic.json \
  --contract schemas/spawn/foundation-p0a.schema.json \
  --schemas schemas \
  --quality-input data/candidates/pilot-fanout-001.json \
  --media-root /private/test-fixtures \
  --state /private/drafts/state.json \
  --provider synthetic --concurrency 3 --timeout 15 --retries 1
```

The migrated Spawn gate runs this against a full-SHA-pinned public engine, verifies synthetic WAV fixture hashes, tests all seven positive and negative producer shapes, checks replay, and checks the versioned synthetic draft in ephemeral runner scratch. The former private 7-day artifact upload is intentionally excluded from central public runs; no private draft is uploaded. This is test storage, not an approved durable production draft database or Google Drive upload. Real audio pronunciation, media storage integration, independent linguistic evidence, rights and owner-appointed editorial review are **NOT VERIFIED**; every candidate remains HOLD and public release stays disabled. The producer never scores learners or calls the english app.

## Gate 2 specification and documentation validator

The public, standard-library validator checks deterministic Spec Kit 1.2.3 project-local structure for caller-owned feature specifications. It reads `specs/NNN-feature-name/spec.md` and the caller's `docs/product/capabilities.md`, checks required metadata/sections, stories and Given/When/Then cases, numbered FR/NFR/SC IDs, trace references, capabilities and explicit approval-provenance formatting. It also scans `PRODUCT.md`, `README.md`, `AGENTS.md`, `docs/**/*.md`, feature Markdown and the English-owned `.specify/templates/overrides/spec-template.md` for local link targets/heading anchors and established naming conventions. Override links resolve as if copied to `specs/NNN-feature-name/spec.md`; vendored Spec Kit templates are excluded. Advisory LOC budgets (preferred/review): feature spec 250/350, product/discovery 300/450, domain contract 400/600, ADR 200/300, owned template 150/200. Overages print bounded `WARNING` diagnostics and **never** fail validation by themselves; confirmed structural/link/path errors print `ERROR` and exit `1`, invalid invocation exits `2`. No external URL fetch or repository write occurs. A structural PASS is **not** semantic quality, approval authenticity, release readiness, privacy compliance or learning-evidence validity.

Run locally with the existing package installation:

```sh
python -m english_action.spec_validate --root /path/to/english
```

A private `english` caller must pin the reusable workflow and its required `validator_sha` input to the **same verified full commit SHA**. The TASK 39 public validator update does not modify or automatically update that private caller; TASK 38 owns its separate caller workflow/pin integration. Example job (replace both placeholders with the identical, immutable full SHA):

```yaml
jobs:
  gate-2-spec:
    permissions:
      contents: read
    uses: phatnguyen03022001/english-action/.github/workflows/reusable-spec-validation.yml@<VERIFIED_VALIDATOR_SHA>
    with:
      validator_sha: <VERIFIED_VALIDATOR_SHA>
```

The reusable workflow checks out the calling repository's triggering `github.sha`, checks out the public validator at `validator_sha`, verifies both SHAs and runs validation in the **private caller's** GitHub Actions run. No secrets inheritance, PAT, artifact upload or private-source proxy in the public repository. Public CI runs only synthetic fixtures; validation against a private checkout is read-only and separate from private CI integration. Roll back by restoring both caller pins to the previously accepted SHA. The public repository cannot silently alter a pinned consumer.

## Central private repository CI (R04-02)

All GitHub Actions workflow YAML is owned here in
[central-private-ci.yml](.github/workflows/central-private-ci.yml) and the existing
public/reusable workflows. **english and english-content contain zero GitHub
Actions workflow YAML.** [.github/ci](.github/ci/central_ci.py) discovers and tests
their immutable source SHAs, then publishes each suite's status to its source SHA.
The configured english secret has been verified for private reads and status
writes. Per-commit statuses remain authoritative; older failed source revisions
are preserved as failures when a subsequent correction passes.
Historical private-caller descriptions above refer to the retained reusable APIs,
which remain compatible for rollback.

The central job reports **three distinct outcomes**:

- **CURRENT_HEAD_GATE:** Every required group of the immutable main snapshot
  must have complete current-input evidence. `FULL_PASS` means all groups
  executed, `SCOPED_PASS` means fresh checks plus authenticated reuse, and
  `REUSED_VERIFIED` means all groups are covered by applicable direct hosted
  executions. `FAIL` and `BLOCKED` never satisfy an obligation. The gate
  rechecks latest statuses, direct execution origins and all three main SHAs
  before reporting success. Full mode never takes a reuse shortcut.
- **HISTORICAL_COMPATIBILITY_AUDIT:** Every older SHA retains its own actual
  suite statuses and linked diagnostic run. Historical test FAILs are listed
  separately and do not fail the current HEAD gate or the aggregate workflow.
  Missing/untrusted history coverage or historical infrastructure BLOCKED
  remains blocking until recovered.
- **Aggregate workflow:** Blocks on any current HEAD gate failure, incomplete
  historical coverage, authentication/authorization, checkout, pin, status
  publication or execution failure. A green run is not evidence that historical
  revisions passed compatibility tests; consult the historical audit records.

A historical revision checked with a **newer** pinned Engine is a compatibility
observation, not proof that its original historical implementation was broken.
The workflow does not reconstruct original per-commit Engine pins.

### Credential configuration

The central workflow runs CI for both private repositories using exactly one
Actions secret in english-action: **english**. No GitHub App, Client ID,
PEM key, OAuth callback or webhook is needed.

1. Create a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new)
   under the repository owner's account. Choose resource owner
   phatnguyen03022001, **Only select repositories**, then english and english-content.
2. Grant **Contents: read-only** and **Commit statuses: read and write**.
   Metadata read is implicit; no source-write, Actions-write or admin scope is needed.
3. Save its value as **english** in
   [english-action Actions secrets](https://github.com/phatnguyen03022001/english-action/settings/secrets/actions).
   Give the token an appropriate expiry; replace this secret when renewing/revoking it.
4. Run **Central Private Repository CI** on main with repository all and SHA empty.

The runner identifies the token's actual user for status attribution and verifies
private read/status-write access through real requests. A missing/invalid/expired
token is BLOCKED. The central GITHUB_TOKEN and the ChatGPT GitHub connector's
credentials cannot substitute for this cross-repository secret. Never send the
token in chat, commit it or expose it to private test processes. Runner/billing/
policy denial is NOT VERIFIED, never a synthetic PASS.

### Commands and attribution

| Source | Pin authority | Central check context | Preserved checks |
| --- | --- | --- | --- |
| english | [`english.pin` in targets.json](.github/ci/targets.json) | central-ci/spec-validation | Existing Gate 2 validator |
| english-content | [`english-content.pin` in targets.json](.github/ci/targets.json) | central-ci/content-quality | Schema byte equality, public engine regressions, private historical/consumer regressions |
| english-content | Same `english-content.pin` | central-ci/spawn-draft | Public Spawn regressions; seven recipes; synthetic media integrity; draft/HOLD and rights gates; replay/conflict; negative contracts and media mismatch |

Each suite uses an exact source checkout and a fresh venv with the specified
public implementation. All command output is suppressed; only redacted outcomes, numeric test accounting and verification metadata leave scratch. The source commit's status links to the central
run and records central workflow SHA plus implementation pin. Central unittest checks also emit numeric executed-test and skipped-test totals; raw private diagnostics remain redacted. Missing unittest discovery summaries block the check. Technical suite PASS
does not promote generated content's NOT_VERIFIED editorial/rights state.
Central tests use only synthetic/public fixtures.

### Catch-up and manual recovery

- Schedule: once daily at 03:17 UTC. GitHub may delay/drop scheduled runs.
  Public pushes execute the public verification workflow, not Central Private CI.
  Once source changes, Factory synchronization and immutable pin configuration
  are complete, dispatch Central Private CI explicitly.
- Public routing compares the exact current tree against a trusted successful
  full public hosted run on main. README-only changes run document consistency
  and local-link checks; CI-only changes run CI contracts and workflow syntax;
  the isolated specification validator domain runs its affected regression,
  module compatibility checks, smoke and CI contracts. Unknown/mixed changes,
  missing evidence and changed routing inputs fall back to full public tests.
  Scoped public runs never serve as full regression baselines.
- The migration baselines and pins live in [targets.json](.github/ci/targets.json).
  Discovery compares each baseline to a single immutable main snapshot and
  paginates the complete history. In current mode the private runner checks
  the current head's required verification groups. It does not imply historical
  verification of intervening SHAs.
- Open **Actions → Central Private Repository CI → Run workflow** on main.
  Choose current and all with SHA empty for current-head recovery. Choose full
  and all with SHA empty to execute every required current-head suite again,
  including when a prior status passed. Select one repository and an exact
  lowercase SHA for a manual rerun. Choose historical for the read-only audit.
- For current-head content-quality, equivalent mandatory private unittest
  subsets are accounted for in one complete discovery/execution. The runner
  checks exact membership and zero-skip mandatory counts; only numeric outcomes
  leave scratch. Source-binding regression with its real schema environment and
  the separate Spawn gate remain independently executed. Historical source
  replay retains its legacy subset executions and pin boundaries.
- Cancellation/runner loss leaves pending/missing status and is recovered by
  the next invocation. Failed status stays attributed to its SHA; manual rerun
  may retest it. BLOCKED maps to status error; skipped/unrun suites never map
  to success. No source mutation, private artifact upload, external service
  or persistent cache is used. Commands have a bounded timeout and the
  central job is bounded to 45 minutes.

### Private routing and evidence (R01)

The verified pre-cutover source anchors in `targets.json` establish the
append-only ledger boundary. Version 1 fingerprints bind the effective
immutable Engine and Product adoption contract, relevant Git tree entries,
central verification implementation, resolved package metadata, Python,
platform, runner image and toolchain. The existing commit-status contexts link
to the actual hosted run and attempt; its structured log includes complete
group receipts, never private paths or diagnostics. A reused receipt points
directly to an authenticated executed receipt with the same fingerprint.
Latest failed, pending, foreign, incomplete or superseded evidence cannot
be bypassed by choosing an older success. Missing evidence or execution-input
changes cause fresh verification. Unavailable immutable transition anchors
block content verification. Legacy PASS remains historical execution evidence,
not a version 1 reusable group receipt.

The bounded Factory routes are ordinary documentation changes to
`docs/quality-stress-audit.md`, additions of regular immutable plain lexical
batch files, and replayable append-only canonical ledger transitions.
Documentation uses the existing link validator and Git diff consistency
checks. Lexical additions use the pinned Engine's real prepare/graph checks
and the current ledger check; accumulated unapplied batches are validated
together without writing canonical state. The CI adapter reconstructs applied
preparation, draft-revision and evidence-binding operations against the verified
prior ledger. Immutable candidate artifacts cannot be changed in place.
Current text cohorts with the recognized curriculum shape use the existing
Factory reconstruction and qualification adapter, with no invented evidence
admissions or publication. Those cohorts receive broader checks. Ledger
changes retain the affected private integration suite because it reads the
ledger. The independent public Engine regressions, schema parity, F01 source
binding and Spawn checks are reusable only when their material inputs match.
Other documentation, normative contracts, unknown or mixed changes and
unsupported artifact shapes fall back to broader verification. An unsupported
transition or missing authoritative binding cannot receive a content PASS
merely because general regression tests pass.

Same-head partial evidence is conservatively refreshed at suite granularity
when preserving the existing direct origin is not possible. Expired hosted
logs, changed environment or absent runner-image identity may eliminate
reuse. The bounded status search does not treat a missing baseline as proof.
No external evidence service or new storage is introduced.

### Cutover and rollback

The migration verifies baseline sources centrally, removes the three old private
workflows, updates ownership/link/governance checks, and verifies the exact new
source SHAs. A recursive tree check must show zero files under both private
.github/workflows/ directories. Real run retries verify manual recovery; synthetic
tests cover full-SHA selection, dropped-commit recovery, pagination, failure
attribution and setup denial. A future credential or central-run change must
preserve those checks; do not infer an unexecuted check from older green CI.

Rollback restores the old workflow files from their recorded migration baselines
using a new main commit (never a reset/force-push); retain the immutable pins.
The old reusable APIs remain available. Pending credentials or a failed central
integration is an unfinished migration, not permission to remove working checks.

Official references: [GitHub scheduled/manual triggers](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows),
[fine-grained tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens),
[commit status API](https://docs.github.com/en/rest/commits/statuses).

## Foundation curriculum enforcement

The Foundation producer accepts independently resolved curriculum authority via
`bind_curriculum_targets`, exact canonical membership and explicit slot bindings.
`reconcile_curriculum_targets` reports the immutable group floor, expanded member
coverage and separately authenticated compatible family capacity through the
existing allocator. `produce_text_cohort` requires the current contract or an
explicit trusted historical replay; synthetic fixtures are marked `TEST_ONLY`.
Claim-specific editorial review, source/solution exposure evidence, prepared
media specifications and actual asset verification remain distinct gates.
No curriculum preparation, reconciliation or synthetic qualification authorizes
production or publication. Private callers own immutable source resolution and
all inventory/admission evidence.

The curriculum `mediaDemand` report distinguishes conditional group-floor and
membership-expanded Knowledge/Learning Content/Exercise requirements. It uses
the same modality selection rules and exact DATA-04 preparations as the
producer, including exact lexical sense identity for images and reviewed form
bindings for pronunciation. It unions compatible material keys, preserves
consumer-specific use digests, and keeps unverified asset supply separate from
ready specifications. Only independently authenticated, current exact-use
admissions can reduce compatible asset shortfalls; TEST_ONLY admissions reduce
simulated shortfalls only. No rendering or synthesis is performed.

`bind_curriculum_targets` also accepts an optional Owner-adopted Product/Factory
reconciliation artifact without altering immutable historical R02 replay.
`reconcile_curriculum_targets`, `_educational_horizon`, `_reconcile_claims_and_horizon`,
`component_assessment_claim`, `transfer_evidence_claim` and `attainment_claims`
reconcile approved `MC-01–MC-04` (A2F >= 2 independent families per required
deterministic component with exact component-coverage shortage, verified
multi-component packing and authenticated component-level response/key semantic
evidence via `semantic_evidence` / `verify_semantic_evidence`, coherent capacity
consumption across base slots, concurrent A2F claims and educational horizon
without double-counting, authenticated changed-context transfer capacity on
`B2/N1`/`C1/N1`/`C2/K3`/`C2/T2`, open self-review separation and `+1`
reassessment sensitivity) and `SR-01/02` (FSRS retrieval reuse without
multiplying unique inventory demand), while keeping attainment, production and
publication locks closed.
