"""Work through the final-review checklist of an open release snapshot PR.

A full release audit opens its PR as a draft when the final review rejected
batches, with one checklist item per rejected batch (snapshots.checklist_item).
Each maintenance round repairs every unchecked item in its own writer job, has a
fresh read-only reviewer check the batch against the release source, and then:

- commits the accepted repairs to the PR branch with a normal push;
- checks off accepted items and replaces a rejected item's finding with the
  new review, so the next round works from it;
- marks the PR ready for review once every item is checked and no review
  thread or change request is open.

A maintainer can check an item by hand to dismiss a false positive. Rounds that
accept nothing count against maintenance.MAX_ATTEMPTS.
"""

import difflib
import hashlib
import html
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

import maintenance as m
import nightly_docs as docs
import releases
import snapshots as s

MAX_BATCHES = 16
MARKER = re.compile(re.escape(s.MARKER) + r'(v\d+\.\d+\.\d+):([0-9a-f]{40}) -->')


def eligible(pr):
    """Authenticate a release PR the release audit opened; return its pinned release."""
    match = MARKER.match(pr.get('body') or '')
    if (not match or pr['state'] != 'open'
            or pr['user']['login'] != 'github-actions[bot]'
            or pr['head']['repo'] is None
            or pr['head']['repo']['full_name'] != m.repo()
            or pr['base']['repo']['full_name'] != m.repo()
            or pr['base']['ref'] != 'main'):
        raise ValueError('Not an eligible, open, same-repository release docs PR')
    tag, sha = match.groups()
    if pr['head']['ref'] != s.branch({'tag': tag, 'sha': sha}):
        raise ValueError('Release PR branch does not match its release')
    return tag, sha


def is_release_pr(pr):
    return MARKER.match(pr.get('body') or '') is not None


def content_root(tag):
    return s.root(tag) + 'content/'


def snapshot_path(tag, page):
    """A checklist page, relative to the snapshot content folder, as a repository path."""
    if not s.page_path(page):
        raise ValueError(f'Invalid snapshot page in the checklist: {page!r}')
    return content_root(tag) + page


def signature(pr, details, extra):
    """Rerun when the PR head, checklist, draft state or trusted feedback change.

    Unlike nightly PRs, docs main is not part of the key: a release snapshot is
    pinned to its release and does not need revalidation when main advances.
    """
    substantive = {key: value for key, value in details.items()
                   if key not in {'unresolved_threads', 'protected_threads'}}
    substantive['threads'] = [m.stable_thread(t) for t in details.get('threads', [])]
    return hashlib.sha256(json.dumps(['release-maintenance-v1', pr['head']['sha'], pr.get('body'),
                                      pr.get('draft'), substantive, extra], sort_keys=True).encode()).hexdigest()


def candidate(pr, force):
    """Selection for a scheduled sweep: an open release PR with unchecked items."""
    eligible(pr)
    if not [item for item in s.checklist(pr['body']) if not item['done']] and not pr.get('draft'):
        return None
    details, state, _ = m.feedback(pr)
    extra = os.getenv('EXTRA_FEEDBACK') or state.get('extra_feedback', '')
    action = m.decision(state, signature(pr, details, extra), force)
    return None if action in {'needs-human', 'cached'} else {'number': pr['number']}


def check_scope(tag, head, main):
    """The PR may change only its own version folder, its images and the registry."""
    fork = docs.git('merge-base', main, head)
    for line in docs.git('diff', '--name-status', fork, head).splitlines():
        status, path = line.split('\t', 1)
        if path != s.REGISTRY and not path.startswith((s.root(tag), f'static/versions/{tag}/')):
            raise ValueError('Release PR changes files outside its version; human review required')
        if status not in {'A', 'M'}:
            raise ValueError('Release PR renames or deletes files; human review required')


