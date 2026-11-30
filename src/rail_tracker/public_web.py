"""Serve only the built UI and explicitly public map resources."""
import json
import os
import re
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / 'frontend' / 'dist'
PUBLIC_FILES = {
    '/styles/bright.json': ROOT / 'styles' / 'bright.json',
    '/styles/dark.json': ROOT / 'styles' / 'dark.json',
    '/geometry/stations.geojson': ROOT / 'geometry' / 'stations.geojson',
    '/geometry/corridor.geojson': ROOT / 'geometry' / 'corridor.geojson',
    '/geometry/moscow_kryukovo.geojson': ROOT / 'geometry' / 'moscow_kryukovo.geojson',
}


def trusted_file(path):
    """Reject links and junctions anywhere below the trusted project root."""
    try:
        relative = path.relative_to(ROOT)
        current = ROOT
        for part in relative.parts:
            current = current / part
            if current.is_symlink() or getattr(current, 'is_junction', lambda: False)():
                return False
        return path.is_file() and path.resolve() == path.absolute()
    except (OSError, ValueError):
        return False


def manifest_assets():
    manifest = DIST / '.vite' / 'manifest.json'
    if not trusted_file(manifest):
        return set()
    try:
        entries = json.loads(manifest.read_text(encoding='utf-8'))
        result = set()
        for entry in entries.values():
            if not isinstance(entry, dict):
                return set()
            for value in [entry.get('file'), *entry.get('css', []), *entry.get('assets', [])]:
                if isinstance(value, str) and re.fullmatch(r'assets/[A-Za-z0-9_-]+\.[A-Za-z0-9]+', value):
                    result.add(value)
        return result
    except (OSError, ValueError, TypeError, AttributeError):
        return set()


def install_web(app):
    @app.get('/')
    def index():
        index_file = DIST / 'index.html'
        if not trusted_file(index_file):
            return HTMLResponse('Frontend build unavailable. Build frontend to use the local interface.', status_code=503)
        return FileResponse(index_file)

    @app.get('/assets/{name}')
    def asset(name: str):
        if (not re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9]+', name)
                or Path(name).suffix.lower() not in {'.js', '.css', '.svg', '.png', '.woff', '.woff2', '.jpg', '.webp'}
                or f'assets/{name}' not in manifest_assets()):
            raise HTTPException(404)
        path = DIST / 'assets' / name
        if not trusted_file(path):
            raise HTTPException(404)
        return FileResponse(path)

    @app.get('/{folder}/{name}')
    def public_file(folder: str, name: str):
        if folder == 'geometry' and name == 'stations.geojson':
            from .public_config import load_corridors, DEFAULT_CONFIG
            paths = [PUBLIC_FILES['/geometry/stations.geojson']]
            paths.extend(ROOT / c['station_geojson'] for c in load_corridors(os.environ.get('RAIL_PUBLIC_CONFIG', str(DEFAULT_CONFIG))) if c.get('station_geojson'))
            features = []
            for station_path in dict.fromkeys(paths):
                if not trusted_file(station_path):
                    raise HTTPException(404)
                data = json.loads(station_path.read_text(encoding='utf-8'))
                if data.get('type') != 'FeatureCollection' or not isinstance(data.get('features'), list):
                    raise HTTPException(500)
                features.extend(data['features'])
            return {'type': 'FeatureCollection', 'features': features}
        path = PUBLIC_FILES.get(f'/{folder}/{name}')
        if path is None or not trusted_file(path):
            raise HTTPException(404)
        return FileResponse(path)
