import assert from 'node:assert/strict';
import test from 'node:test';
import { compareMetadata } from '../compare-immich.mjs';

const asset = {
  localDateTime: '2021-06-02T18:20:30.125Z',
  exifInfo: { dateTimeOriginal: '2021-06-02T16:20:30.125Z', latitude: 0, longitude: -1 },
};

test('Vergleicht Ortszeit und UTC unabhängig und toleriert GPS-Rundung', () => {
  const tags = {
    'Keys:CreationDate': '2021:06:02 18:20:30+02:00',
    'Composite:GPSLatitude': 0,
    'Composite:GPSLongitude': -1.0000004,
  };
  const result = compareMetadata(tags, asset);
  assert.equal(result.timeStatus, 'match');
  assert.equal(result.gpsStatus, 'match');
  tags['Keys:CreationDate'] = '2021:06:02 18:20:30+01:00';
  assert.equal(compareMetadata(tags, asset).timeStatus, 'instant_mismatch');
  tags['Composite:GPSLongitude'] = -1.5;
  assert.equal(compareMetadata(tags, asset).gpsStatus, 'mismatch');
});

test('Unterscheidet fehlende Zeitzone, Dateidatum und fehlendes Medium', () => {
  const tags = { 'ExifIFD:DateTimeOriginal': '2021:06:02 18:20:30' };
  assert.equal(compareMetadata(tags, asset).timeStatus, 'local_only');
  const fallback = compareMetadata({ 'System:FileModifyDate': '2021:06:02 18:20:30+02:00' }, asset);
  assert.equal(fallback.timeStatus, 'matches_mtime');
  assert.equal(fallback.local, null);
  assert.equal(compareMetadata({}, asset).timeStatus, 'no_capture_date');
  assert.equal(compareMetadata(tags, undefined).timeStatus, 'missing_asset');
});
