"""SEO01 Jobs adapter: website_audit/technical_seo, isolated, deterministic, zero model calls."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import aos_jobs
from tests.test_website_technical_seo import snap


@pytest.fixture
def root():
    with aos_jobs.isolated_root() as r:
        yield r


def run(root, snapshot=None, rel='snap/seo.json', key='seo-1', raw=None):
    if snapshot is not None or raw is not None:
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(raw if raw is not None else json.dumps(snapshot))
    job, created = aos_jobs.create(root, conversation_id='test', topic='t', request='technical seo',
                                   executor={'kind': 'website_audit', 'action': 'technical_seo',
                                             'input': {'snapshot_path': rel}}, dedupe_key=key)
    return (aos_jobs.execute(root, job['id']) if created else job), created


def rcpt(root, job):
    return json.loads((root / job['artifacts'][0]['path']).read_text())


def test_job_receipt_matches_cli_runner_and_is_replayable(root):
    import aos_website_seo as seo
    job, created = run(root, snap())
    assert created and job['status'] == 'done', job.get('detail')
    assert job['usage']['model_calls'] == 0 and job['id'].startswith('AOSTEST-')
    receipt = json.loads((root / job['artifacts'][0]['path']).read_text())
    assert receipt == json.loads(json.dumps(seo.run_technical_seo(snap())))
    assert 'pass' in job['result']['summary'] and rcpt(root, job)['verdict'] == 'pass'
    again, created = run(root, key='seo-1')
    assert not created and again['id'] == job['id']


def test_failing_snapshot_is_reported_not_hidden(root):
    s = snap(); s['routes'][0]['target']['status'] = 404
    job, _ = run(root, s)
    assert job['status'] == 'done' and 'fail' in job['result']['summary'] and {f['id'] for f in rcpt(root, job)['findings'] if f['status'] == 'fail'} >= {'http.status'}


def test_protected_route_refused_never_inspected(root):
    s = snap()
    s['routes'].append({'url': 'https://site.example/admin/cases/9', 'target': {'status': 200, 'headers': {}, 'html': 'CUSTOMER SECRET'}})
    job, _ = run(root, s)
    assert rcpt(root, job)['refused'][0]['reason'].startswith('protected')
    assert 'CUSTOMER SECRET' not in (root / job['artifacts'][0]['path']).read_text()


def test_cross_domain_route_canonical_and_sitemap(root):
    s = snap()
    s['routes'].append({'url': 'https://other.example/', 'target': {'status': 200, 'headers': {}, 'html': 'x'}})
    s['routes'][0]['target']['html'] = s['routes'][0]['target']['html'].replace('https://site.example/', 'https://other.example/')
    s['target']['sitemap'] = s['target']['sitemap'].replace('site.example', 'other.example')
    job, _ = run(root, s)
    r = rcpt(root, job)
    assert r['verdict'] == 'fail'
    assert {'canonical.domain', 'sitemap.scope'} <= {f['id'] for f in r['findings'] if f['status'] == 'fail'}
    assert any(x['url'] == 'https://other.example/' for x in r['refused'])


@pytest.mark.parametrize('rel', ['../escape.json', '/etc/passwd', 'snap/../../x.json', 'missing.json'])
def test_path_outside_root_or_missing_is_refused(root, rel):
    (root.parent / 'escape.json').write_text(json.dumps(snap()))
    job, _ = run(root, rel=rel, key='p-' + str(abs(hash(rel))))
    assert job['status'] == 'refused' and job['failure_class'] == 'input_path' and job['artifacts'] == []


def test_symlink_escape_is_refused(root, tmp_path):
    outside = tmp_path / 'o.json'; outside.write_text(json.dumps(snap()))
    (root / 'snap').mkdir(); (root / 'snap/link.json').symlink_to(outside)
    job, _ = run(root, rel='snap/link.json')
    assert job['status'] == 'refused' and job['failure_class'] == 'input_path'


def test_invalid_snapshot_refused(root):
    job, _ = run(root, raw='{bad', rel='snap/bad.json', key='bad')
    assert job['status'] == 'refused' and job['failure_class'] == 'input_invalid'


def test_scheduled_automation_and_chat_origin_refused_everywhere(root, tmp_path):
    ex = {'kind': 'website_audit', 'action': 'technical_seo', 'input': {'snapshot_path': 'x'}}
    with pytest.raises(aos_jobs.JobError):
        aos_jobs.create(root, conversation_id='t', topic='t', request='r', executor=ex, dedupe_key='s1', run_at='2099-01-01T00:00:00+00:00')
    with pytest.raises(aos_jobs.JobError):
        aos_jobs.create(root, conversation_id='t', topic='t', request='r', executor=ex, dedupe_key='s2', chat_id='123')
    with pytest.raises(aos_jobs.JobError):  # non-isolated root: same refusal, before any sequence allocation
        aos_jobs.create(tmp_path, conversation_id='t', topic='t', request='r', executor=ex, dedupe_key='s3', run_at='2099-01-01T00:00:00+00:00')
    assert not (tmp_path / 'queue').exists()