def load_pr(number):
    pr = m.api(f'repos/{m.repo()}/pulls/{number}')
    tag, sha = eligible(pr)
    head, main = pr['head']['sha'], m.current_base()
    docs.mutate_git('fetch', '--no-tags', 'origin', main, head)
    sync = json.loads(docs.git('show', f'{head}:{s.root(tag)}sync.json'))
    release = sync['source_release']
    if (release.get('tag'), release.get('sha')) != (tag, sha):
        raise ValueError('Release PR snapshot does not match its marker')
    releases.verify(release)
    check_scope(tag, head, main)
    return pr, release


def items_for_round(tag, head, body):
    """Unchecked items, with validated page paths, oldest batch first."""
    selected = []
    for item in s.checklist(body):
        if item['done']:
            continue
        pages = [snapshot_path(tag, page) for page in item['pages']]
        related = []
        for page in item['related_fixes']:
            page = page.strip().lstrip('./').removeprefix(content_root(tag))
            if s.page_path(page) and snapshot_path(tag, page) not in pages:
                related.append(snapshot_path(tag, page))
        for path in pages + related:
            if docs.git('ls-tree', head, '--', path).split()[:1] != ['100644']:
                raise ValueError(f'Checklist page is missing or not a regular file: {path}')
        selected.append({**{key: item[key] for key in ('batch', 'pages', 'failed', 'related_fixes', 'reason')},
                         'paths': pages, 'related_paths': sorted(set(related))})
    if len({item['batch'] for item in selected}) != len(selected):
        raise ValueError('Duplicate checklist batches; human review required')
    return selected[:MAX_BATCHES]


def prepare(number, directory, apply, force):
    directory.mkdir(parents=True, exist_ok=True)
    pr, release = load_pr(number)
    details, state, state_id = m.feedback(pr)
    extra = os.getenv('EXTRA_FEEDBACK') or state.get('extra_feedback', '')
    run_url = f"https://github.com/{m.repo()}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    items = items_for_round(release['tag'], pr['head']['sha'], pr['body'])
    ctx = {'number': number, 'head': pr['head']['sha'], 'base': pr['base']['sha'], 'code_sha': release['sha'],
           'release': release, 'branch': pr['head']['ref'], 'body': pr['body'], 'draft': pr.get('draft'),
           'items': items, 'feedback': details, 'state': state, 'state_id': state_id,
           'extra_feedback': extra, 'signature': signature(pr, details, extra), 'run_url': run_url}
    action = 'promote' if not items else m.decision(state, ctx['signature'], force)
    ctx['action'] = action
    if action == 'work':
        ctx['attempts'] = 1 if force else state.get('attempts', 0) + 1
        ctx['infrastructure_attempts'] = 1 if force else state.get('infrastructure_attempts', 0) + 1
        if apply:
            m.save_state(ctx, {'phase': 'working', 'attempts': ctx['attempts'] - 1,
                               'infrastructure_attempts': ctx['infrastructure_attempts'],
                               'head': ctx['head'], 'base': ctx['base'], 'code_sha': ctx['code_sha'],
                               'run_url': run_url, 'extra_feedback': extra,
                               'reason': f'Repairing checklist batches '
                                         f'{", ".join(str(i["batch"]) for i in items)}.'})
    elif action == 'promote' and apply:
        promoted, reason = promote(ctx)
        print(reason)
    m.reject_secrets(json.dumps(ctx))
    s.write_json(directory / 'context.json', ctx)
    m.output(work=str(action == 'work').lower(), source=release['sha'], head=ctx['head'],
             matrix={'include': [{'batch': item['batch']} for item in items]})


def item(ctx, batch):
    matches = [value for value in ctx['items'] if value['batch'] == batch]
    if len(matches) != 1:
        raise ValueError('Batch is not part of this maintenance round')
    return matches[0]


