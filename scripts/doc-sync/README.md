# Nightly SMG documentation sync

The editable `src/lib/content/` tree is **main** documentation, backed by a
pinned SMG main commit, including merged changes that have not shipped yet.
Release snapshots under `src/lib/versions/` have an independent release audit.
The selector/banner supplies version context; behavior prose describes the
selected version directly. See [versioning](../../README.md#documentation-versions).

The workflow runs at **09:43 UTC daily** (01:43 PST / 02:43 PDT), on
`smg-org-runner-cpu`. Discovery, writing, and independent review use Claude Code
with `claude-fable-5`, `xhigh` effort, and the runner's Anthropic credential.
New documentation PR branches use `docs/nightly-docs-<concern-hash>`. Maintenance
continues to update existing `codex/nightly-docs-*` PRs on their original branches.
It opens ready-for-review PRs only after the independent review and site checks
pass, and never merges them. Maintenance can also promote validated drafts once review comments are resolved.

## Pipeline

Adapted from [OME's nightly documentation workflow](https://github.com/ome-projects/ome/blob/776fbe3b4be9e826be3404699886543d83e8e380/.github/workflows/nightly-docs.yml):

1. **Prepare:** preserve tools from the dispatched workflow revision, pin both
   docs default branch and SMG main snapshots, check/build the base docs, and collect
   source patches and existing PRs.
2. **Discover:** eight subsystem scans and any backlog scans, at most sixteen in parallel, inspect history,
   current implementation/tests, and current documentation. Each sees the full
   source index with subsystem priority IDs, so cross-cutting changes can be
   attributed to their actual commit. Discovery receives existing page titles/headings and must identify every
   canonical page needing correction, with justification for any new page.
   Each has a 200-turn hard ceiling with an 80-turn investigation target,
   reserving headroom for tool batches and structured output. Scans report
   inspected commits, proposals, and remaining work. A proposal whose source
   commit is missing from the inspected list, or a release-audit proposal on
   neither the pinned main source nor its queued identity, is left out with a
   warning. Every commit check or release-audit disposition naming it becomes
   deferred, so one slip no longer discards the rest of the scan. Release-audit
   dispositions are keyed by candidate ID in the scan schema, like daily commit
   checks, so each assigned candidate must get exactly one. As a fallback, a
   disposition for a candidate not assigned to the scan is left out, repeated ones become a single deferral, and an assigned
   candidate without one is deferred. A release-audit proposal that no
   disposition of its own candidate names is then left out. A daily commit
   check that fails validation on its own (for example, blocked with no
   blockers) is deferred with the reason, so the commit returns next night. Recent commits are mandatory
   checks before older backlog and audit work. Up to eight extra **backlog
   scans** (25 commits each by default) assess older commits that never received
   a disposition, largest subsystem backlog first.
   Missing, ambiguous or unrelated audit concern references defer only that
   candidate, preserving its evidence and valid references. An audit proposal
   without valid owning-candidate evidence is still withheld. Placement output
   restricts examined/canonical pages to the pinned inventory; justified new
   pages belong only in the proposed file list.
   A bounded completion pass runs after all scans finish, only for unresolved
   daily checks. It sees peer assessments for those commits and the complete
   assignment map, so it can reconcile ownership and dependencies with source
   evidence. It cannot change peers, settled checks, original proposals or audit
   dispositions. Completion artifacts bind to the original scan and source pin;
   failed completion preserves the first pass and leaves coverage unfinished.
3. **Plan:** round-robin available validated scans, validate source IDs, remove
   duplicates, defer overlapping pages, and allocate the remaining daily PR slots.
   Contested pages go first to concerns for required recent commits, then to
   queued concerns an older commit is waiting on, other queued or retried
   concerns, new backlog concerns, and finally audits and other work.
   Failed scans do not suppress valid sibling results. A separate coverage job
   fails on missing scans or unfinished mandatory commit checks, so incomplete
   discovery remains visibly unsuccessful.
   Unknown, duplicate, malformed, or wrong-baseline artifacts still fail planning.
4. **Write:** at most sixteen independent writers, each with 120 turns, update only
   its concern's allowlisted Markdown files. Export documentation text as JSON.
5. **Publish:** up to sixteen fresh jobs import only that text, reapply path/size guards, run an
   independent read-only accuracy, scope, placement, and related-page consistency review, run `pnpm check` and `pnpm build`,
   and publish. Successful writers remain publishable if another writer fails.

Writer/publisher matrices carry only numeric item indices. Proposal text and
source evidence travel in the run's discovery-report artifact, checked against
both pinned snapshots, so GitHub secret masking cannot suppress the job matrix.

PR descriptions distinguish the reviewed SMG snapshot from the source change.
For release-audit and version-context corrections, the concern's commit is only
a verification baseline; related introducing PRs/commits belong in the evidence.
Queued corrections keep their original identity while the description links the
current run's reviewed snapshot.

Every job in this workflow uses the CPU runner set. Separate PR CI jobs on
`ubuntu-latest` run mocked Python tests, lint, type checks, and builds without
model calls.
Temporary Git test repositories disable automatic maintenance, detachment and
filesystem monitors in child processes. These settings apply only inside each
test and keep background Git writers from racing fixture cleanup.

## Writing policy

Generated pages must be concise, self-contained service documentation. Source
PRs, issues, commits, and code links belong in PR metadata, not reader-facing
prose. A deterministic guard rejects code-change citations in added or rewritten
lines. Independent review also checks clarity, concision, and paragraph structure.
New or changed behavior gets its own paragraph in the canonical section.
Merged-but-unreleased changes belong only in main docs. The selector supplies
version context; remove redundant SMG release qualifiers while preserving
working install tags and engine compatibility requirements. Use code changes
to find gaps, then explain the selected version’s user-facing contract. Historical failure explanations belong in release notes or
troubleshooting only when they help a user take a specific action.
Maintenance applies the same policy and invalidates older cached verdicts.
Nightly writers recheck the edited draft before export. Any remaining reader
policy violations get one targeted repair pass, capped at 30 assistant rounds
and 10 minutes, using fresh path/line diagnostics. Both diagnostic reports are
retained. Export still fails on any remaining violation; scope, independent
review and build gates remain mandatory.

## Coverage and limits

- Discovery receives a per-scan proposal limit of 100, independent of publication
  slots. Publication caps are omitted from model contexts so limited manual runs
  and an exhausted daily quota cannot suppress verified proposals or mandatory
  commit coverage. Planning still enforces the requested cap, shared daily quota
  and page conflicts, retaining unselected work in the pending queue.
- The initial source cutoff is **2026-06-27T00:00:00Z**, the requested 90-day
  lookback at setup. It is fixed, not rolling; older unfinished work stays eligible.
  Every main run supplies all first-parent commits since then reachable from its
  pinned SMG main revision. Merged commits become eligible immediately for main docs.
  There is no 20-commit cap or success cursor that excludes older work.
- Every main discovery run requires a disposition for **all mainline commits
  from the 24 hours before the SMG source pin was captured**, using committer
  timestamps rather than author dates. Merge patches include their merged changes.
  Each affected subsystem inspects its part, including an operations fallback for
  unmatched paths. Changes since the previous production report and unfinished
  mandatory checks remain required even after the 24-hour window moves on.
  Main discovery also runs when a new release needs its separate snapshot audit.
  Each check records a proposed correction, existing coverage, a reason no docs
  change is needed, a verified blocker, or unfinished assessment.
  Blocked corrections count as assessed only with inspected-source evidence and
  either exact page/PR references validated against the prepared open-PR inventory,
  or `depends_on` subsystems whose correction for the same commit must land first.
  A dependency is satisfied when its owning scan freshly inspects the same
  commit and reports it covered against the pinned docs, including a correction
  whose PR merged between nights. Other page blockers and the waiting scan's own
  proposals remain intact. A `not_applicable` disposition alone does not settle
  another subsystem's requested correction. An outstanding dependency needs that
  subsystem to have a proposal tonight, its
  own queued concern (queued concerns record the subsystem that proposed them), or
  an open PR for the commit. Its own check for the commit also counts when it is
  proposed (a reused queued concern keeps its older source) or blocked on an open
  PR holding the page; otherwise the check stays unfinished. A check blocked only
  on other subsystems never counts, so two subsystems cannot each wait on the other. A deferred check whose only open step
  is another subsystem's correction may also name `depends_on`. Because scans run
  in parallel, the plan settles such a daily wait as blocked when the named
  subsystem proposes tonight, or hands it off when that subsystem was not
  assigned the commit tonight. A named subsystem that was assigned the commit
  and has neither covered the correction nor left live work keeps the check unfinished. The next run assigns the commit to
  every subsystem a carried daily check waits on, and to every subsystem whose
  ledger entry for that commit is `blocked`, even outside its paths. Each scan
  also sees other subsystems' unfinished checks for its commits.
  Blocked checks carry forward until resolved. Missing/deferred checks fail coverage
  without blocking valid sibling publication.
- A `proposed` check settles only once its concerns have a recorded PR (open,
  merged, or declined). If the proposal was deferred for a page conflict, rejected
  by independent review, produced no change, or failed to publish, the next run
  reopens the check as `unpublished` with the reason (including the reviewer's
  failed gates) and queues the concern with `publication_feedback`. After three
  selections without a PR, the concern is listed under **Needs maintainer
  attention** in the plan summary and is no longer retried automatically. This
  guarantees explicit accounting, not model infallibility or a PR for every commit:
  independent review, page conflicts, and the daily PR cap still apply.
- `commit_ledger` in the discovery report remembers every assessed commit/subsystem
  pair. Backlog scans take never-assessed pairs since the initial cutoff newest-first
  (reopened backlog checks first, pairs blocked by open PRs last). Backlog checks
  use the same dispositions and validation, but unfinished ones simply return next
  run and never fail coverage. The plan summary reports the remaining backlog.
  Older history, pending corrections and release audits remain available to the
  subsystem scans after the mandatory checks; budgets still bound that work.
- Each PR fixes **one concrete user question or stale claim** from one primary
  source change. Sharing a subsystem, commit, or page does not justify bundling.
- Each PR must have **fewer than 1,000 added plus deleted lines** (999 maximum).
  There is **no page-count cap**. New Markdown pages are allowed under
  `src/lib/content/`; deletion, symlinks, executable files, code, and configuration
  changes are rejected. A new page needs a documented reason why existing pages
  cannot host the concern. The pinned page inventory determines whether a page
  is new; explanatory text in `new_page_reason` is also accepted for existing-page
  updates. Writers must change all planned canonical pages; an
  incomplete correction is rejected. If an open PR blocks a necessary page,
  defer the whole concern instead of creating a new page or omitting the correction.
- **100 new PRs per UTC day**, shared by scheduled/manual runs and retries. The
  count includes merged/closed PRs and the previous pipeline's PRs. Planning
  allocates only remaining slots, the entire workflow is serialized across refs,
  and each publisher rechecks live PRs and the quota before writing.
- All open PRs, including human PRs, reserve their changed pages. Conflicting
  concerns are deferred, never bundled. Closed/merged nightly proposals remain in
  discovery context to prevent recreating declined or already delivered changes.
  Scans see each closed PR's title, branch, markers and a short summary; open
  PRs keep full bodies, and the duplicate guards always read full bodies.
- Writers have Read/Glob/Grep/Edit/Write tools; discovery and reviewers have only
  Read/Glob/Grep. They cannot run shell commands or publish. Only the publisher
  receives GitHub write permissions. Its scripts and Git metadata are pristine.
- Independent review rejection is an expected filter and creates no PR. Malformed
  output, operational errors, guard failures, and build failures fail the job.
- Generated commits use **github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>** as author and
  committer, with that DCO `Signed-off-by` identity. This is a DCO sign-off, not a
  cryptographic signature. Ordinary concern branches are never force-overwritten.

Daily scans with unresolved required commit checks get one focused completion
pass, capped at 100 assistant rounds and 30 minutes. It receives only those
unfinished obligations, their prior findings, and the same pinned source/docs
and PR inventory. It does not repeat release audits or the older-history survey.
Completed checks, proposals, release audits and queue retirements remain intact;
new proposals and replacement daily checks must pass the normal validators.
Backlog scans do not trigger this pass. An unsuccessful follow-up preserves the
validated first scan for sibling publication, and unfinished daily coverage still
fails visibly. The scan artifact records the follow-up obligations and trace.

Setup reuses a compatible runner Python (3.12 or newer) before downloading one.
The shared `gh` installer retries transient release-asset failures and verifies
the downloaded executable before placing it on PATH.

## Manual runs and reports

Dispatch `nightly-doc-sync.yml` on a working branch to test its automation against
current main docs and SMG main (or the new published release for snapshot runs). `dry_run` defaults to true; set it to false to publish.
`discovery_shard` optionally selects one subsystem for a targeted validation run;
omitting it runs all eight scans. `max_prs` accepts 1–100 and cannot override the shared daily cap.
`backlog_jobs` (0–16, default 8; 0 disables) and `backlog_commits` (1–40, default 25)
size the older-commit backlog scans; scheduled runs use the defaults. The old
`max_commits` input is removed so the full initial window stays available.
The optional `DOC_SYNC_TOKEN` is used only by the trusted publication step;
otherwise `GITHUB_TOKEN` publishes. GitHub Actions must be allowed to create PRs.
PRs created with `GITHUB_TOKEN` do not trigger ordinary PR CI, so publication
performs its own type check and production build.

The `nightly-docs-discovery-report` artifact records pinned revisions, eligible
commits, per-scan coverage, selected concerns, and deferred work. It also records
`expected_shards`, `missing_shards`, and `complete`; absent scans are never counted
as empty successful inspections. `daily_coverage` records the frozen time window,
each required commit/subsystem disposition and its evidence. Its unfinished checks
are carried forward without the 100-concern queue cap, within the same 30-day
production-report retention. `backlog_coverage` and `commit_ledger` record backlog
batches, their dispositions, and every assessed pair. Filtered pilots cover only their selected subsystem.
Each scan's structured-output schema requires a field for every assigned commit
ID. The SDK can correct omitted fields before returning; independent validation
still rejects incomplete or unsupported assessments. Saved reports retain the
usual list of resolved commit hashes and dispositions.
With no scans, planning still writes a report,
but no writer or publisher is scheduled. Scan contexts and
writer bundles are retained for two days; publication validation artifacts
retain the item, diff, and explicit four-gate review verdict for fourteen days.
The discovery report is retained for thirty days and identifies targeted
scans and dry runs. If no production report is found within that window, the
ledger restarts and older commits are reassessed; nothing is skipped.
Discovery retains its 200 API-round limit; each scan job has 90 minutes, enough
for all 200 rounds at about 20 seconds each. The pinned action has
an [upstream turn-counter mismatch](https://github.com/anthropics/claude-code-action/issues/1795):
its reported tool-result count can exceed the API-round limit on successful runs.
The mandatory validator counts distinct assistant message IDs in the fresh
execution trace. It recovers only a failed action with that specific overcount,
a successful structured result and a verified round count within the limit.
Missing traces, real budget errors, other action failures and invalid proposals
still fail; the execution file is cleared before each invocation.
Release writers, reviewers and repairers, and the Document writer and polish
steps, use the same check: each Claude step continues on error and the next step
passes it only for that mismatch, then consumes the trace. A recovered review's
structured verdict is read from the trace.
The old `automation/doc-sync-state` branch is retained as history and is no longer
written. Eligibility comes from the fixed source window and live PR history, so
legacy incomplete work remains discoverable.

Concerns blocked by page conflicts or quota are retained as `queued_concerns`
(up to 100) for fresh evaluation. Recovery paginates default-branch reports from
the last 30 days, accepting only attempts that requested all eight scans and the
full 100-PR cap with publication enabled, for the same SMG source/history window.
Partial production reports qualify; branch pilots, dry runs, and limited runs do
not replace the production queue. The requested cap is stored separately from
remaining daily slots, so a production run with no quota left still preserves
pending work.

Scans defer a concern whose page is held by an open PR instead of re-proposing it,
so omission never retires queued work. A queued concern leaves the queue only when
a run selects it, a PR records it, its commit leaves the source history, it is
abandoned, or its owning subsystem lists it in `retired_concerns` with evidence
(merged coverage, removed behavior, or docs already correct). Prior concerns keep
their queue position ahead of newly deferred ones, and a fresh proposal of the same
identity replaces the older evidence. Any excess keys are listed in
`queue_overflow` and the job summary. The queue is best-effort within artifact retention;
the fixed source window keeps older unfinished work eligible after artifacts expire.
Pending evidence is never directly published: discovery and publication revalidate
it against current code, docs, and PRs. The coverage check does not block otherwise
valid writing, review, build, or publication jobs.

A dry run also checks an existing concern branch for conflicting content before
stopping without commits, pushes, or PR creation. To test one subsystem:

```sh
gh workflow run nightly-doc-sync.yml --repo smg-project/smg-docs \
  --ref codex/your-branch -f dry_run=true -f discovery_shard=grpc-multimodal -f max_prs=2
```

Require a useful existing-page diff, an accepted review, and a passing build to
validate placement; an empty or rejected plan alone does not demonstrate a fix.

Run guards locally with:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/doc-sync -p 'test_*.py' -v
```

The adapted OME files retain Apache-2.0 licensing in [LICENSE](LICENSE).

## Maintaining existing nightly PRs

`docs-pr-maintenance.yml` runs independently every two hours at minute 11 UTC.
The sweep picks up trusted comments, submitted reviews, and inline replies. Set
`DOCS_MAINTENANCE_ENABLED=false` to pause it. It selects up to 100 existing
nightly PRs, including drafts, and runs at most four workers concurrently on
`smg-org-runner-cpu`, using Fable with the same model and effort as discovery.

Each worker authenticates the bot author, same-repository branch and full concern
marker; pins docs main, SMG main, PR head and feedback; supplies the introducing source
commit diff; overlays only the original
PR's Markdown onto trusted docs main; and repairs that single concern. New files
outside the original PR are forbidden. The full PR still must be below 1,000
changed lines, without a page-count cap. Overlapping changes on main require
human conflict resolution instead of overwriting them.

A fresh read-only model verifies accuracy, scope, placement, related pages and
addressed review threads. A separate publisher imports only Markdown data,
reapplies the guards, runs the type check and production build, and appends a
DCO-signed bot commit with a normal push. Changed PR heads, docs main, or
feedback invalidate publication. The source revision stays pinned for the whole
round and is recorded in the result and PR check; an advancing source branch
invalidates the next sweep's cache rather than discarding completed model work.
Correct PRs may validate without a repair.
After a passing review and build, maintenance marks drafts ready for review if
all review threads are resolved, no outstanding change request or failed check
remains, and fresh feedback still matches the reviewed snapshot. Only
independently verified bot-only review threads can be resolved automatically;
human threads require manual resolution. Dry runs never change draft status.
The workflow never approves or merges PRs. The result records `marked_ready`
and the reason promotion occurred or was deferred.

One status comment and a `Docs maintenance` check on the actual PR head record
the outcome. Unchanged successful work is cached until source, docs, PR content
or feedback changes. Three unsuccessful content rounds or three incomplete
operational attempts stop retries and require human attention. `force=true`
explicitly resumes one PR. Rejections cannot publish; workflow success alone is
not proof of acceptance—inspect `result.json` and the PR check. Context, full
patch, review verdict and publication result are retained for 14 days.

After merge, dispatch maintenance directly, with `apply=false` to validate without
repository writes:

```sh
gh workflow run docs-pr-maintenance.yml --repo smg-project/smg-docs \
  --ref main -f pr_number=121 -f apply=false
```

`force` optionally resumes a stopped PR and `feedback` supplies source-backed
feedback. Both require one explicit PR number. Manual apply defaults to false;
scheduled sweeps apply repairs. The workflow uses `GITHUB_TOKEN` with read
permissions for model work
and scoped contents/pull-requests/checks write permissions for publication.

### Maintaining release PRs

The same sweep picks up open release snapshot PRs (`docs-release-sync` marker,
bot author, `docs/release-<tag>-<sha>` branch) that have unchecked final-review
items, and runs `docs-release-pr-worker.yml` for each, one PR at a time.
`release_maintenance.py` does the work:

- **Prepare** authenticates the PR, reads the pinned release from the
  snapshot's `sync.json`, verifies it with the GitHub release, and refuses a PR
  that changes anything outside its version folder, its images and the
  registry. It takes up to 16 unchecked items.
- **Repair**, one job per item: a writer gets the item's pages, the pages its
  reviewer named in `related_fixes`, the finding, linked pages, regression
  checks, trusted PR feedback, and the source at the release SHA. It may edit
  only those existing pages.
- **Review**, one job per item: a fresh read-only reviewer audits the item's
  pages, plus any related page the writer changed, as whole pages against the
  release source, with the same four gates as the release audit. Deterministic
  reader rules can only reject.
- **Publish** applies the accepted repairs. If two accepted items changed the
  same page, the later one is deferred to the next round. It runs `test:docs`,
  `check` and `build`; if they fail, nothing is accepted. Accepted pages go into
  one DCO-signed bot commit with a normal push. The checklist is then updated:
  accepted items are checked, and a rejected item's finding is replaced with
  the new review, which the next round works from. When every item is checked
  and no review thread, change request or failed check remains, the PR is
  marked ready for review.

An item can pass without a commit when the writer finds the finding wrong and
the fresh reviewer agrees. A changed PR head, checklist or feedback discards the
round. Docs main advancing does not: the snapshot is pinned to its release.
Rounds that accept nothing count toward the same three-round limit as nightly
PRs; a round that accepts at least one item resets it. `force`, `feedback` and
`apply=false` work as for nightly PRs, for example:

```sh
gh workflow run docs-pr-maintenance.yml --repo smg-project/smg-docs \
  --ref main -f pr_number=872 -f apply=false
```

### Bounded reader-facing editing

Nightly and maintenance writers run a preflight check before exporting Markdown.
It records the draft diff and path/line diagnostics for code-change citations.
Every nonempty draft gets one focused Fable editing pass to repair citations,
remove redundant version narration, and shorten dense implementation explanations. No-change
writers skip it. The original draft/diagnostics are retained as an artifact.
Export still rejects remaining citations, scope/size violations are immediately
fatal, and independent review and site checks remain mandatory. Untouched legacy
citations are not rejected. The editor may only change the original concern.

## Version routing and release snapshots

For release-audit debugging, dispatch `nightly-doc-sync.yml` with
`release_diagnostic_run` set to an earlier nightly run that uploaded all writer
bundles, and `release_diagnostic_batches` set to one to eight batch numbers (for
example `0,6,13,23,34`). Include the owning batches of any related pages named in
the rejected review: unchanged checkpoint pages remain review context, and a
writer cannot fix a contradiction outside its assigned paths. This forces
dry-run mode and uses a separate concurrency group,
so it can run alongside a full audit. The checkpoint must have exactly the same
release SHA, documentation base, seed, manifest and batch layout. Only validated
Markdown bundles are reused; old review approvals are never imported. Selected writers
retain their original page allowlists and see the complete checkpoint for context.
Set `release_diagnostic_stage` to `repair` or `repair-followup` when that stage
uploaded a complete set of corrected bundles. This retains corrections already
made by the earlier audit instead of reintroducing its first-draft defects.
The selected stage must contain every original batch; missing or invalid data
fails without falling back to an older draft or mixing stages. Review approvals
are never imported, even from a completed repair stage.
To continue a failed diagnostic, use its run ID and stage `diagnostic`. Preparation
reconstructs that exact proposal from its frozen baseline and every selected
writer output, validates all selected review hashes, and supplies only negative
findings as repair guidance. Accepted page corrections are retained. Select the
owning batches of all remaining defects; writers receive the repair prompt
instead of starting a new draft. Missing, stale, unchanged or fully accepted
checkpoints fail closed. Historical findings are never approval evidence, and
fresh reviews must satisfy the current regression catalog.
An unchanged proposal is rejected before independent review. Diagnostics stop
after strict reviews of the selected batches: they cannot finalize, publish,
enter the two-pass repair pipeline, or provide approval evidence for a full run.
Use them to debug a specific content defect, then run the complete workflow on
the final revision before opening the implementation PR.

To repair a completed full run that failed final content review, set
`release_resume_run` to that run and `release_resume_batches` to every failed
batch plus any related page owners identified in the findings. Resume requires
complete final bundle coverage and all final review records from the same frozen
release/base/seed/batch layout. A run cancelled during final review may be
resumed from the final review records it kept, as long as at least one of them
is a rejection. Missing records only omit repair guidance, because every page is
reviewed again from scratch. It reconstructs each batch from the retained
baseline, writer output, first repair and second repair, in that order; repair
stages may cover only selected batches. Final review hashes must match the
reconstructed proposal. If main advanced only through edits to existing
main Markdown pages, resume permits it only when the release seed, source,
navigation and batch layout are unchanged. It retains the original base and
hashes for every correction and review; final publication applies the existing
freshness checks to the latest main. Other base changes require a fresh audit.
It validates their hashes and copies only the
Markdown and negative repair guidance. Initial writing and review are skipped;
the selected batches enter the existing repair stage. Every page then gets a
fresh independent review against the changed whole snapshot, followed by the
existing optional second correction pass, site/build checks and dry-run
publication. The initial proposal must change; prior approvals cannot authorize
it. Resume forces dry-run and cannot be combined with diagnostic mode. It avoids
regenerating accepted content, not the final validation gates. Unlike a
diagnostic, it may select any number of batches.

A full audit's final review is advisory. Every release since v1.14.0 ended with
some of its roughly 45 batches rejected, often for text inherited unchanged from
main, so an all-pass gate held every release's documentation back. Now, once the
two repair passes and the final review have run, the audit publishes the snapshot
anyway, as long as the site checks (`test:docs`, `check`, `build`) pass:

- With no findings, the release PR opens ready for review.
- Otherwise it opens as a **draft** whose body lists one checklist item per
  rejected batch: its pages, failed gates, the pages the reviewer named in
  `related_fixes`, and the finding (each cut at 4,000 characters, the body at
  60,000). A batch whose final-review job did not finish is listed as unreviewed.
  Documentation PR maintenance works through the checklist (see
  [Maintaining release PRs](#maintaining-release-prs)); a maintainer can also
  fix an item on the PR branch, or check it to dismiss a false positive.

Stale or malformed review evidence (a hash that does not match the assembled
snapshot) still fails the run. Resume and `release_publish_run` runs keep the
all-pass gate, since they exist to reach or reuse an all-pass review.

The `release-continue` job now acts only when an audit failed after every final
review recorded a verdict (for example, the site checks failed). It queues a
resume run for the rejected batches plus the owners of every page their
reviewers listed in `related_fixes`, marked with `release_auto_round`. When such
an automatic round passes, it queues `release_publish_run` for itself with
`dry_run: false`, which opens the release PR. After four automatic rounds, or
when the audit failed before every final review recorded a verdict, the job
only prints the manual resume inputs. Never cancel a run during final review:
the unfinished reviews' findings are lost. Queued runs wait behind the current
run in the same concurrency group; GitHub keeps only the newest waiting run, so
a scheduled nightly queued meanwhile replaces a waiting automatic round and
starts a fresh audit.

To publish a successful full audit without regenerating its documentation, set
`release_publish_run` to that run ID. Keep `dry_run: true` to test the publication
path; set it to `false` to open the release PR. This mode cannot be combined with
resume or diagnostic inputs. The selected run must have completed all page
reviews and final site/build checks successfully, originate from this repository's
nightly workflow, and use an ancestor revision with unchanged review instructions
and regression checks. Diagnostic and publication-only runs cannot supply approvals.

Publication reconstructs the exact reviewed snapshot and checks every page scope,
whole-snapshot hash, review verdict and current reader rule. It then repeats the
version/link/type/build checks and release/base freshness checks. Changed inputs,
missing approvals, or changed page bytes fail closed; no writer or model reviewer
runs. This preserves a successful correction instead of starting a new generation.
The original resume mode remains dry-run-only and still requires fresh reviews.

Full release stages and selected diagnostic batches run at most forty jobs
concurrently. They share the runner pool; any excess jobs wait for a runner. This changes scheduling, not source coverage, model effort, review
requirements or publication gates.

Before ordinary discovery, `snapshots.py detect` resolves GitHub's latest published
non-draft, non-prerelease SMG tag. It never treats a prepared folder as proof of a
release. A latest release older than the newest registered docs version leaves
that prepared version untouched (for example v1.12.0 while v1.13.0 is prepared).
When that prepared version actually ships, it is audited despite already existing.

`docs-release-snapshot.yml` reconciles a newly published tag when its `sync.json`
does not record the same verified release identity. It preserves existing snapshot
Markdown and images, copies missing pages/assets from main, and freezes navigation
and aliases. Writers audit at most two pages per batch, with a 48 KiB reading
budget based on the larger of each snapshot/main page; larger pages run alone.
Ordinary batches have a 240-turn hard limit; isolated oversized pages receive
400 turns for both writing and independent review, with completion headroom.
They audit against the immutable release
checkout: remove main-only behavior, correct stale claims, and add missing released
behavior. Every page, including unchanged pages, requires independent review.
Every writer and reviewer receives an untruncated main-to-snapshot diff so
released material missing from an existing snapshot is visible. Known defects
live in `release-regressions.json`, scoped to an exact source SHA and affected
pages. Add source-backed cases when an audit misses a contract; update them only
after verifying a different release. They are investigation questions, never
pre-approved claims. Independent reviewers must return a source-evidenced result
for every applicable case; a false result rejects content, and missing/duplicate
results fail validation. Other releases do not inherit version-specific claims.
The complete page audit remains required in addition to these checks.
All writer batches are assembled before reviewers check cross-page consistency.
Deterministic reader checks cover the complete release pages, including inherited
PR/source citations and unreleased narration. These findings are appended to the
review and cannot be overridden by an accepting model verdict.
Each batch's `batch.json` lists `related_pages`: pages in other batches that link
to or from its pages in the current snapshot. Writers, repairers and reviewers
check every shared contract against them, because parallel writers otherwise
leave contradictions for final review. Reviewers name pages outside their batch
that must change in `related_fixes`.
Valid negative verdicts allow at most two correction passes in separate writer jobs.
Repair selects the rejected batches plus the owners of pages named in
`related_fixes`. An older review that reports a cross-page inconsistency
without that field still selects every batch, because the affected page is not
inferred from prose. Each writer reads all
validated negative findings and corrects only implicated claims on its assigned
pages, including failed source-pinned checks. Unrelated paragraphs and tables stay
unchanged; correction is not another rewrite or completeness audit. Missing,
malformed or stale review evidence remains fatal. Repairs
keep the original page allowlists; every page is then independently reviewed again
in pristine read-only jobs. Each verdict binds both its own batch and the entire
assembled snapshot, so a changed related page invalidates earlier reviews. A
remaining negative verdict after the second pass blocks publication. New findings
after the first correction feed the second pass. Each pass must change the
rejected snapshot before any fresh review; the workflow never retries reviews
until an unchanged proposal happens to pass.
Only data crosses into pristine review/publication jobs. Missing, rejected,
wrong-base or altered bundles block the entire snapshot PR. Unsupported pages
may be removed along with their navigation entry; dangling links fail site tests.

Before final site validation, publication can refresh to a newer main commit
when only existing working Markdown pages changed and the frozen snapshot seed
is identical. Reviewed release bytes and their hashes stay fixed. New/deleted
pages, release content, assets, navigation, registry or tooling changes require a
fresh audit. All-version page/link/navigation tests, type checks and the production
build run on the refreshed tree. Publication rechecks release identity, the
validated main revision and daily quota; a later race still fails safely.
A release PR uses `docs/release-vX.Y.Z-<sha>` and contains one release lifecycle
concern, including the mechanical snapshot copy. This whole-snapshot operation
is exempt from the ordinary 999-line cap; normal main/maintenance PRs retain it.
No automatic merge occurs. The snapshot's `sync.json` becomes durable only after
merge. An open release PR suppresses duplicates while main documentation can
continue; a newer release gets a separate audit. Release branches are never
updated while referenced by an open PR. A retry after a closed PR or an interrupted
publish reuses the release branch with an explicit force-with-lease against its
observed head; concurrent updates fail safely. Older snapshots remain fixed.

Completed release audits also feed explicit correction candidates into main
discovery. The collector reads committed version `sync.json` records from the
pinned docs main revision, verifies their source/doc ancestry, and reconstructs
each changed page's pre-audit seed. Prepared or unmerged snapshots have no input.
Only audit changes still different from main become candidates, with complete
audit and main-versus-release diffs retained as evidence files.

Each candidate has one subsystem owner. Discovery must record a source-backed
`proposed`, `covered`, `not_applicable`, or `deferred` disposition for every assigned
candidate. These are hypotheses, not transferred release approvals: writers and
independent reviewers still verify current SMG main. Intentional version differences
must be preserved. A page can yield several separate `release-audit-*` concerns,
using current main as the verification baseline; the normal scope, placement,
999-line limit, 100-PR daily cap and publication checks remain unchanged.

Candidates are rebuilt from Git each night, so expired run artifacts cannot lose
them. The retained production report prioritizes previously deferred/new candidates;
old dispositions never authorize publication on new source. Candidate/topic identities
remain deduplicated across advancing source baselines, including merged/declined
PRs. Reports expose every disposition, including missing scans as deferred. The
release snapshot itself is never changed by main catch-up.

On nights without a new release requiring work, only main is audited. Discovery
also proposes bounded `version-context-*` cleanup concerns so pre-versioning prose
is gradually reconciled against current code. Their source commit is a verification
baseline, not necessarily the introducing change. Main source evidence is immutable
within a run, and every introducing change must be its ancestor. Maintenance uses
the same main contract and does not apply ordinary concern repairs to whole-release
snapshot PRs, which have their own complete review pipeline.

New Unreleased/current-main labels and code-change citations remain forbidden in
prose: the main banner already communicates development status. Literal versions
in commands, image tags and compatibility requirements remain useful. Closed
`docs-awaiting-release` concerns can now return for main docs; declined/merged
concerns remain deduplicated. The source patch is kept in full for focused reads,
including commits larger than 2 MiB. The document line limit is unchanged.

The rollout baseline is v1.12.0: existing historical snapshots are not retroactively
claimed as audited. Every later published release is eligible regardless of any
newer version folder prepared in advance.
