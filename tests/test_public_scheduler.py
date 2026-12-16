from datetime import datetime, timedelta, timezone

from rail_tracker.public_config import load_corridors
from rail_tracker.public_scheduler import due_dates, groups_for_date, job_matches_date, run_once
from rail_tracker.public_store import PublicStore


def test_rolling_jobs_follow_local_date_and_preload():
    job = {'source': 'yandex', 'date_mode': 'rolling'}
    corridor = {'timezone': 'UTC', 'preload_hour': 18, 'jobs': [job]}
    before = datetime(2026, 12, 31, 17, tzinfo=timezone.utc)
    assert [str(d) for d in due_dates(corridor, before, set())] == ['2026-12-31']
    after = before + timedelta(hours=1)
    days = due_dates(corridor, after, set())
    assert [str(d) for d in days] == ['2026-12-31', '2027-01-01']
    assert all(job_matches_date(job, day) for day in days)
    assert [str(d) for d in due_dates(corridor, after + timedelta(hours=7), {'2027-01-01'})] == []


def test_fixed_job_never_enriches_completed_other_date(tmp_path, monkeypatch):
    import sqlite3
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    corridor = dict(load_corridors()[0], timezone='UTC', preload_hour=23, thread_limit=0)
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda *args, **kwargs: 'revision')
    state, store = tmp_path / 'state', PublicStore(tmp_path / 'public')
    run_once(state, None, store, [corridor], lambda _: None, now=now)
    previous = (now - timedelta(days=1)).date().isoformat()
    with sqlite3.connect(state) as db:
        db.execute('INSERT INTO slices VALUES (?, ?, ?, 1)', (corridor['id'], previous, now.isoformat()))
    corridor.update(thread_limit=1, jobs=[dict(id='fixed', source='yandex', dates=[previous], discovery_nodes=['x'], budget=1)])
    assert run_once(state, None, store, [corridor], lambda _: None, now=now) == []


def test_dates_and_groups():
    corridor = load_corridors()[0]
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    dates = due_dates(corridor, now, set())
    assert [d.isoformat() for d in dates] == ['2026-12-31', '2027-01-01']
    groups = groups_for_date(corridor, dates[0])
    assert len(groups) == 78
    assert {g['date'] for g in groups} == {'2026-12-30', '2026-12-31', '2027-01-01'}


def test_today_for_all_before_preload_and_restart(tmp_path, monkeypatch):
    base = load_corridors()[0]
    corridors = [base, dict(base, id='second')]
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    seen = []
    def fake(client, store, groups, **kw):
        seen.append((kw['corridor_id'], store.scope[1]))
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', fake)
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    run_once(state, None, store, corridors, lambda c: None, now=now)
    assert seen[:4] == [('moscow-klin', '2026-12-31'), ('second', '2026-12-31'), ('moscow-klin', '2027-01-01'), ('second', '2027-01-01')]
    assert len(seen) == 8
    assert run_once(state, None, store, corridors, lambda c: None, now=now + timedelta(minutes=4)) == []
    assert len(run_once(state, None, store, corridors, lambda c: None, now=now + timedelta(minutes=5))) == 4


def test_scoped_snapshots_do_not_erase_each_other(tmp_path):
    store = PublicStore(tmp_path / 'public.sqlite')
    now = datetime.now(timezone.utc)
    a = store.scoped('a', '2026-12-01')
    b = store.scoped('b', '2026-12-01')
    a.publish([], now)
    b.publish([], now + timedelta(seconds=1))
    assert a.read() is not None and b.read() is not None
    assert store.read()['coverage'] == 'partial'


def test_checkpoint_survives_interrupted_run(tmp_path, monkeypatch):
    import sqlite3
    corridor = load_corridors()[0]
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    calls = []
    def interrupted(client, store, groups, **kw):
        calls.append((store.scope[1], kw['station_only']))
        if len(calls) == 2:
            raise KeyboardInterrupt()
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', interrupted)
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    import pytest
    with pytest.raises(KeyboardInterrupt):
        run_once(state, None, store, [corridor], lambda c: None, now=now)
    with sqlite3.connect(state) as db:
        assert db.execute('SELECT day, succeeded FROM slices').fetchall() == [('2026-12-31', 1)]
    calls.clear()
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda client, store, groups, **kw: calls.append((store.scope[1], kw['station_only'])) or 'revision')
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    assert calls[0] == ('2027-01-01', True)
    assert ('2026-12-31', True) not in calls


