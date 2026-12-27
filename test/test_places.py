import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from albummer_ha.places import Photo, Places
from albummer_ha.review_store import DecisionStore


class FolderPlacesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = DecisionStore(root / 'decisions.sqlite')
        self.places = Places(root / 'inventory', root / 'missing-plan', True)
        a = Photo('trip/a.jpg', 'a:12:34', 'Medien/trip/a.jpg', 'a' * 64, None)
        b = Photo('trip/b.jpg', 'b', 'Medien/trip/b.jpg', 'b' * 64, None)
        donor = Photo('other/r.jpg', 'r', 'Medien/other/r.jpg', 'c' * 64, (49, 7))
        self.places.photos.update({'trip/a.jpg': a, 'trip/duplicate.jpg': a,
                                   'trip/b.jpg': b, 'other/r.jpg': donor})
        for path in self.places.photos:
            self.places.folders[path.split('/')[0]].append(path)
        self.fields = dict(source='photo', reference='other/r.jpg', coordinates='49, 7',
                           accuracy='approximate', paths=self.places.folders['trip'], folder='trip')

    def test_batch_reference_alias_retry_and_undo(self):
        result = self.places.assign(self.fields, self.store)
        self.assertEqual((result['saved'], result['skipped']), (2, 1))
        self.assertEqual(self.places.assign(self.fields, self.store)['saved'], 0)
        self.assertEqual(len(self.store.latest()), 2)
        self.assertTrue(all(row['gps'] == [49, 7] for row in self.places.listing('trip', self.store)))
        self.assertEqual(self.places.undo(result['batch'], self.store)['undone'], 2)
        self.assertFalse(self.store.latest())
        self.assertTrue(all(row['gps'] is None for row in self.places.listing('trip', self.store)))

    def test_map_validation_and_existing_location(self):
        fields = dict(self.fields, source='map', coordinates='0, -180')
        with self.assertRaises(ValueError):
            self.places.assign(dict(fields, coordinates='0, 181'), self.store)
        with self.assertRaises(ValueError):
            self.places.assign(dict(fields, paths=['trip/a.jpg', 'other/r.jpg']), self.store)
        self.assertFalse(self.store.latest())
        self.assertEqual(self.places.assign(fields, self.store)['saved'], 2)
        self.assertEqual(self.places.assign(dict(fields, folder='other', paths=['other/r.jpg']),
                                           self.store)['saved'], 0)
        with closing(sqlite3.connect(self.store.path)) as db:
            record = db.execute('SELECT evidence FROM decisions ORDER BY id LIMIT 1').fetchone()[0]
        self.assertIn('Medien/trip/a.jpg', record)
        self.assertIn('approximate', record)

    def test_correct_capture_day_and_undo(self):
        path = 'trip/b.jpg'
        self.places.photos[path] = replace(self.places.photos[path], captured='2001-12-24T11:15:00')
        fields = dict(folder='trip', paths=[path], field='day', day='2001-12-25', source='input')
        result = self.places.assign(fields, self.store)
        def day():
            return next(p['day'] for p in self.places.listing('trip', self.store) if p['path'] == path)
        self.assertEqual(day(), '2001-12-25')
        self.assertEqual(self.places.assign(fields, self.store)['saved'], 0)
        self.places.undo(result['batch'], self.store)
        self.assertEqual(day(), '2001-12-24')

    @patch('albummer_ha.places.nearby_name', return_value='Beispielort (DE), 1,0 km')
    def test_name_legacy_coordinate(self, lookup):
        self.places.assign(self.fields, self.store)
        self.assertEqual(self.places.history(self.store)[0]['title'], '')
        self.places.rename(dict(coordinates='49,7', title='Zuhause'), self.store)
        self.assertEqual(self.places.history(self.store), [
            dict(title='Zuhause', coords=[49, 7], locality=lookup.return_value)])
