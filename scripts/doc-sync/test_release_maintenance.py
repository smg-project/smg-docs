"""Release PR maintenance: checklist parsing, scoped repairs and guarded publication."""

import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from git_test_support import isolate_git

import maintenance as m
import release_maintenance as rm
import snapshots as s

RELEASE = {'id': 13, 'tag': 'v1.13.0', 'sha': 'a' * 40,
           'published_at': '2026-10-14T18:00:00Z', 'url': 'https://example/v1.13.0'}
ROOT = s.root(RELEASE['tag']) + 'content/'


def finding(batch, pages, reason='The default is wrong.', related=()):
    return {'batch': batch, 'pages': list(pages), 'failed': ['accurate'],
            'related_fixes': list(related), 'reason': reason}


def body(findings, done=()):
    head = s.release_marker(RELEASE) + '\n\nIntro.\n\n'
    return head + ''.join(s.checklist_item(f, f['batch'] in done) for f in findings) + '\nSource: x'


def details():
    return {'comments': [], 'reviews': [], 'threads': [], 'failed_checks': [],
            'unresolved_threads': [], 'protected_threads': [], 'changes_requested': []}


def pull(text, head='b' * 40, draft=True):
    return {'number': 9, 'state': 'open', 'draft': draft, 'node_id': 'PR_9', 'body': text,
            'user': {'login': 'github-actions[bot]'},
            'head': {'sha': head, 'ref': s.branch(RELEASE), 'repo': {'full_name': 'smg-project/smg-docs'}},
            'base': {'sha': 'c' * 40, 'ref': 'main', 'repo': {'full_name': 'smg-project/smg-docs'}}}


class ChecklistTests(unittest.TestCase):
    def test_body_round_trips_and_updates_only_named_items(self):
        items = [finding(0, ['reference/a.md'], 'Wrong &#64; flag @here', ['reference/b.md']),
                 finding(3, ['reference/b.md', 'reference/c.md']), finding(5, ['reference/d.md'])]
        text = body(items, done={5})
        parsed = s.checklist(text)
        self.assertEqual([(i['batch'], i['done']) for i in parsed], [(0, False), (3, False), (5, True)])
        self.assertEqual(parsed[0]['related_fixes'], ['reference/b.md'])
        self.assertEqual(parsed[1]['pages'], ['reference/b.md', 'reference/c.md'])
        updated = rm.updated_body(text, {0}, {3: {'failed': ['complete'], 'related_fixes': [],
                                                  'reason': 'Still missing the timeout.'}})
        after = s.checklist(updated)
        self.assertEqual([(i['batch'], i['done']) for i in after], [(0, True), (3, False), (5, True)])
        self.assertEqual((after[1]['failed'], after[1]['reason']), (['complete'], 'Still missing the timeout.'))
        self.assertEqual(after[0]['reason'], parsed[0]['reason'])
        self.assertTrue(updated.startswith(s.release_marker(RELEASE)) and updated.endswith('Source: x'))

    def test_only_the_release_audit_pr_is_eligible(self):
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'smg-project/smg-docs'}):
            text = body([finding(0, ['reference/a.md'])])
            self.assertEqual(rm.eligible(pull(text)), (RELEASE['tag'], RELEASE['sha']))
            for change in [lambda p: p['user'].update(login='someone'),
                           lambda p: p['head'].update(ref='docs/release-v1.13.0-other'),
                           lambda p: p['base'].update(ref='release'),
                           lambda p: p.update(body='Intro\n' + text)]:
                pr = pull(text)
                change(pr)
                with self.assertRaises(ValueError):
                    rm.eligible(pr)

    def test_checklist_pages_must_be_snapshot_pages(self):
        for page in ['../secrets.md', 'reference/a.txt', 'other/a.md', '/reference/a.md']:
            with self.assertRaisesRegex(ValueError, 'Invalid snapshot page'):
                rm.snapshot_path(RELEASE['tag'], page)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        for mocker in [patch.dict(os.environ, {'GITHUB_REPOSITORY': 'smg-project/smg-docs', 'EXTRA_FEEDBACK': '',
                                               'GITHUB_OUTPUT': os.devnull}),
                       patch.object(m, 'current_base', return_value='c' * 40),
                       patch.object(m, 'current_code', return_value='a' * 40)]:
            mocker.start(); self.addCleanup(mocker.stop)

    def test_open_release_items_are_selected_and_finished_or_exhausted_prs_are_not(self):
        text = body([finding(0, ['reference/a.md'])])
        with patch.object(m, 'feedback', return_value=(details(), {}, None)):
            self.assertEqual(rm.candidate(pull(text), False), {'number': 9})
            # Every item checked and the PR is no longer a draft: nothing to do.
            self.assertIsNone(rm.candidate(pull(body([finding(0, ['reference/a.md'])], {0}), draft=False), False))
        with patch.object(m, 'feedback', return_value=(details(), {'attempts': m.MAX_ATTEMPTS}, 1)):
            self.assertIsNone(rm.candidate(pull(text), False))
            self.assertEqual(rm.candidate(pull(text), True), {'number': 9})

    def test_unchanged_pr_is_cached_but_main_advancing_does_not_matter(self):
        text = body([finding(0, ['reference/a.md'])])
        digest = rm.signature(pull(text), details(), '')
        with patch.object(m, 'feedback', return_value=(details(), {'phase': 'ready', 'signature': digest,
                                                                  'attempts': 0}, 1)):
            moved = pull(text)
            moved['base']['sha'] = 'd' * 40
            self.assertIsNone(rm.candidate(moved, False))

    def test_sweep_routes_release_prs_to_their_own_matrix(self):
        prs = [pull(body([finding(0, ['reference/a.md'])]))]
        outputs = {}
        with patch.object(m.docs, 'pages', return_value=prs), \
                patch.object(m, 'feedback', return_value=(details(), {}, None)), \
                patch.object(m, 'output', side_effect=lambda **values: outputs.update(values)):
            m.select(0, False)
        self.assertEqual(outputs['count'], '0')
        self.assertEqual((outputs['release_count'], outputs['release_matrix']), ('1', {'include': [{'number': 9}]}))


