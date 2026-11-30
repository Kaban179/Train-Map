from datetime import datetime, timedelta, timezone

from rail_tracker.public_config import load_corridors
from rail_tracker.public_scheduler import due_dates, groups_for_date, run_once
from rail_tracker.public_store import PublicStore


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
    assert seen == [('moscow-klin', '2026-12-31'), ('second', '2026-12-31'), ('moscow-klin', '2027-01-01'), ('second', '2027-01-01')]
    assert run_once(state, None, store, corridors, lambda c: None, now=now + timedelta(minutes=5)) == []


def test_scoped_snapshots_do_not_erase_each_other(tmp_path):
    store = PublicStore(tmp_path / 'public.sqlite')
    now = datetime.now(timezone.utc)
    a = store.scoped('a', '2026-12-01')
    b = store.scoped('b', '2026-12-01')
    a.publish([], now)
    b.publish([], now + timedelta(seconds=1))
    assert a.read() is not None and b.read() is not None
    assert store.read()['coverage'] == 'partial'
