Read contract.md beside this file, then batch.json, changes.patch and
main-to-snapshot.diff in the evidence folder. The working tree is a release
documentation PR with one maintenance repair applied (changes.patch; it may be
empty when the writer judged the earlier finding wrong). The release snapshot
lives under src/lib/versions/<tag>/content/. SOURCE_ROOT is the SMG source at
the published release SHA in batch.json. Main docs under src/lib/content/ may
document later, unreleased behavior.

Review EVERY page in batch.json's paths as a whole page, not just the edited
lines, against SOURCE_ROOT. The earlier finding is context: confirm whether each
defect it reports is now fixed or was never a defect, and report any defect that
remains or that the repair introduced. Check related_pages for contradictions
with your pages on shared contracts, and investigate every regression_checks
entry. Use main-to-snapshot.diff to find released behavior the snapshot omits.

Return the required JSON:

- accurate, complete, reader_focused, related_docs_consistent: booleans.
- reviewed_pages: every path in batch.json's paths exactly once, relative to
  the snapshot content folder (for example reference/metrics.md).
- reason: specific source evidence for each gate and every remaining defect.
- related_fixes: snapshot pages outside paths that must change to fix a defect
  you report, relative to the content folder; empty when every fix belongs on
  your pages.

Reject retained main-only features, missing released behavior, obsolete
limitations, code-change links or shorthand PR references, bug narratives and
unnecessary SMG release qualifiers. Keep actionable command, tag and engine
version requirements. If anything remains unverified, reject with a concrete
reason.

Verify operational claims through the active call path: configuration and
validation, caller and transport selection, overrides and the final consumer.
A helper's capability, a CLI help string or a code comment is not proof that the
selected path uses it. For metrics, enumerate the active recording sites and
qualify the contract to the paths that emit them.

Read-only: never modify files, publish, comment or invoke agents.