class PublicationTests(unittest.TestCase):
    """Run real Git against a local bare remote; mock only GitHub's API."""

    def git(self, *args):
        return subprocess.check_output(['git', *args], text=True, stderr=subprocess.DEVNULL).strip()

    def setUp(self):
        isolate_git(self)
        self.old = os.getcwd()
        self.temp = tempfile.TemporaryDirectory()
        self.evidence = tempfile.TemporaryDirectory()
        self.addCleanup(self.cleanup)
        os.chdir(self.temp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        for path, text in {m.docs.DOC_ROOT + 'reference/a.md': '# A\n\nMain text.\n',
                           s.REGISTRY: '["v1.12.0"]\n'}.items():
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text)
        self.git('add', '.')
        self.git('commit', '-qm', 'main')
        self.main = self.git('rev-parse', 'HEAD')
        for path, text in {ROOT + 'reference/a.md': '# A\n\nDefault is 5. See [B](b.md).\n',
                           ROOT + 'reference/b.md': '# B\n\nDefault is 5.\n',
                           ROOT + 'reference/c.md': '# C\n\nFine.\n',
                           s.root(RELEASE['tag']) + 'sync.json': json.dumps({'source_release': RELEASE}),
                           s.REGISTRY: '["v1.13.0", "v1.12.0"]\n'}.items():
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text)
        self.git('add', '.')
        self.git('commit', '-qm', 'snapshot')
        self.head = self.git('rev-parse', 'HEAD')
        self.remote = str(Path(self.evidence.name) / 'remote.git')
        self.git('init', '--bare', '-q', self.remote)
        self.git('remote', 'add', 'origin', self.remote)
        self.git('push', '-q', 'origin', f'{self.main}:refs/heads/main', f'{self.head}:refs/heads/{s.branch(RELEASE)}')
        self.dir = Path(self.evidence.name) / 'work'
        self.dir.mkdir()
        self.text = body([finding(0, ['reference/a.md'], related=['reference/b.md']),
                          finding(1, ['reference/c.md'])])
        self.pr = pull(self.text, self.head)
        self.calls = []

        def api(endpoint, method='GET', payload=None):
            self.calls.append((endpoint, method, payload))
            if endpoint == 'repos/smg-project/smg-docs/pulls/9':
                if method == 'PATCH':
                    self.pr['body'] = payload['body']
                return copy.deepcopy(self.pr)
            if endpoint == 'graphql':
                self.pr['draft'] = False
                return {'data': {'markPullRequestReadyForReview': {'pullRequest': {
                    'isDraft': False, 'headRefOid': self.pr['head']['sha']}}}}
            return {'id': 1}
        summary = Path(self.evidence.name) / 'summary.md'
        for mocker in [patch.dict(os.environ, {'GITHUB_REPOSITORY': 'smg-project/smg-docs', 'GITHUB_RUN_ID': '5',
                                               'EXTRA_FEEDBACK': '', 'GITHUB_OUTPUT': os.devnull,
                                               'GITHUB_STEP_SUMMARY': str(summary)}),
                       patch.object(m, 'api', side_effect=api),
                       patch.object(m, 'current_base', return_value=self.main),
                       patch.object(m, 'feedback', return_value=(details(), {}, None)),
                       patch.object(rm.releases, 'verify')]:
            mocker.start(); self.addCleanup(mocker.stop)

    def cleanup(self):
        os.chdir(self.old)
        self.temp.cleanup()
        self.evidence.cleanup()

    def prepare(self):
        rm.prepare(9, self.dir, True, False)
        return s.read_json(self.dir / 'context.json')

    def repair(self, ctx, batch, edits, verdict=None):
        rm.restore(ctx, self.dir, batch)
        for path, text in edits.items():
            Path(path).write_text(text)
        rm.export(ctx, self.dir, batch)
        self.git('checkout', '-q', '--', '.')
        rm.import_for_review(ctx, self.dir, batch)
        reviewed = [p.removeprefix(ROOT) for p in s.read_json(self.dir / f'batch-{batch}' / 'batch.json')['paths']]
        raw = {key: True for key in s.REVIEW_GATES} | {'reviewed_pages': reviewed, 'reason': 'Verified.',
                                                      'related_fixes': []} | (verdict or {})
        with patch.dict(os.environ, {'REVIEW_JSON': json.dumps(raw)}):
            rm.review_export(ctx, self.dir, batch)
        self.git('checkout', '-q', '--', '.')

    def test_prepare_pins_release_and_writes_evidence_for_each_open_item(self):
        ctx = self.prepare()
        self.assertEqual([i['batch'] for i in ctx['items']], [0, 1])
        self.assertEqual(ctx['items'][0]['related_paths'], [ROOT + 'reference/b.md'])
        self.assertEqual(ctx['attempts'], 1)
        rm.restore(ctx, self.dir, 0)
        evidence = s.read_json(self.dir / 'batch-0' / 'batch.json')
        self.assertEqual(evidence['related_pages'], [ROOT + 'reference/b.md'])
        self.assertIn('Main text.', (self.dir / 'batch-0' / 'main-to-snapshot.diff').read_text())

    def test_pr_outside_its_version_is_refused(self):
        Path('src/lib/content/reference/a.md').write_text('# Changed main page\n')
        self.git('commit', '-qam', 'stray')
        self.pr['head']['sha'] = self.git('rev-parse', 'HEAD')
        self.git('push', '-q', 'origin', f'HEAD:refs/heads/{s.branch(RELEASE)}')
        with self.assertRaisesRegex(ValueError, 'outside its version'):
            self.prepare()

    def test_writer_may_edit_only_its_item_pages(self):
        ctx = self.prepare()
        rm.restore(ctx, self.dir, 1)
        Path(ROOT + 'reference/a.md').write_text('# Changed by the wrong writer\n')
        with self.assertRaisesRegex(ValueError, 'outside its checklist item'):
            rm.export(ctx, self.dir, 1)

    def test_accepted_items_are_committed_and_checked_and_rejected_items_get_the_new_finding(self):
        ctx = self.prepare()
        self.repair(ctx, 0, {ROOT + 'reference/a.md': '# A\n\nDefault is 10. See [B](b.md).\n',
                             ROOT + 'reference/b.md': '# B\n\nDefault is 10.\n'})
        self.repair(ctx, 1, {}, {'complete': False, 'reason': 'C omits the timeout.'})
        rm.stage(ctx, self.dir)
        with patch.dict(os.environ, {'BUILD_OK': 'true'}):
            rm.finish(ctx, self.dir, True)
        self.git('fetch', '-q', 'origin', s.branch(RELEASE))
        remote = self.git('rev-parse', 'FETCH_HEAD')
        self.assertEqual(self.git('rev-parse', f'{remote}^'), self.head)
        self.assertEqual(self.git('diff', '--name-only', self.head, remote).splitlines(),
                         [ROOT + 'reference/a.md', ROOT + 'reference/b.md'])
        self.assertIn('Signed-off-by', self.git('log', '-1', '--format=%B', remote))
        items = s.checklist(self.pr['body'])
        self.assertEqual([(i['batch'], i['done']) for i in items], [(0, True), (1, False)])
        self.assertEqual((items[1]['failed'], items[1]['reason']), (['complete'], 'C omits the timeout.'))
        self.assertTrue(self.pr['draft'])

    def test_last_item_accepted_marks_the_pr_ready(self):
        self.pr['body'] = self.text = body([finding(1, ['reference/c.md'])])
        ctx = self.prepare()
        self.repair(ctx, 1, {})  # The writer judged the finding wrong; the reviewer agrees.
        rm.stage(ctx, self.dir)
        with patch.dict(os.environ, {'BUILD_OK': 'true'}):
            rm.finish(ctx, self.dir, True)
        self.assertFalse(self.pr['draft'])
        self.assertEqual(self.pr['head']['sha'], self.head)  # Nothing to commit.
        self.assertTrue(s.checklist(self.pr['body'])[0]['done'])

    def test_failed_site_checks_accept_nothing(self):
        ctx = self.prepare()
        self.repair(ctx, 0, {ROOT + 'reference/a.md': '# A\n\nDefault is 10. See [B](b.md).\n'})
        rm.stage(ctx, self.dir)
        with patch.dict(os.environ, {'BUILD_OK': 'false'}):
            rm.finish(ctx, self.dir, True)
        self.git('fetch', '-q', 'origin', s.branch(RELEASE))
        self.assertEqual(self.git('rev-parse', 'FETCH_HEAD'), self.head)
        self.assertEqual([i['done'] for i in s.checklist(self.pr['body'])], [False, False])
        self.assertIn('site checks', s.checklist(self.pr['body'])[0]['reason'])

    def test_overlapping_repairs_defer_the_later_item(self):
        self.pr['body'] = self.text = body([finding(0, ['reference/a.md'], related=['reference/b.md']),
                                            finding(1, ['reference/b.md'])])
        ctx = self.prepare()
        self.repair(ctx, 0, {ROOT + 'reference/b.md': '# B\n\nFrom batch 0.\n'})
        self.repair(ctx, 1, {ROOT + 'reference/b.md': '# B\n\nFrom batch 1.\n'})
        accepted, rejected = rm.outcome(ctx, self.dir)
        self.assertEqual((accepted, sorted(rejected)), ([0], [1]))
        self.assertIn('Deferred', rejected[1]['reason'])

    def test_missing_or_stale_reviews_do_not_check_items(self):
        ctx = self.prepare()
        self.repair(ctx, 0, {ROOT + 'reference/a.md': '# A\n\nNew. See [B](b.md).\n'})
        value = s.read_json(self.dir / 'bundle-0.json')
        value['files'][ROOT + 'reference/a.md'] = '# A\n\nSwapped after review.\n'
        s.write_json(self.dir / 'bundle-0.json', value)
        accepted, rejected = rm.outcome(ctx, self.dir)
        self.assertEqual((accepted, sorted(rejected)), ([], [0, 1]))
        self.assertEqual(rejected[1]['failed'], ['reviewed'])

    def test_reader_rules_and_invalid_verdicts_reject(self):
        ctx = self.prepare()
        self.repair(ctx, 1, {ROOT + 'reference/c.md': '# C\n\nFixed in smg-project/smg#123.\n'})
        self.assertFalse(s.read_json(self.dir / 'review-1.json')['verdict']['reader_focused'])
        self.repair(ctx, 0, {})
        self.assertTrue(all(s.read_json(self.dir / 'review-0.json')['verdict'][k] for k in s.REVIEW_GATES))
        rm.import_for_review(ctx, self.dir, 0)
        with patch.dict(os.environ, {'REVIEW_JSON': '{"accurate": true}'}):
            rm.review_export(ctx, self.dir, 0)
        self.assertFalse(s.read_json(self.dir / 'review-0.json')['verdict']['accurate'])

    def test_a_newer_head_discards_the_round(self):
        ctx = self.prepare()
        self.repair(ctx, 0, {ROOT + 'reference/a.md': '# A\n\nNew. See [B](b.md).\n'})
        rm.stage(ctx, self.dir)
        self.pr['head']['sha'] = 'e' * 40
        with patch.dict(os.environ, {'BUILD_OK': 'true'}), self.assertRaisesRegex(ValueError, 'stale'):
            rm.finish(ctx, self.dir, True)

    def test_dry_run_writes_nothing(self):
        ctx = self.prepare()
        self.calls.clear()
        self.repair(ctx, 0, {ROOT + 'reference/a.md': '# A\n\nNew. See [B](b.md).\n'})
        rm.stage(ctx, self.dir)
        with patch.dict(os.environ, {'BUILD_OK': 'true'}):
            rm.finish(ctx, self.dir, False)
        self.assertEqual([c for c in self.calls if c[1] != 'GET'], [])
        self.assertEqual(s.read_json(self.dir / 'result.json')['accepted'], [0])


if __name__ == '__main__':
    unittest.main()