def test_removed_corridor_progress_is_pruned(tmp_path, monkeypatch):
    import sqlite3
    corridor = load_corridors()[0]
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda *a, **kw: 'revision')
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    run_once(state, None, store, [], lambda c: None, now=now)
    with sqlite3.connect(state) as db:
        assert db.execute('SELECT count(*) FROM slices').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM slice_progress').fetchone()[0] == 0


def test_pending_thread_retry_does_not_block_next_station_refresh(tmp_path, monkeypatch):
    corridor = load_corridors()[0]
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    calls = []
    def fake(client, store, groups, **kw):
        calls.append(kw['station_only'])
        if not kw['station_only']:
            kw['diagnostics'].update(pending_threads=1, stop_reason='quota')
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', fake)
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    calls.clear()
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(hours=24))
    assert calls and calls[0] is True


def test_zero_thread_limit_never_enriches(tmp_path, monkeypatch):
    corridor = dict(load_corridors()[0], thread_limit=0)
    calls = []
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda *a, **kw: calls.append(kw['station_only']) or 'revision')
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=5))
    assert calls == [True, True]


def test_failed_station_does_not_starve_other_corridor_threads(tmp_path, monkeypatch):
    base = load_corridors()[0]
    corridors = [base, dict(base, id='other')]
    calls = []
    def fake(client, store, groups, **kw):
        calls.append((kw['corridor_id'], kw['station_only']))
        if kw['corridor_id'] == 'other' and kw['station_only']:
            raise ValueError('invalid')
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', fake)
    store = PublicStore(tmp_path / 'public.sqlite')
    run_once(tmp_path / 'state', None, store, corridors, lambda c: None, now=datetime(2026, 12, 31, 10, tzinfo=timezone.utc))
    assert ('moscow-klin', False) in calls
    assert max(i for i, c in enumerate(calls) if c[1]) < min(i for i, c in enumerate(calls) if not c[1])


def test_legacy_failed_slice_respects_backoff(tmp_path, monkeypatch):
    import sqlite3
    corridor = load_corridors()[0]
    now = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    state = tmp_path / 'state'
    with sqlite3.connect(state) as db:
        db.execute('CREATE TABLE slices (corridor TEXT NOT NULL, day TEXT NOT NULL, attempted TEXT NOT NULL, succeeded INTEGER NOT NULL, PRIMARY KEY(corridor, day))')
        db.execute('INSERT INTO slices VALUES (?, ?, ?, 0)', (corridor['id'], now.date().isoformat(), now.isoformat()))
    calls = []
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda client, store, groups, **kw: calls.append((store.scope[1], kw['station_only'])) or 'revision')
    store = PublicStore(tmp_path / 'public.sqlite')
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=5))
    assert (now.date().isoformat(), True) not in calls


def test_force_today_and_expired_receipt(tmp_path, monkeypatch):
    corridor = dict(load_corridors()[0], thread_limit=0)
    now = datetime(2026, 12, 31, 1, tzinfo=timezone.utc)
    calls = []
    def fake(client, scoped, groups, **kw):
        calls.append(scoped.scope[1])
        scoped.publish([], now - timedelta(hours=23))
        return 'revision'
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', fake)
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    calls.clear()
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=5), refresh_now=True)
    assert calls == ['2026-12-31']
    calls.clear()
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=10))
    assert calls == []
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(hours=1, minutes=1))
    assert calls == ['2026-12-31']


