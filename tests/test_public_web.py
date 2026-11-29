import json
import os

import pytest
from fastapi.testclient import TestClient
from rail_tracker.public_api import create_app
from rail_tracker import public_web


@pytest.fixture
def site(tmp_path, monkeypatch):
    dist = tmp_path / 'frontend' / 'dist'
    (dist / 'assets').mkdir(parents=True)
    (dist / '.vite').mkdir()
    styles = tmp_path / 'styles'
    styles.mkdir()
    (styles / 'bright.json').write_text('{}')
    monkeypatch.setattr(public_web, 'ROOT', tmp_path)
    monkeypatch.setattr(public_web, 'DIST', dist)
    monkeypatch.setattr(public_web, 'PUBLIC_FILES', {'/styles/bright.json': styles / 'bright.json'})
    return dist


def test_missing_build_and_allowlist(site):
    with TestClient(create_app()) as client:
        assert client.get('/').status_code == 503
        assert client.get('/styles/bright.json').status_code == 200
        for path in ['/geometry/station_bindings.json', '/.env', '/raw/data.json', '/assets/secret.db', '/assets/../.env']:
            assert client.get(path).status_code == 404
        assert client.post('/styles/bright.json').status_code == 405


def test_only_manifest_assets(site):
    (site / 'index.html').write_text('ready')
    (site / '.vite' / 'manifest.json').write_text(json.dumps({'src/main.ts': {'file': 'assets/index-123.js', 'assets': ['assets/backup.db', 'assets/debug.map']}}))
    (site / 'assets' / 'index-123.js').write_text('ready')
    (site / 'assets' / 'unused.js').write_text('secret')
    (site / 'assets' / 'backup.db').write_text('secret')
    (site / 'assets' / 'debug.map').write_text('secret')
    with TestClient(create_app()) as client:
        assert client.get('/').text == 'ready'
        assert client.get('/assets/index-123.js').text == 'ready'
        for path in ['/assets/unused.js', '/assets/backup.db', '/assets/debug.map', '/assets/index-123.js:secret', '/assets/index-123.js.map', '/assets/missing.js']:
            assert client.get(path).status_code == 404
        assert client.post('/assets/index-123.js').status_code == 405


def link_or_skip(source, target, directory=False):
    try:
        os.symlink(source, target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f'symlink unavailable: {exc}')


def test_linked_index_and_public_file(site, tmp_path):
    outside = tmp_path.parent / (tmp_path.name + '-outside')
    outside.write_text('secret')
    try:
        link_or_skip(outside, site / 'index.html')
        public = tmp_path / 'styles' / 'bright.json'
        public.unlink()
        link_or_skip(outside, public)
        with TestClient(create_app()) as client:
            assert client.get('/').status_code == 503
            assert client.get('/styles/bright.json').status_code == 404
    finally:
        outside.unlink(missing_ok=True)


def test_linked_assets_directory(site, tmp_path):
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'index.js').write_text('secret')
    (site / 'assets').rmdir()
    link_or_skip(other, site / 'assets', directory=True)
    (site / '.vite' / 'manifest.json').write_text(json.dumps({'main': {'file': 'assets/index.js'}}))
    with TestClient(create_app()) as client:
        assert client.get('/assets/index.js').status_code == 404
