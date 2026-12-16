"""Local synthetic ASGI load; no network or provider calls."""
import argparse
import gc
import asyncio
import json
import os
import statistics
import socket
import tempfile
import time
from datetime import datetime, timedelta, timezone

import httpx
import psutil
from rail_tracker.contracts import Journey
from types import SimpleNamespace
from rail_tracker.public_api import create_app
from rail_tracker.public_store import PublicStore


def make_app(count, directory):
    now = datetime.now(timezone.utc)
    journeys = []
    for i in range(count):
        stops = [dict(station_id=str(n), sequence=n, timezone='UTC', kind='stop', chainage_m=n*1000, arrival_utc=t, departure_utc=t) for n,t in enumerate((now-timedelta(hours=1), now+timedelta(hours=1)))]
        journeys.append(Journey(id=str(i), corridor_id='c', service_date=now.date(), origin_timezone='UTC', train_number=str(i), category='train', schedule_revision='1', geometry_id=f'g{i % 10}', geometry_version='v', stops=stops))
    store = PublicStore(os.path.join(directory, 'fixture.sqlite3'))
    store.publish(journeys, now)
    geometries = {f'g{i}': SimpleNamespace(id=f'g{i}', version='v', coordinates=[(37+i*2,55),(38+i*2,55)], length_m=1000, provenance='fixture', verified=True) for i in range(10)}
    class Catalog:
        def for_journey(self, journey): return geometries[journey.geometry_id]
    return create_app(store, Catalog(), corridors=[dict(id='c', name='fixture', station_ids=[], coverage_version='fixture')], corridor_zones={'c':'UTC'})


async def run(args):
    temporary = tempfile.TemporaryDirectory()
    app = make_app(args.journeys, temporary.name)
    upstream_attempts = 0
    original_connect = socket.socket.connect
    def deny_connect(sock, address):
        nonlocal upstream_attempts
        upstream_attempts += 1
        raise OSError('Network disabled for synthetic benchmark')
    socket.socket.connect = deny_connect
    latencies, request_latencies, first_request_latencies, sizes = [], [], [], []
    errors = 0
    request_errors = 0
    request_attempts = 0
    process = psutil.Process(os.getpid())
    peak_rss = process.memory_info().rss
    candidate_counts = []
    begin_cpu = process.cpu_times()
    start = time.monotonic()
    async def client():
        nonlocal errors, request_errors, request_attempts, peak_rss
        first = True
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://local') as http:
            while time.monotonic() - start < args.seconds:
                before = time.monotonic()
                try:
                    cursor = None
                    size = 0
                    while True:
                        params = dict(west=37, south=54, east=56 if args.overview else 38, north=56, limit=100)
                        if args.aggregate: params['aggregate'] = 'true'
                        if cursor: params['cursor'] = cursor
                        request_start = time.monotonic()
                        request_attempts += 1
                        response = await http.get('/api/v1/public/viewport', params=params)
                        elapsed = (time.monotonic() - request_start) * 1000
                        request_latencies.append(elapsed)
                        if first: first_request_latencies.append(elapsed)
                        first = False
                        size += len(response.content)
                        if response.status_code != 200:
                            errors += 1
                            request_errors += 1
                            break
                        cursor = response.json()['next_cursor']
                        if not cursor: break
                    sizes.append(size)
                    peak_rss = max(peak_rss, process.memory_info().rss)
                    if app.state.viewport_indexes:
                        candidate_counts.append(next(reversed(app.state.viewport_indexes.values())).last_candidate_count)
                except Exception:
                    errors += 1
                    request_errors += 1
                latencies.append((time.monotonic()-before)*1000)
                await asyncio.sleep(args.pause)
    async def sample():
        nonlocal peak_rss
        while time.monotonic() - start < args.seconds:
            peak_rss = max(peak_rss, process.memory_info().rss)
            await asyncio.sleep(.1)
    try:
        await asyncio.gather(sample(), *(client() for _ in range(args.clients)))
        cpu = process.cpu_times()
    finally:
        socket.socket.connect = original_connect
        gc.collect()
        temporary.cleanup()
    print(json.dumps(dict(seconds=time.monotonic()-start, clients=args.clients, requests=len(latencies), traversal_errors=errors, request_errors=request_errors, request_error_percent=100 * request_errors / max(1, request_attempts), first_request_p95_ms=sorted(first_request_latencies)[int((len(first_request_latencies)-1)*.95)] if first_request_latencies else None, traversal_p95_ms=sorted(latencies)[int((len(latencies)-1)*.95)], request_p95_ms=sorted(request_latencies)[int((len(request_latencies)-1)*.95)], http_requests=request_attempts, mean_bytes=statistics.mean(sizes) if sizes else None, cpu_seconds=(cpu.user-begin_cpu.user)+(cpu.system-begin_cpu.system), peak_rss_bytes=peak_rss, candidates_max=max(candidate_counts, default=0), upstream_attempts=upstream_attempts, journeys=args.journeys)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=900)
    parser.add_argument('--clients', type=int, default=100)
    parser.add_argument('--journeys', type=int, default=1000)
    parser.add_argument('--overview', action='store_true')
    parser.add_argument('--aggregate', action='store_true')
    parser.add_argument('--pause', type=float, default=1)
    asyncio.run(run(parser.parse_args()))