def restore(ctx, directory, batch):
    """Check out the PR head and write this batch's evidence for the writer."""
    docs.mutate_git('fetch', '--no-tags', 'origin', ctx['head'])
    docs.mutate_git('checkout', '--detach', ctx['head'])
    value = item(ctx, batch)
    tag = ctx['release']['tag']
    prefix = content_root(tag)
    texts = {str(p): p.read_text() for p in sorted(Path(prefix).rglob('*.md'))}
    own = set(value['paths'])
    related = sorted({target for path in own for target in s.page_links(path, texts[path])
                      if target in texts} | {path for path, text in texts.items()
                                             if path not in own and s.page_links(path, text) & own} - own)
    diff = []
    for path in value['paths'] + value['related_paths']:
        main = Path(docs.DOC_ROOT + path.removeprefix(prefix))
        diff.append(''.join(difflib.unified_diff(
            main.read_text().splitlines(keepends=True) if main.is_file() else [],
            texts[path].splitlines(keepends=True), fromfile=str(main), tofile=path)))
    evidence = directory / f'batch-{batch}'
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / 'main-to-snapshot.diff').write_text(''.join(diff))
    s.write_json(evidence / 'batch.json', {
        'release': ctx['release'], 'batch': batch, 'paths': value['paths'],
        'related_fix_paths': value['related_paths'], 'related_pages': related,
        'failed': value['failed'], 'finding': value['reason'],
        'regression_checks': s.regression_checks({'release': ctx['release'], 'batches': [value['paths']]}, 0),
        'maintainer_feedback': ctx['extra_feedback'],
        'review_feedback': {key: ctx['feedback'][key] for key in ('comments', 'reviews', 'threads')}})


def changed_files():
    changed = set(docs.git('diff', '--name-only', 'HEAD').splitlines())
    changed.update(docs.git('ls-files', '--others', '--exclude-standard').splitlines())
    return changed


def export(ctx, directory, batch):
    """Keep only Markdown edits within this item's pages and the pages it names."""
    value = item(ctx, batch)
    allowed = set(value['paths'] + value['related_paths'])
    if docs.git('rev-parse', 'HEAD') != ctx['head']:
        raise ValueError('Release maintenance writers must not commit')
    changed = changed_files()
    if not changed <= allowed:
        raise ValueError('Writer changed files outside its checklist item: '
                         + ', '.join(sorted(changed - allowed)))
    files = {}
    for path in sorted(changed):
        p = Path(path)
        if not p.is_file() or any(q.is_symlink() for q in (p, *p.parents)) or p.stat().st_mode & 0o111:
            raise ValueError('Writers may only edit existing regular snapshot pages')
        content = p.read_text()
        if '\0' in content or len(content.encode()) > 2 * 1024 * 1024:
            raise ValueError('Invalid snapshot Markdown')
        files[path] = content
    m.reject_secrets(json.dumps(files))
    s.write_json(directory / f'bundle-{batch}.json', {'batch': batch, 'head': ctx['head'], 'files': files})


def bundle(ctx, directory, batch):
    value = s.read_json(directory / f'bundle-{batch}.json')
    allowed = set(item(ctx, batch)['paths'] + item(ctx, batch)['related_paths'])
    if (value.get('batch') != batch or value.get('head') != ctx['head']
            or not isinstance(value.get('files'), dict) or not set(value['files']) <= allowed
            or not all(isinstance(text, str) and '\0' not in text for text in value['files'].values())):
        raise ValueError('Maintenance bundle does not match its checklist item')
    return value


def apply_bundle(value):
    for path, content in value['files'].items():
        p = Path(path)
        if not p.is_file() or any(q.is_symlink() for q in (p, *p.parents)):
            raise ValueError('Bundle targets a missing or unsafe page')
        p.write_text(content)


def import_for_review(ctx, directory, batch):
    """Apply one writer's bundle to the PR head for an independent review."""
    docs.mutate_git('fetch', '--no-tags', 'origin', ctx['head'])
    docs.mutate_git('checkout', '--detach', ctx['head'])
    value = bundle(ctx, directory, batch)
    apply_bundle(value)
    (directory / f'batch-{batch}' / 'changes.patch').write_text(docs.git('diff', ctx['head']))
    review_paths = sorted(set(item(ctx, batch)['paths']) | set(value['files']))
    evidence = s.read_json(directory / f'batch-{batch}' / 'batch.json')
    s.write_json(directory / f'batch-{batch}' / 'batch.json', {**evidence, 'paths': review_paths})


