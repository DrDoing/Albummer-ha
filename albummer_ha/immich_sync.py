"""Preview selected decisions and recheck the same Immich asset before writing."""
from contextlib import closing
from datetime import datetime
import hashlib
import hmac
import http.client
import json
from pathlib import PurePosixPath
import sqlite3
import ssl
from threading import Lock
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

write_lock = Lock()


class SyncError(Exception):
    pass


class Immich:
    def __init__(self, path):
        if not path.is_file():
            raise SyncError('Immich-Zugang fehlt. Bitte immich.json im App-Konfigurationsordner einrichten.')
        config = json.loads(path.read_text('utf-8-sig'))
        self.url = urlsplit(config['server'])
        self.root = PurePosixPath(config['archive'])
        self.key = config['key']
        self.pin = config.get('sha256', '').replace(':', '').lower()
        if self.url.scheme != 'https' or not self.url.hostname or not self.root.is_absolute():
            raise SyncError('HTTPS-Server und absoluter Archivpfad erforderlich.')

    def request(self, method, route, payload):
        context = ssl.create_default_context()
        if self.pin:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        with closing(http.client.HTTPSConnection(self.url.hostname, self.url.port,
                                                context=context, timeout=15)) as conn:
            conn.connect()
            if self.pin:
                fingerprint = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
                if not hmac.compare_digest(self.pin, fingerprint):
                    raise SyncError('Immich-Zertifikat stimmt nicht überein.')
            conn.request(method, '/api/' + route, json.dumps(payload),
                         {'x-api-key': self.key, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                raise SyncError(f'Immich meldet HTTP {response.status}. Zugang und Rechte prüfen.')
            return json.load(response)

    def find(self, target):
        if not target.startswith('Medien/') or '..' in PurePosixPath(target).parts:
            raise SyncError('Ungültiges Archivziel.')
        path = str(self.root / target)
        assets = self.request('POST', 'search/metadata',
                              dict(originalPath=path, withExif=True, size=100))['assets']
        matches = [a for a in assets['items'] if a['originalPath'] == path]
        if len(matches) != 1 or assets.get('nextPage'):
            raise SyncError('Kein eindeutiger Treffer im Immich-Archiv.')
        asset = matches[0]
        if asset.get('isOffline') or asset.get('isTrashed') or asset['type'] != 'IMAGE':
            raise SyncError('Bild ist in Immich nicht verfügbar.')
        return asset


def corrected_time(asset, day, fallback):
    local = datetime.fromisoformat(asset['localDateTime']).replace(tzinfo=None)
    desired = datetime.fromisoformat(day + 'T' + local.time().isoformat())
    zone = (asset.get('exifInfo') or {}).get('timeZone') or fallback
    if zone:
        try:
            tz = ZoneInfo(zone)
        except (KeyError, ValueError):
            try:
                tz = datetime.fromisoformat('2000-01-01T00:00:00' + zone.removeprefix('UTC')).tzinfo
            except ValueError:
                tz = None
        if tz:
            result = desired.replace(tzinfo=tz)
            if result.utcoffset() != result.replace(fold=1).utcoffset():
                raise SyncError('Uhrzeit an der Zeitumstellung bitte manuell prüfen.')
            return result.isoformat()
    raise SyncError('Immich-Zeitzone fehlt oder ist unklar. Bitte das Datum in Immich prüfen.')


def changes(asset, gps, day, fallback=''):
    exif = asset.get('exifInfo') or {}
    patch = {}
    lines = []
    if gps is not None:
        old = [exif.get('latitude'), exif.get('longitude')]
        if any(a is None or abs(a-b) > 0.000001 for a, b in zip(old, gps)):
            patch.update(latitude=gps[0], longitude=gps[1])
            before = 'ohne GPS' if None in old else ', '.join(map(str, old))
            lines.append(before + ' → ' + ', '.join(map(str, gps)))
    if day and asset['localDateTime'][:10] != day:
        patch['dateTimeOriginal'] = corrected_time(asset, day, fallback)
        lines.append(asset['localDateTime'][:19] + ' → ' + patch['dateTimeOriginal'])
    return patch, lines


def transfer(server, fields, apply):
    photo = server.places.photos[fields['path']]
    mode = fields['field']
    if mode not in ('gps', 'day', 'both'):
        raise SyncError('Bitte Feld auswählen.')
    with write_lock:
        with closing(sqlite3.connect(server.decisions.path)) as db:
            db.execute('BEGIN')
            gps = server.places.saved(db).get(photo.content_key) if mode != 'day' and not photo.gps else None
            day = server.places.saved(db, 'day', 'time').get(photo.content_key) if mode != 'gps' else None
        if not gps and not day:
            return dict(message='Keine gespeicherte Änderung.')
        client = Immich(server.plan.with_name('immich.json'))
        asset = client.find(photo.target)
        patch, lines = changes(asset, gps, day[:10] if day else None, fields.get('zone',''))
        if not patch:
            return dict(message='Bereits aktuell.')
        identity = [photo.digest, asset['id'], asset['originalPath'], asset['updatedAt'], patch, lines]
        signature = hmac.new(server.csrf_token.encode(), json.dumps(identity).encode(), 'sha256').hexdigest()
        if not apply:
            return dict(message=' · '.join(lines), signature=signature)
        if not hmac.compare_digest(signature, fields['signature']):
            raise SyncError('Geänderter Stand. Bitte erneut prüfen.')
        client.request('PUT', 'assets/' + str(UUID(asset['id'])), patch)
        return dict(message='Von Immich angenommen.')
