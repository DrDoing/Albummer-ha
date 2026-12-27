"""Persist review decisions independently of the immutable inventory."""
from datetime import date, datetime
from contextlib import closing
import hashlib
import json
import math
import sqlite3
from pathlib import Path


def proposal_key(proposal):
    payload = [proposal.get(key) for key in ('field', 'value', 'method', 'confidence', 'evidence')]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def validate_value(field, raw):
    if field == 'gps':
        values = [float(part.strip()) for part in raw.split(',')]
        if len(values) != 2 or not all(math.isfinite(v) for v in values):
            raise ValueError('GPS als Breitengrad, Längengrad eingeben.')
        if abs(values[0]) > 90 or abs(values[1]) > 180:
            raise ValueError('GPS liegt außerhalb des gültigen Bereichs.')
        return values
    if field == 'offset_seconds':
        raw = raw.removeprefix('UTC')
        sign = -1 if raw.startswith('-') else 1
        parts = raw.lstrip('+-').split(':')
        if len(parts) != 2:
            raise ValueError('Zeitzonenversatz als +02:00 eingeben.')
        hours, minutes = map(int, parts)
        if not (0 <= hours <= 14 and 0 <= minutes < 60 and hours*60+minutes <= 840):
            raise ValueError('Ungültiger Zeitzonenversatz.')
        return sign*(hours*3600+minutes*60)
    if field == 'day':
        return date.fromisoformat(raw).isoformat()
    if field == 'time':
        if 'T' not in raw and ' ' not in raw:
            raise ValueError('Datum und Uhrzeit eingeben.')
        return datetime.fromisoformat(raw).isoformat()
    if field == 'interval':
        values = [datetime.fromisoformat(v.strip()) for v in raw.split(' bis ')]
        if len(values) != 2 or values[0] > values[1]:
            raise ValueError('Zeitintervall als Start bis Ende eingeben.')
        return [v.isoformat() for v in values]
    raise ValueError('Unbekanntes Feld.')


class DecisionStore:
    def __init__(self, path):
        self.path = Path(path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS decisions(
              id INTEGER PRIMARY KEY, path TEXT NOT NULL, content_key TEXT NOT NULL,
              field TEXT NOT NULL, proposal_key TEXT NOT NULL, proposal_value TEXT,
              method TEXT, evidence TEXT, action TEXT NOT NULL CHECK(action IN ('accepted','rejected','corrected')),
              value TEXT, decided_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
            db.execute('CREATE INDEX IF NOT EXISTS decisions_lookup ON decisions(content_key,field,proposal_key,id)')
            db.execute('''CREATE TABLE IF NOT EXISTS named_places(
                lat REAL NOT NULL, lon REAL NOT NULL, title TEXT NOT NULL,
                PRIMARY KEY(lat,lon))''')
            db.execute('''CREATE TABLE IF NOT EXISTS place_batches(
                batch TEXT NOT NULL, decision_id INTEGER PRIMARY KEY, undone_at TEXT)''')

    def latest(self):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('''SELECT content_key,field,proposal_key,action,value,decided_at FROM decisions
                WHERE id IN (SELECT max(id) FROM decisions WHERE id NOT IN
                    (SELECT decision_id FROM place_batches WHERE undone_at IS NOT NULL)
                    GROUP BY content_key,field,proposal_key)''').fetchall()
        return {(r[0],r[1],r[2]): r[3:] for r in rows}

    def save(self, row, proposal, action, correction):
        if action == 'accepted' and proposal['method'] != 'manual':
            value = json.loads(proposal['value'])
        elif action == 'rejected' and proposal['method'] != 'manual':
            value = None
        elif action == 'corrected':
            value = validate_value(proposal['field'], correction.strip())
        else:
            raise ValueError('Ungültige Entscheidung.')
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute('''INSERT INTO decisions(path,content_key,field,proposal_key,proposal_value,
              method,evidence,action,value) VALUES(?,?,?,?,?,?,?,?,?)''',
              (row['path'],row['content_key'],proposal['field'],proposal_key(proposal),
               proposal['value'],proposal['method'],proposal['evidence'],action,
               json.dumps(value,ensure_ascii=False) if value is not None else None))