def review_export(ctx, directory, batch):
    """Validate the reviewer's verdict; deterministic reader rules can only reject."""
    value = bundle(ctx, directory, batch)
    evidence = s.read_json(directory / f'batch-{batch}' / 'batch.json')
    prefix = content_root(ctx['release']['tag'])
    raw = os.getenv('REVIEW_JSON', '')
    try:
        verdict = json.loads(raw)
        if (not all(type(verdict.get(key)) is bool for key in s.REVIEW_GATES)
                or not isinstance(verdict.get('reason'), str) or not verdict['reason'].strip()
                or not isinstance(verdict.get('related_fixes'), list)
                or not all(isinstance(path, str) for path in verdict['related_fixes'])
                or sorted(verdict.get('reviewed_pages') or []) !=
                sorted(path.removeprefix(prefix) for path in evidence['paths'])):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        verdict = {**{key: False for key in s.REVIEW_GATES}, 'related_fixes': [],
                   'reason': 'The review did not complete with a valid verdict for every page.'}
    texts = {path: Path(path).read_text() for path in evidence['paths']}
    violations = [{'path': path, 'line': number, 'rule': rule} for path, text in texts.items()
                  for number, line in enumerate(text.splitlines(), 1) for rule in docs.reader_line_rules(line)]
    if violations:
        verdict['reader_focused'] = False
        verdict['reason'] += '\nDeterministic reader-contract findings: ' + json.dumps(violations)
    m.reject_secrets(json.dumps(verdict))
    s.write_json(directory / f'review-{batch}.json', {'batch': batch, 'bundle_sha': s.bundle_hash(value),
                                                      'verdict': verdict})


def outcome(ctx, directory):
    """Accept reviewed batches whose edits do not overlap an earlier accepted batch."""
    accepted, rejected, touched = [], {}, {}
    for value in ctx['items']:
        batch = value['batch']
        try:
            change = bundle(ctx, directory, batch)
            record = s.read_json(directory / f'review-{batch}.json')
            if record.get('batch') != batch or record.get('bundle_sha') != s.bundle_hash(change):
                raise ValueError('Stale review')
        except (FileNotFoundError, ValueError, json.JSONDecodeError):
            rejected[batch] = {'failed': ['reviewed'], 'related_fixes': value['related_fixes'],
                               'reason': 'The maintenance round did not complete a repair and review '
                                         'for this item; the previous finding follows.\n' + value['reason']}
            continue
        verdict = record['verdict']
        if not all(verdict[key] for key in s.REVIEW_GATES):
            prefix = content_root(ctx['release']['tag'])
            rejected[batch] = {'failed': [key for key in s.REVIEW_GATES if not verdict[key]],
                               'related_fixes': sorted({path.strip().lstrip('./').removeprefix(prefix)
                                                        for path in verdict['related_fixes']}),
                               'reason': verdict['reason']}
            continue
        overlap = sorted(set(change['files']) & set(touched))
        if overlap:
            rejected[batch] = {'failed': value['failed'], 'related_fixes': value['related_fixes'],
                               'reason': f'Deferred: batch {touched[overlap[0]]} changed the same page in this '
                                         'round. The next round retries this item; the previous finding '
                                         'follows.\n' + value['reason']}
            continue
        touched.update({path: batch for path in change['files']})
        accepted.append(batch)
    return accepted, rejected


def stage(ctx, directory):
    """Write accepted edits onto the PR head before the site checks."""
    docs.mutate_git('fetch', '--no-tags', 'origin', ctx['head'])
    docs.mutate_git('checkout', '--detach', ctx['head'])
    accepted, rejected = outcome(ctx, directory)
    for batch in accepted:
        apply_bundle(bundle(ctx, directory, batch))
    s.write_json(directory / 'outcome.json', {'accepted': accepted,
                                              'rejected': {str(k): v for k, v in rejected.items()}})


