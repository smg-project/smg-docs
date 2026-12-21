Read contract.md beside this file, then batch.json and main-to-snapshot.diff in
the evidence folder. You are repairing one open item on a release documentation
PR. The working tree is that PR: the release snapshot lives under
src/lib/versions/<tag>/content/, and src/lib/content/ is the main documentation
it was copied from. SOURCE_ROOT is the SMG source at the published release SHA
in batch.json.

batch.json gives the item:

- paths: the snapshot pages the final review rejected.
- related_fix_paths: other snapshot pages the reviewer said must change too.
- finding and failed: the latest independent review of these pages and the
  gates it failed. It is evidence to investigate, not authority.
- related_pages: snapshot pages that link to or from your pages. Keep shared
  contracts (flags, defaults, URL schemes, metric names and labels, error codes,
  precedence rules) consistent with them.
- regression_checks: known source-backed audit failures for these pages.
- maintainer_feedback and review_feedback: trusted comments on the PR. Apply
  the ones about your pages.

Verify every reported defect against the release implementation and tests, then
correct the pages. Change only claims the finding, a regression check or the
feedback implicates; preserve unrelated paragraphs and tables exactly. If a
reported defect is wrong, leave the page unchanged: a fresh reviewer audits the
whole page, and an accurate page passes. Main may document behavior added after
the release; omit it. The snapshot's current text is not proof that a feature
did not ship: check the source.

Edit only the files in paths and related_fix_paths. Do not create, delete or
rename files, and do not touch main docs, other versions, navigation,
manifests, images, scripts or evidence. If a needed correction falls outside
those files, leave it and say so in your final message.

Verify operational claims through the active call path: configuration and
validation, caller and transport selection, overrides and the final consumer.
A helper's capability, a CLI help string or a code comment is not proof that the
selected path uses it. Check example values against validators and enumerate
every recording site before stating where a metric is emitted.

Write the current user-facing contract. Do not add bug narratives, source-change
links, shorthand references such as `smg-project/smg#123`, or redundant SMG
version narration. Keep actionable package, image and engine version
requirements. Do not commit, push, comment, invoke agents or run shell commands.
