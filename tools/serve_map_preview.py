"""Read-only localhost server for the map preview; no repository-wide file access."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
import mimetypes

ROOT = Path(__file__).resolve().parents[1]
MOUNTS = {'preview': ROOT / 'preview', 'geometry': ROOT / 'geometry',
          'styles': ROOT / 'styles', 'vendor': ROOT / 'vendor'}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        parts = path.split('/')
        if len(parts) < 3 or parts[1] not in MOUNTS or any(p in ('.', '..') or '\\' in p for p in parts):
            self.send_error(404)
            return
        base = MOUNTS[parts[1]].resolve()
        target = base.joinpath(*parts[2:]).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            self.send_error(404)
            return
        content = target.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(target.name)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(len(content)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(content)

if __name__ == '__main__':
    # Directory indexes are intentionally disabled; use the explicit file URL.
    print('Open http://127.0.0.1:8765/preview/map/index.html', flush=True)
    ThreadingHTTPServer(('127.0.0.1', 8765), Handler).serve_forever()