def updated_body(body, accepted, rejected):
    """Check accepted items and replace rejected items' findings with the new review."""
    for value in reversed(s.checklist(body)):
        start, end = value['span']
        if value['done']:
            continue
        if value['batch'] in accepted:
            text = s.checklist_item(value, done=True)
        elif value['batch'] in rejected:
            text = s.checklist_item({**value, **rejected[value['batch']]})
        else:
            continue
        body = body[:start] + text + body[end:]
    return body


def live(ctx):
    """Refuse to publish over a newer head, an edited checklist or new feedback."""
    pr = m.api(f'repos/{m.repo()}/pulls/{ctx["number"]}')
    eligible(pr)
    details, _, _ = m.feedback(pr)
    if (pr['head']['sha'] != ctx['head'] or pr['body'] != ctx['body']
            or signature(pr, details, ctx['extra_feedback']) != ctx['signature']):
        raise ValueError('PR head, checklist or feedback changed; discard this stale round')
    return pr


def promote(ctx):
    """Mark the draft ready once every item is checked and no discussion is open."""
    pr = m.api(f'repos/{m.repo()}/pulls/{ctx["number"]}')
    eligible(pr)
    if not pr.get('draft'):
        return False, 'PR is already ready for review.'
    if [value for value in s.checklist(pr['body']) if not value['done']]:
        return False, 'Draft retained: checklist items remain.'
    details, _, _ = m.feedback(pr)
    if details['unresolved_threads'] or details.get('changes_requested') or details.get('failed_checks'):
        return False, 'Draft retained: unresolved review threads, change requests or failed checks.'
    response = m.api('graphql', 'POST', {
        'query': 'mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id})'
                 '{pullRequest{isDraft headRefOid}}}', 'variables': {'id': pr['node_id']}})
    if response.get('errors'):
        raise ValueError('GitHub rejected draft promotion')
    promoted = response['data']['markPullRequestReadyForReview']['pullRequest']
    if promoted['isDraft'] or promoted['headRefOid'] != pr['head']['sha']:
        raise ValueError('Draft promotion did not confirm the PR head')
    return True, 'Every checklist item is checked; marked ready for review.'


