import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scan_archive import connect, hash_files, refresh
from simulate import Medium, live_photos, simulate, suggest_positions


def example(number, gps=None):
    return Medium(f'event/IMG_{number:04d}.jpg', 'foto', 'Camera', (), None,
                  datetime(2020, 5, 6, 12, number), 'EXIF', gps)


class AnalysisTest(unittest.TestCase):
    def test_hash_and_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'
            root.mkdir()
            for name, data in [('a.jpg', b'abc'), ('b.jpg', b'abc'), ('c.jpg', b'xyz'), ('d.jpg', b'1')]:
                (root / name).write_bytes(data)
            db = connect(Path(temp) / 'scan.sqlite', root)
            try:
                refresh(db, root)
                hash_files(db, root, 2)
                self.assertEqual(db.execute('SELECT count(sha256),count(DISTINCT sha256) FROM files').fetchone(), (3, 2))
                db.execute('UPDATE files SET meta=?', (json.dumps({'File:FileType': 'JPEG'}),))
                db.commit()
                simulate(db)
                self.assertEqual(db.execute('SELECT count(*),sum(copies) FROM media').fetchone(), (3, 4))
                (root / 'a.jpg').write_bytes(b'changed')
                refresh(db, root)
                self.assertEqual(db.execute('SELECT count(meta),count(sha256) FROM files').fetchone(), (3, 2))
                with self.assertRaises(ValueError):
                    simulate(db)
                db.rollback()
                self.assertEqual(db.execute('SELECT count(*) FROM media').fetchone()[0], 3)
            finally:
                db.close()

    def test_live_offset_conflict(self):
        a, b = example(1), example(2, (51, 10))
        a.identifier = b.identifier = 'test'
        b.kind = 'video'
        a.captured = datetime.fromisoformat('2020-05-06T12:05:00+02:00')
        b.captured = datetime.fromisoformat('2020-05-06T12:05:00+08:00')
        live_photos([a, b])
        self.assertIn('live_offset_conflict', a.flags)
        self.assertFalse(a.suggestions)

    def test_neighbours(self):
        a, b, c = example(1, (51, 10)), example(2), example(3, (51, 10.0002))
        suggest_positions([a, b, c])
        self.assertEqual(b.suggestions['gps'][1], 'neighbours')
        self.assertIsNone(b.gps)
        c.gps = (52, 10)
        other = example(2)
        suggest_positions([a, other, c])
        self.assertFalse(other.suggestions)
