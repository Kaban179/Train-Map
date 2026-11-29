"""Reproducible station scope from the accepted stage-two coverage inventory."""
from datetime import date, timedelta

STATIONS = tuple('s2006004 s9603505 s9603458 s9603256 s9603478 s9603877 s9878110 s9603663 s9603401 s9603638 s9603404 s9603406 s9603486 s9603604 s9600212 s9603668 s9603761 s9603411 s9602925 s9603765 s9603468 s9603714 s9603732 s9603708 s9603744 s9603436 s9602944'.split())
TERMINALS = tuple('s2006004 s9600212 s9602925 s9602944 s9603468 s9603486'.split())
ANCHORS = tuple('s2006004 s9600212 s9602944'.split())


def plan_groups(active_day: date):
    """One active date and adjacent anchors; page and thread costs are unknown."""
    if type(active_day) is not date:
        raise ValueError('active_day must be a date')
    result = []
    for delta in (-1, 0, 1):
        day = (active_day + timedelta(days=delta)).isoformat()
        scopes = (('departure', STATIONS), ('arrival', TERMINALS)) if delta == 0 else (('departure', ANCHORS),)
        for category in ('train', 'suburban'):
            for event, stations in scopes:
                for station in stations:
                    result.append(dict(station=station, date=day, category=category, event=event))
    return result