def finish(ctx, directory, apply):
    result = s.read_json(directory / 'outcome.json')
    accepted, rejected = result['accepted'], {int(k): v for k, v in result['rejected'].items()}
    if os.getenv('BUILD_OK') != 'true' and accepted:
        for batch in accepted:
            rejected[batch] = {**{key: value for key, value in item(ctx, batch).items()
                                  if key in ('failed', 'related_fixes')},
                               'reason': 'The repair passed review, but the site checks (test:docs, check, '
                                         'build) failed with it; see the maintenance run. The previous '
                                         'finding follows.\n' + item(ctx, batch)['reason']}
        accepted = []
    # Commit only the accepted pages: the site checks may touch other files.
    pages = {path: text for batch in accepted for path, text in bundle(ctx, directory, batch)['files'].items()}
    if any(Path(path).read_text() != text for path, text in pages.items()):
        raise ValueError('An accepted page changed during the site checks')
    paths = sorted(pages)
    remaining = len([value for value in s.checklist(ctx['body']) if not value['done']]) - len(accepted)
    reason = (f'Accepted batches: {", ".join(map(str, accepted)) or "none"}. '
              f'Still open: {remaining}.\n' + '\n'.join(
                  f'Batch {batch} ({", ".join(value["failed"])}): {value["reason"][:600]}'
                  for batch, value in sorted(rejected.items())))
    m.reject_secrets(reason)
    head, promoted, promotion = ctx['head'], False, 'Not applied.'
    if apply:
        live(ctx)
        if paths:
            docs.mutate_git('add', '--', *paths)
        if paths and docs.git('diff', '--cached', '--name-only'):
            docs.git('config', 'user.name', 'github-actions[bot]')
            docs.git('config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
            docs.mutate_git('commit', '-s', '-m', f'docs: fix {ctx["release"]["tag"]} release review findings '
                            f'(batches {", ".join(map(str, accepted))})')
            live(ctx)
            # A normal push only fast-forwards: a competing commit rejects it.
            docs.mutate_git('push', 'origin', f'HEAD:refs/heads/{ctx["branch"]}')
            head = docs.git('rev-parse', 'HEAD')
        body = updated_body(ctx['body'], set(accepted), rejected)
        if body != ctx['body']:
            m.reject_secrets(body)
            m.api(f'repos/{m.repo()}/pulls/{ctx["number"]}', 'PATCH', {'body': body})
        m.record_check(ctx, head, remaining == 0, reason)
        if remaining == 0:
            promoted, promotion = promote(ctx)
        current = m.api(f'repos/{m.repo()}/pulls/{ctx["number"]}')
        details, _, _ = m.feedback(current)
        attempts = 0 if accepted else ctx['attempts']
        m.save_state(ctx, {'phase': 'ready' if remaining == 0 else
                           ('needs-human' if attempts >= m.MAX_ATTEMPTS else 'needs-repair'),
                           'attempts': attempts, 'infrastructure_attempts': 0, 'head': head,
                           'base': current['base']['sha'], 'code_sha': ctx['code_sha'], 'reason': reason,
                           'signature': signature(current, details, ctx['extra_feedback']),
                           'extra_feedback': ctx['extra_feedback'], 'run_url': ctx['run_url']})
    s.write_json(directory / 'result.json', {'number': ctx['number'], 'applied': apply, 'accepted': accepted,
                                             'rejected': sorted(rejected), 'head': head, 'remaining': remaining,
                                             'marked_ready': promoted, 'reason': reason})
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write(f'Release PR #{ctx["number"]}: accepted {len(accepted)}, still open {remaining}; '
                      f'{"applied" if apply else "dry run, no repository writes"}. {promotion}\n\n'
                      f'<pre>{html.escape(reason)}</pre>\n')


def failure(ctx):
    """An incomplete round is not charged to the content budget."""
    current = m.api(f'repos/{m.repo()}/pulls/{ctx["number"]}')
    if current['state'] != 'open':
        return
    infrastructure = ctx['infrastructure_attempts']
    state = {'phase': 'needs-human' if infrastructure >= m.MAX_INFRASTRUCTURE_ATTEMPTS else 'retry-infrastructure',
             'attempts': ctx['attempts'] - 1, 'infrastructure_attempts': infrastructure,
             'head': current['head']['sha'], 'base': current['base']['sha'], 'code_sha': ctx['code_sha'],
             'extra_feedback': ctx['extra_feedback'], 'run_url': ctx['run_url'],
             'reason': 'A worker or publication step failed before the round completed. The content-repair '
                       'budget was not charged; no checklist item changed.'}
    m.save_state(ctx, state)
    m.record_check(ctx, current['head']['sha'], False, state['reason'])


def main():
    directory = Path(os.environ.get('MAINTENANCE_DIR', os.environ.get('RUNNER_TEMP', '/tmp') + '/docs-maintenance'))
    command = sys.argv[1]
    number = int(os.getenv('PR_NUMBER') or '0')
    apply = os.getenv('APPLY') == 'true'
    if command == 'prepare':
        prepare(number, directory, apply, os.getenv('FORCE') == 'true')
        return
    ctx = s.read_json(directory / 'context.json')
    batch = int(os.getenv('BATCH') or '-1')
    commands = {'restore': lambda: restore(ctx, directory, batch),
                'export': lambda: export(ctx, directory, batch),
                'import': lambda: import_for_review(ctx, directory, batch),
                'review-export': lambda: review_export(ctx, directory, batch),
                'stage': lambda: stage(ctx, directory),
                'finish': lambda: finish(ctx, directory, apply),
                'failure': lambda: failure(ctx)}
    if command not in commands:
        raise ValueError('Unknown release maintenance command')
    commands[command]()


if __name__ == '__main__':
    main()