def test_startup_clears_quota_but_preserves_provider_wait(tmp_path, monkeypatch):
    import sqlite3
    corridor = dict(load_corridors()[0], thread_limit=0)
    now = datetime(2026, 12, 31, 1, tzinfo=timezone.utc)
    calls = []
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda client, scoped, groups, **kw: calls.append(scoped.scope[1]) or 'revision')
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    with sqlite3.connect(state) as db:
        db.execute('DELETE FROM slices')
        db.execute('UPDATE slice_progress SET stage=?, reason=?, next_attempt=?', ('stations', 'quota', (now + timedelta(hours=5)).isoformat()))
    calls.clear()
    run_once(state, None, store, [corridor], lambda c: None, now=now, clear_quota_wait=True)
    assert calls == ['2026-12-31']
    with sqlite3.connect(state) as db:
        db.execute('DELETE FROM slices')
        db.execute('UPDATE slice_progress SET stage=?, reason=?, next_attempt=?', ('stations', 'rate_limited', (now + timedelta(hours=5)).isoformat()))
    calls.clear()
    run_once(state, None, store, [corridor], lambda c: None, now=now, clear_quota_wait=True, refresh_now=True)
    assert calls == []


def test_rate_limit_deadline_recomputed_after_policy_change(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    corridor = dict(load_corridors()[0], thread_limit=0)
    now = datetime(2026, 12, 31, 1, tzinfo=timezone.utc)
    calls = []
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda client, scoped, groups, **kw: calls.append(scoped.scope[1]) or 'revision')
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    deadline = now + timedelta(minutes=10)
    with sqlite3.connect(state) as db:
        db.execute('DELETE FROM slices')
        db.execute('UPDATE slice_progress SET stage=?, reason=?, next_attempt=?', ('stations', 'rate_limited', (now + timedelta(hours=24)).isoformat()))
    client = SimpleNamespace(ledger=SimpleNamespace(snapshot=lambda: {'next_available_at': deadline.isoformat()}))
    calls.clear()
    run_once(state, client, store, [corridor], lambda c: None, now=now, clear_quota_wait=True)
    assert calls == []
    with sqlite3.connect(state) as db:
        assert db.execute('SELECT next_attempt FROM slice_progress').fetchone()[0] == deadline.isoformat()
    run_once(state, client, store, [corridor], lambda c: None, now=deadline)
    assert calls == ['2026-12-31']


def test_network_retry_is_five_minutes_other_errors_unchanged(tmp_path, monkeypatch):
    from rail_tracker.schedule_probe import ProbeError
    now = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    corridor = dict(load_corridors()[0], thread_limit=0, preload_hour=23)
    for name, error, expected in [('network', ProbeError('source request failed; manual review required'), 300), ('auth', ProbeError('source refused request; manual review required', status_code=403), 3600), ('invalid', ProbeError('invalid data'), 3600)]:
        case = tmp_path / name
        case.mkdir()
        calls = []
        def fail(*args, **kwargs):
            calls.append(1)
            raise error
        monkeypatch.setattr('rail_tracker.public_scheduler.collect', fail)
        store = PublicStore(case / 'public.sqlite')
        result = run_once(case / 'state', None, store, [corridor], lambda c: None, now=now)
        assert (datetime.fromisoformat(result[0]['next_attempt']) - now).total_seconds() == expected
        run_once(case / 'state', None, store, [corridor], lambda c: None, now=now + timedelta(seconds=expected - 1))
        assert len(calls) == 1
        run_once(case / 'state', None, store, [corridor], lambda c: None, now=now + timedelta(seconds=expected))
        assert len(calls) == 2

def test_old_complete_state_is_revisited_and_then_waits(tmp_path, monkeypatch):
    import sqlite3
    corridor = dict(load_corridors()[0], preload_hour=23)
    now = datetime(2026, 12, 31, 2, tzinfo=timezone.utc)
    calls = []
    monkeypatch.setattr('rail_tracker.public_scheduler.collect', lambda *a, **kw: calls.append(kw['station_only']) or 'revision')
    store = PublicStore(tmp_path / 'public.sqlite')
    state = tmp_path / 'state.sqlite'
    run_once(state, None, store, [corridor], lambda c: None, now=now)
    with sqlite3.connect(state) as db:
        db.execute("UPDATE slice_progress SET stage='complete', next_attempt=NULL")
    calls.clear()
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=1))
    assert calls == [False]
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=2))
    assert calls == [False]
    run_once(state, None, store, [corridor], lambda c: None, now=now + timedelta(minutes=6))
    assert calls == [False, False]
