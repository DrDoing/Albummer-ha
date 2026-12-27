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
    from .review_store import proposal_key, validate_value
except ImportError:
    from review_store import proposal_key, validate_value


@dataclass(frozen=True)
class Photo:
    reference: str
    content_key: str
    target: str
    digest: str
    gps: tuple | None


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
                       i.target,i.verified_sha,m.latitude,m.longitude
                FROM media_paths p JOIN media m ON m.path=p.reference
                JOIN files f ON f.path=m.path JOIN archive.sources s ON s.path=p.path
                JOIN archive.items i ON i.target=s.target
                WHERE m.kind='foto' AND i.kind='foto' AND i.status='verified'
                  AND length(i.verified_sha)=64 ORDER BY p.path
            """)
            for path, ref, key, target, digest, lat, lon in rows:
                self.photos[path] = Photo(ref, key, target, digest,
                                          (lat, lon) if None not in (lat, lon) else None)
                self.folders[path.rpartition('/')[0]].append(path)

    @staticmethod
    def saved(db):
        # A later rejection supersedes an earlier acceptance of the same proposal.
        rows = db.execute("""SELECT content_key,value FROM decisions WHERE field='gps'
            AND action IN ('accepted','corrected') AND id IN (
              SELECT max(id) FROM decisions WHERE field='gps' AND id NOT IN
              (SELECT decision_id FROM place_batches WHERE undone_at IS NOT NULL)
              GROUP BY content_key,proposal_key)
            ORDER BY id""")
        return {key: json.loads(value) for key, value in rows}

    def listing(self, folder, store):
        with closing(sqlite3.connect(store.path)) as db:
            saved = self.saved(db)
        return [{'path': path, 'gps': photo.gps or saved.get(photo.content_key)}
                for path in self.folders.get(folder, ()) for photo in (self.photos[path],)]

    def assign(self, fields, store):
        paths = fields.get('paths')
        folder = fields.get('folder')
        if not isinstance(paths, list) or not paths or folder not in self.folders:
            raise ValueError('Bitte Bilder aus einem Ordner auswählen.')
        if any(path not in self.photos or path.rpartition('/')[0] != folder for path in paths):
            raise ValueError('Die Auswahl enthält ein unbekanntes Bild.')
        accuracy = fields['accuracy']
        if accuracy not in ('exact', 'approximate'):
            raise ValueError('Bitte Genauigkeit angeben.')
        with closing(sqlite3.connect(store.path, timeout=10)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            saved = self.saved(db)
            ref = fields.get('reference')
            evidence = {'accuracy': accuracy, 'source': fields['source']}
            if fields['source'] == 'photo':
                donor = self.photos[ref]
                coords = donor.gps or saved.get(donor.content_key)
                if not coords:
                    raise ValueError('Dieses Referenzbild hat keinen Ort.')
                if list(coords) != validate_value('gps', fields['coordinates']):
                    raise ValueError('Der Ort des Referenzbildes hat sich geändert.')
                evidence.update(reference=ref, reference_sha256=donor.digest)
            elif fields['source'] in ('map', 'input'):
                coords = validate_value('gps', fields['coordinates'])
            else:
                raise ValueError('Unbekannte Ortsquelle.')
            batch = uuid4().hex
            key = proposal_key(dict(field='gps', value='null', method='manual',
                                    confidence='review', evidence='[]'))
            count = 0
            for path in paths:
                photo = self.photos[path]
                if photo.gps or photo.content_key in saved:
                    continue
                # Use the same manual proposal identity as the single-photo review.
                provenance = dict(evidence, sha256=photo.digest, target=photo.target, source_path=path)
                inserted = db.execute("""INSERT INTO decisions(path,content_key,field,proposal_key,proposal_value,
                    method,evidence,action,value) VALUES(?,?,'gps',?,'null','manual',?,'corrected',?)""",
                    (photo.reference, photo.content_key, key, json.dumps(provenance), json.dumps(coords)))
                db.execute('INSERT INTO place_batches(batch,decision_id) VALUES(?,?)',
                           (batch, inserted.lastrowid))
                saved[photo.content_key] = coords
                count += 1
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
