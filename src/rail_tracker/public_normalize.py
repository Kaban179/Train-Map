"""Normalize dated Yandex thread responses without assigning rail geometry."""
import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from rail_tracker.contracts import Journey


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class NormalizedThread:
    journey: Journey
    uid_alias: str
    cancelled: bool


def normalize_thread(data: dict, *, service_date: date, origin_timezone: str,
                     corridor_id: str, cancelled: bool = False) -> NormalizedThread:
    """Use a dated thread, never an undated recurring schedule.

    Callers must detect duplicate identities within a batch and resolve ambiguity;
    matching a new UID across snapshots is a candidate, not proof of identity.
    """
    if not isinstance(data, dict) or type(cancelled) is not bool or not isinstance(service_date, date) or isinstance(service_date, datetime):
        raise ValueError('invalid dated thread')
    zone = ZoneInfo(origin_timezone)
    number, category, uid = data.get('number'), data.get('transport_type'), data.get('uid')
    if any(not isinstance(x, str) or not x.strip() for x in (number, category, uid, corridor_id)):
        raise ValueError('missing thread identity')
    start_date = data.get('start_date')
    if start_date != service_date.isoformat():
        raise ValueError('thread is not explicitly dated to service date')
    rows = data.get('stops')
    if not isinstance(rows, list) or len(rows) < 2:
        raise ValueError('thread needs at least two stops')

    def timestamp(value, stop_zone):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError('invalid stop time')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=stop_zone)
        return parsed.astimezone(timezone.utc)

    stops = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get('station'), dict):
            raise ValueError('invalid stop')
        code = row['station'].get('code')
        if not isinstance(code, str) or not code:
            raise ValueError('missing station code')
        stop_timezone = row.get('timezone') or row['station'].get('timezone') or origin_timezone
        if not isinstance(stop_timezone, str):
            raise ValueError('invalid stop timezone')
        stop_zone = ZoneInfo(stop_timezone)
        arrival, departure = timestamp(row.get('arrival'), stop_zone), timestamp(row.get('departure'), stop_zone)
        if arrival is None and departure is None:
            raise ValueError('stop has no dated time')
        stops.append({'station_id': code, 'sequence': i, 'timezone': stop_timezone,
                      'kind': 'stop', 'chainage_m': None, 'arrival_utc': arrival,
                      'departure_utc': departure})
    pattern = [s['station_id'] for s in stops]
    identity = _hash([corridor_id, service_date.isoformat(), origin_timezone, number, category, pattern])
    times = [[s['arrival_utc'].isoformat() if s['arrival_utc'] else None,
              s['departure_utc'].isoformat() if s['departure_utc'] else None] for s in stops]
    revision = _hash([times, cancelled])
    journey = Journey.model_validate({'id': identity, 'corridor_id': corridor_id,
        'service_date': service_date, 'origin_timezone': origin_timezone,
        'train_number': number, 'category': category, 'schedule_revision': revision,
        'geometry_id': None, 'geometry_version': None, 'stops': stops})
    return NormalizedThread(journey=journey, uid_alias=uid, cancelled=cancelled)
