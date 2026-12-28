"""Folder browsing and GPS decisions for verified archive photos."""
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from html import escape
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

try:
    from .localities import nearby_name
    from .review_store import proposal_key, validate_value
except ImportError:
    from localities import nearby_name
    from review_store import proposal_key, validate_value


@dataclass(frozen=True)
class Photo:
    reference: str
    content_key: str
    target: str
    digest: str
    gps: tuple | None
    captured: str | None = None


class Places:
    def __init__(self, inventory, plan, immutable):
        self.photos = {}
        self.folders = defaultdict(list)
        if not plan.is_file():
            return
        suffix = '?mode=ro' + ('&immutable=1' if immutable else '')
        with closing(sqlite3.connect(inventory.resolve().as_uri() + suffix, uri=True)) as db:
            db.execute('ATTACH DATABASE ? AS archive', (plan.resolve().as_uri() + suffix,))
            rows = db.execute("""
                SELECT p.path,m.path,coalesce(f.sha256,m.path || ':' || f.size || ':' || f.mtime),
                       i.target,i.verified_sha,m.latitude,m.longitude,m.captured
                FROM media_paths p JOIN media m ON m.path=p.reference
                JOIN files f ON f.path=m.path JOIN archive.sources s ON s.path=p.path
                JOIN archive.items i ON i.target=s.target
                WHERE m.kind='foto' AND i.kind='foto' AND i.status='verified'
                  AND length(i.verified_sha)=64 ORDER BY p.path
            """)
            for path, ref, key, target, digest, lat, lon, captured in rows:
                self.photos[path] = Photo(ref, key, target, digest,
                                          (lat, lon) if None not in (lat, lon) else None, captured)
                self.folders[path.rpartition('/')[0]].append(path)

    @staticmethod
    def saved(db, field='gps', related=None):
        # A later rejection supersedes an earlier acceptance of the same proposal.
        rows = db.execute("""SELECT content_key,value FROM decisions WHERE field IN (?,?)
            AND action IN ('accepted','corrected') AND id IN (
              SELECT max(id) FROM decisions WHERE field IN (?,?) AND id NOT IN
              (SELECT decision_id FROM place_batches WHERE undone_at IS NOT NULL)
              GROUP BY content_key,field,proposal_key)
            ORDER BY id""", (field, related, field, related))
        return {key: json.loads(value) for key, value in rows}

    def listing(self, folder, store):
        with closing(sqlite3.connect(store.path)) as db:
            saved = self.saved(db)
            days = self.saved(db, 'day', 'time')
        return [{'path': path, 'gps': photo.gps or saved.get(photo.content_key),
                 'gpsEdit': photo.content_key in saved and not photo.gps,
                 'dayEdit': photo.content_key in days,
                 'day': (days.get(photo.content_key) or photo.captured or '')[:10]}
                for path in self.folders.get(folder, ()) for photo in (self.photos[path],)]

    def pending(self, store):
        with closing(sqlite3.connect(store.path)) as db:
            db.execute('BEGIN')
            gps = self.saved(db)
            days = self.saved(db, 'day', 'time')
        result = {}
        for folder, paths in self.folders.items():
            flags = set()
            for path in paths:
                photo = self.photos[path]
                missing_gps = not photo.gps and photo.content_key not in gps
                missing_day = not photo.captured and photo.content_key not in days
                if missing_gps:
                    flags.add('gps')
                if missing_day:
                    flags.add('day')
                if missing_gps and missing_day:
                    flags.add('both')
                    break
            result[folder] = sorted(flags)
        return result

    @staticmethod
    def history(store):
        with closing(sqlite3.connect(store.path)) as db:
            points = {(lat, lon): title for lat, lon, title in db.execute('SELECT * FROM named_places')}
            for (value,) in db.execute("""SELECT DISTINCT value FROM decisions WHERE field='gps'
                    AND action IN ('corrected','accepted') AND value IS NOT NULL AND id NOT IN
                    (SELECT decision_id FROM place_batches WHERE undone_at IS NOT NULL)"""):
                points.setdefault(tuple(json.loads(value)), '')
        return [dict(coords=[lat, lon], title=title, locality=nearby_name(lat, lon))
                for (lat, lon), title in sorted(points.items(), key=lambda p: (p[1].casefold(), p[0]))]

    @staticmethod
    def set_title(db, coords, title):
        title = title.strip()
        if len(title) > 160:
            raise ValueError('Titel zu lang.')
        db.execute("""INSERT INTO named_places VALUES(?,?,?) ON CONFLICT(lat,lon)
                      DO UPDATE SET title=excluded.title""", (*coords, title))

    def rename(self, fields, store):
        coords = validate_value('gps', fields['coordinates'])
        with closing(sqlite3.connect(store.path, timeout=10)) as db, db:
            self.set_title(db, coords, fields['title'])
        return {'ok': True}

    def assign(self, fields, store):
        paths = fields.get('paths')
        folder = fields.get('folder')
        if not isinstance(paths, list) or not paths or folder not in self.folders:
            raise ValueError('Bitte Bilder aus einem Ordner auswählen.')
        if any(path not in self.photos or path.rpartition('/')[0] != folder for path in paths):
            raise ValueError('Die Auswahl enthält ein unbekanntes Bild.')
        field = fields.get('field', 'gps')
        if field not in ('day', 'gps'):
            raise ValueError('Unbekanntes Feld.')
        with closing(sqlite3.connect(store.path, timeout=10)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            saved = self.saved(db, field, 'time' if field == 'day' else None)
            ref = fields.get('reference')
            evidence = {'source': fields['source']}
            if field == 'gps':
                evidence['accuracy'] = fields['accuracy']
                if evidence['accuracy'] not in ('exact', 'approximate'):
                    raise ValueError('Bitte Genauigkeit angeben.')
            if field == 'day':
                value = validate_value('day', fields['day'])
                if fields['source'] not in ('folder', 'input'):
                    raise ValueError('Unbekannte Datumsquelle.')
                if fields['source'] == 'folder':
                    if value.replace('-', '') not in folder.split('/'):
                        raise ValueError('Ordnerdatum stimmt nicht überein.')
                    evidence['folder'] = folder
            elif fields['source'] == 'photo':
                donor = self.photos[ref]
                coords = donor.gps or saved.get(donor.content_key)
                if not coords:
                    raise ValueError('Dieses Referenzbild hat keinen Ort.')
                if list(coords) != validate_value('gps', fields['coordinates']):
                    raise ValueError('Der Ort des Referenzbildes hat sich geändert.')
                evidence.update(reference=ref, reference_sha256=donor.digest)
                value = coords
            elif fields['source'] in ('map', 'input', 'history'):
                coords = validate_value('gps', fields['coordinates'])
                value = coords
            else:
                raise ValueError('Unbekannte Ortsquelle.')
            batch = uuid4().hex
            key = proposal_key(dict(field=field, value='null', method='manual',
                                    confidence='review', evidence='[]'))
            count = 0
            for path in paths:
                photo = self.photos[path]
                if field == 'gps' and (photo.gps or photo.content_key in saved):
                    continue
                if field == 'day' and (saved.get(photo.content_key) or photo.captured or '')[:10] == value:
                    continue
                # Use the same manual proposal identity as the single-photo review.
                provenance = dict(evidence, sha256=photo.digest, target=photo.target, source_path=path)
                inserted = db.execute("""INSERT INTO decisions(path,content_key,field,proposal_key,proposal_value,
                    method,evidence,action,value) VALUES(?,?,?,?,'null','manual',?,'corrected',?)""",
                    (photo.reference, photo.content_key, field, key, json.dumps(provenance), json.dumps(value)))
                db.execute('INSERT INTO place_batches(batch,decision_id) VALUES(?,?)',
                           (batch, inserted.lastrowid))
                saved[photo.content_key] = value
                count += 1
            if count and field == 'gps' and fields.get('title','').strip():
                self.set_title(db, value, fields['title'])
            return {'saved': count, 'skipped': len(paths) - count, 'batch': batch if count else None}

    @staticmethod
    def undo(batch, store):
        with closing(sqlite3.connect(store.path, timeout=10)) as db, db:
            count = db.execute("""UPDATE place_batches SET undone_at=CURRENT_TIMESTAMP
                                  WHERE batch=? AND undone_at IS NULL""", (batch,)).rowcount
            return {'undone': count}

    def page(self, token):
        if not self.folders:
            return '<h1>Orte nachtragen</h1><p>Im Kopierplan liegen keine verifizierten Archivbilder vor.</p>'
        options = ''.join(f'<option value="{escape(folder)}">{escape(folder or "(Hauptordner)")}</option>'
                          for folder in sorted(self.folders, key=str.casefold))
        template = Path(__file__).with_name('static').joinpath('places.html').read_text('utf-8')
        return template.replace('{token}', token).replace('{folders}', options)
