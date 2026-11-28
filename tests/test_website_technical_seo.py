"""SEO01 deterministic technical SEO runner: functional, integration and protected negatives."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import aos_website_seo as seo

PAGE = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Training Equipment Review</title>'
        '<meta name="description" content="Submit a synthetic equipment image and notes for a structured review and approval.">'
        '<link rel="canonical" href="https://site.example/"></head><body><h1>Training Equipment Review</h1>'
        '<img src="/a.png" alt="a"></body></html>')
H = {'content-type': 'text/html; charset=utf-8'}


def snap():
    return {'schema': seo.INPUT_SCHEMA, 'scope': {'domain': 'site.example', 'revision': 'abc'},
            'routes': [{'url': 'https://site.example/',
                        'target': {'status': 200, 'headers': dict(H), 'html': PAGE},
                        'preview': {'status': 200, 'headers': {**H, 'x-robots-tag': 'noindex, nofollow'}, 'html': PAGE}}],
            'target': {'robots': 'User-agent: *\nAllow: /\nDisallow: /admin\nSitemap: https://site.example/sitemap.xml\n',
                       'sitemap': '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://site.example/</loc></url></urlset>'}}


def failed(s):
    r = seo.run_technical_seo(s)
    return r, {f['id'] for f in r['findings'] if f['status'] == 'fail'}


def test_clean_snapshot_passes_and_is_deterministic():
    r = seo.run_technical_seo(snap())
    assert r['verdict'] == 'pass' and r['summary']['fail'] == 0
    assert r == seo.run_technical_seo(copy.deepcopy(snap()))
    assert len(r['input_sha256']) == 64


def mutate(fn):
    s = snap(); fn(s); return s


@pytest.mark.parametrize('fn,expected', [
    (lambda s: s['routes'][0]['target'].update(status=404), 'http.status'),
    (lambda s: s['routes'][0]['target'].update(html=PAGE.replace('<title>Training Equipment Review</title>', '')), 'meta.title'),
    (lambda s: s['routes'][0]['target'].update(html=PAGE.replace('<h1>Training Equipment Review</h1>', '<h1>A</h1><h1>B</h1>')), 'meta.h1'),
    (lambda s: s['routes'][0]['target'].update(html=PAGE.replace('href="https://site.example/"', 'href="https://other.example/"')), 'canonical.domain'),
    (lambda s: s['routes'][0]['target'].update(html=PAGE.replace('href="https://site.example/"', 'href="https://site.example/x"')), 'canonical.self'),
    (lambda s: s['routes'][0]['target'].update(html=PAGE.replace('<title>', '<meta name="robots" content="noindex"><title>')), 'index.noindex'),
    (lambda s: s['routes'][0]['target']['headers'].update({'X-Robots-Tag': 'noindex'}), 'index.noindex'),
    (lambda s: s['routes'][0]['preview']['headers'].pop('x-robots-tag'), 'preview.noindex'),
    (lambda s: s['target'].update(robots='User-agent: *\nDisallow: /\n'), 'robots.allows_path'),
    (lambda s: s['target'].update(robots=''), 'robots.present'),
    (lambda s: s['target'].update(sitemap='<urlset>'), 'sitemap.valid'),
    (lambda s: s['target'].update(sitemap='<!DOCTYPE x [<!ENTITY a "b">]><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'), 'sitemap.valid'),
    (lambda s: s['target'].update(sitemap='<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://site.example/</loc></url><url><loc>https://site.example/admin/cases/1</loc></url></urlset>'), 'sitemap.protected'),
    (lambda s: s['target'].update(sitemap='<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://evil.example/</loc></url></urlset>'), 'sitemap.scope'),
    (lambda s: s['target'].update(sitemap='<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://site.example/other</loc></url></urlset>'), 'sitemap.covers_public'),
    (lambda s: s['routes'][0].update(redirects=[{'status': 301}]), 'redirect.none'),
    (lambda s: s['routes'][0]['target'].update(html=PAGE.replace('</body>', '<script type="application/ld+json">{bad</script></body>')), 'structured_data.valid'),
    (lambda s: s['routes'][0]['target'].update(rendered_html=PAGE.replace('Training Equipment Review</h1>', 'Changed</h1>')), 'render.parity'),
])
def test_defects_are_detected(fn, expected):
    r, fails = failed(mutate(fn))
    assert r['verdict'] == 'fail' and expected in fails


def test_valid_jsonld_passes():
    s = mutate(lambda s: s['routes'][0]['target'].update(html=PAGE.replace('</body>', '<script type="application/ld+json">{"@context":"https://schema.org","@type":"WebSite","name":"x"}</script></body>')))
    r = seo.run_technical_seo(s)
    assert r['verdict'] == 'pass'


@pytest.mark.parametrize('url', ['https://site.example/admin', 'https://site.example/admin/cases/42', 'https://site.example/cases/1',
                                 'https://site.example/%61dmin', 'https://site.example//admin', 'https://site.example/API/x'])
def test_protected_routes_are_refused_and_never_inspected(url):
    s = snap()
    s['routes'].append({'url': url, 'target': {'status': 200, 'headers': H, 'html': 'SECRET CUSTOMER RECORD <h1>x</h1>'}})
    r = seo.run_technical_seo(s)
    assert any(x['url'] == url for x in r['refused'])
    assert 'SECRET' not in json.dumps(r) and r['verdict'] == 'pass'
    assert all('admin' not in p.lower() and 'case' not in p.lower() for p in r['inspected_paths'])


def test_other_client_domain_is_refused():
    s = snap()
    s['routes'].append({'url': 'https://other-client.example/', 'target': {'status': 200, 'headers': H, 'html': PAGE}})
    r = seo.run_technical_seo(s)
    assert r['refused'] and r['refused'][0]['reason'].startswith('outside scoped domain')
    assert r['inspected_paths'] == ['/']


def test_only_protected_routes_fails_closed():
    s = snap(); s['routes'] = [{'url': 'https://site.example/admin', 'target': {'status': 200, 'headers': H, 'html': ''}}]
    r, fails = failed(s)
    assert r['verdict'] == 'fail' and 'routes.inspectable' in fails


@pytest.mark.parametrize('bad', [[], 'x', {'schema': 'wrong'}, {**snap(), 'routes': []}, {**snap(), 'scope': {'domain': 'localhost'}}])
def test_malformed_snapshot_rejected(bad):
    with pytest.raises(ValueError):
        seo.run_technical_seo(bad)


def test_comparator_unchanged_and_api_route(tmp_path):
    from tests.test_aos_website_seo import BASE
    assert seo.build_plan(BASE)['version'] == seo.VERSION
    pytest.importorskip('fastapi')
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dashboard' / 'backend'))
    import website_readiness
    app = FastAPI(); app.include_router(website_readiness.router(lambda: tmp_path, lambda: None))
    c = TestClient(app)
    ok = c.post('/api/website/preparations/technical-seo', json=snap())
    assert ok.status_code == 200 and ok.json()['verdict'] == 'pass'
    assert c.post('/api/website/preparations/technical-seo', json={'schema': 'x'}).status_code == 422


def test_cli(tmp_path, capsys):
    f = tmp_path / 'in.json'; f.write_text(json.dumps(snap()))
    sys.argv = ['x', str(f), '--technical']
    seo.main()
    assert json.loads(capsys.readouterr().out)['verdict'] == 'pass'


@pytest.mark.parametrize('url', ['https://site.example/a/../admin', 'https://site.example/./admin', 'https://site.example/%2e%2e/admin',
                                 'https://site.example/.%2e/admin', 'https://site.example/admin;x=1', 'https://site.example/a/..;/admin',
                                 'https://site.example/%2561dmin', 'https://site.example/x\\..\\admin'])
def test_protected_path_dot_segments_and_parameters_are_refused(url):
    assert seo.is_protected_path(url.split('site.example', 1)[1])
    s = snap()
    s['routes'].append({'url': url, 'target': {'status': 200, 'headers': H, 'html': 'SECRET CUSTOMER RECORD <h1>x</h1>'}})
    r = seo.run_technical_seo(s)
    assert r['inspected_paths'] == ['/'] and any(x['url'] == url for x in r['refused'])


@pytest.mark.parametrize('path', ['/', '/pricing', '/blog/administration-guide', '/a/../pricing', '/services/review-process', '/about;x=1'])
def test_public_paths_stay_inspectable(path):
    assert not seo.is_protected_path(path)
