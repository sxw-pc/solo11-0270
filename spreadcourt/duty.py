"""Drill response teams and the replica holds that authorize their work."""

import json

from .signals import ready_roster
from .store import one, rows

SCHEMA = '''
CREATE TABLE IF NOT EXISTS duty_teams(
    service TEXT, team TEXT, seats INTEGER, sponsors TEXT, revision INTEGER,
    PRIMARY KEY(service, team)
);
'''


def eligible_sources(db, service, sponsors):
    roster = ready_roster(db, service)
    allowed = []
    for hold_id, identity in sponsors.items():
        hold = one(db, 'SELECT * FROM disruption_holds WHERE id=?', (hold_id,))
        if hold and hold['service'] == service and hold['status'] == 'active':
            replica = hold['source_replica']
            if roster.get(replica) == identity:
                allowed.append(replica)
    return sorted(set(allowed))


def available(db, service):
    teams = rows(db, 'SELECT * FROM duty_teams WHERE service=? ORDER BY team', (service,))
    result = []
    for team in teams:
        members = eligible_sources(db, service, json.loads(team['sponsors']))
        if team['seats'] > 0 and members:
            result.append({'team': team['team'], 'seats': team['seats'], 'members': members,
                           'revision': team['revision']})
    return result


def handle(db, request):
    service = request['service']
    if request['op'] == 'team-roster':
        return {'decision': 'duty_roster', 'teams': available(db, service)}
    if request['op'] != 'team-enroll':
        return {'decision': 'unknown_operation'}
    previous = one(db, 'SELECT revision FROM duty_teams WHERE service=? AND team=?',
                   (service, request['team']))
    seats, revision, hold_ids = request['seats'], request['revision'], request['holds']
    if (type(seats) is not int or seats < 0 or type(revision) is not int or revision < 1
            or previous and previous['revision'] >= revision
            or len(set(hold_ids)) != len(hold_ids) or bool(seats) != bool(hold_ids)):
        return {'decision': 'enrollment_denied'}
    roster = ready_roster(db, service)
    sponsors = {}
    for hold_id in hold_ids:
        hold = one(db, 'SELECT * FROM disruption_holds WHERE id=?', (hold_id,))
        if (not hold or hold['status'] != 'active' or hold['service'] != service
                or hold['source_replica'] not in roster):
            return {'decision': 'enrollment_denied'}
        sponsors[hold_id] = roster[hold['source_replica']]
    db.execute('''INSERT INTO duty_teams VALUES (?,?,?,?,?)
        ON CONFLICT(service, team) DO UPDATE SET seats=excluded.seats, sponsors=excluded.sponsors,
        revision=excluded.revision''', (service, request['team'], seats, json.dumps(sponsors), revision))
    return {'decision': 'team_enrolled' if seats else 'team_closed'}
