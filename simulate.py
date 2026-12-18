"""Reconcile an archive inventory with an optional Apple Photos export, without writing media."""
import argparse
import bisect
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path, PurePosixPath
import re
import sqlite3
import uuid

from scan_archive import IMAGES, VIDEOS


DATE_FIELDS = ('ExifIFD:DateTimeOriginal', 'Keys:CreationDate', 'H264:DateTimeOriginal',
               'UserData:DateTimeOriginal', 'RIFF:DateTimeOriginal', 'IFD0:DateTimeOriginal',
               'XMP-exif:DateTimeOriginal', 'XMP-photoshop:DateCreated', 'XMP-xmp:CreateDate',
               'ExifIFD:CreateDate', 'QuickTime:CreateDate', 'Track1:MediaCreateDate')
VIDEO_TYPES = {'MOV', 'MP4', 'M4V', 'MPEG', 'M2TS', '3GP', 'AVI', 'MKV'}
CALENDAR = re.compile(r'(?<!\d)((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)')
FILENAME_TIME = re.compile(r'(?<!\d)((?:19|20)\d{6})[_ -]?(\d{6})(?:\d{3})?(?!\d)')


def valid_date(value, today):
    return date(1900, 1, 1) <= value <= today + timedelta(days=1) and value != date(1904, 1, 1)


def capture(tags, today):
    invalid = False
    for key in DATE_FIELDS:
        raw = tags.get(key)
        if not raw:
            continue
        raw = str(raw)
        try:
            value = datetime.fromisoformat(raw[:10].replace(':', '-') + raw[10:])
            if not valid_date(value.date(), today) or len(raw) < 19:
                raise ValueError
            offset = tags.get('ExifIFD:OffsetTimeOriginal')
            if value.tzinfo is None and key == 'ExifIFD:DateTimeOriginal' and offset:
                value = datetime.fromisoformat(value.isoformat() + str(offset))
            return value, key, invalid
        except ValueError:
            invalid = True
    return None, None, invalid


def coordinate(lat, lon):
    if isinstance(lat, (float, int)) and isinstance(lon, (float, int)):
        if abs(lat) <= 90 and abs(lon) <= 180 and (lat or lon):
            return lat, lon
    return None


def metres(a, b):
    y, x = map(math.radians, a)
    v, u = map(math.radians, b)
    h = math.sin((y-v)/2)**2 + math.cos(y)*math.cos(v)*math.sin((x-u)/2)**2
    return 12742000 * math.asin(min(1, math.sqrt(h)))


def local_time(value):
    return value.replace(tzinfo=None)


def seconds_between(a, b):
    if a.tzinfo is None or b.tzinfo is None:
        a, b = local_time(a), local_time(b)
    return abs((a-b).total_seconds())


def calendar_day(name, today):
    match = CALENDAR.search(name)
    if match:
        try:
            day = date(*map(int, match.groups()))
            if valid_date(day, today):
                return day
        except ValueError:
            pass
    return None


@dataclass(slots=True)
class Medium:
    path: str
    kind: str
    camera: str
    dimensions: tuple
    identifier: str | None
    captured: datetime | None
    source: str | None
    gps: tuple | None
    copies: int = 1
    iphone: str | None = None
    screenshot: bool = False
    partner: str | None = None
    flags: set = field(default_factory=set)
    suggestions: dict = field(default_factory=dict)

    def propose(self, key, value, method, confidence, *evidence):
        if value is not None and key not in self.suggestions:
            self.suggestions[key] = (value, method, confidence, evidence)


def parse_medium(path, ext, tags, today):
    file_type = tags['File:FileType']
    kind = 'video' if file_type in VIDEO_TYPES else 'foto'
    camera = tags.get('IFD0:Model') or tags.get('Keys:Model') or tags.get('UserData:Model') or ''
    dimensions = ()
    for group in ('File', 'PNG', 'Track1', 'Track2', 'H264', 'MPEG', 'RIFF', 'IFD0'):
        width, height = (tags.get(group + ':' + name) for name in ('ImageWidth', 'ImageHeight'))
        if width and height:
            dimensions = tuple(sorted((int(width), int(height))))
            break
    raw_id = tags.get('Apple:ContentIdentifier') or tags.get('Keys:ContentIdentifier')
    try:
        identifier = str(uuid.UUID(str(raw_id))) if raw_id else None
    except ValueError:
        identifier = None
    captured, source, invalid = capture(tags, today)
    gps = coordinate(tags.get('Composite:GPSLatitude'), tags.get('Composite:GPSLongitude'))
    item = Medium(path, kind, str(camera), dimensions, identifier, captured, source, gps)
    item.screenshot = bool(re.search(r'screenshot|bildschirmfoto', path, re.I))
    if invalid:
        item.flags.add('invalid_time')
    if (ext in VIDEOS) != (kind == 'video'):
        item.flags.add('media_type_conflict')
    if gps is None and 'Composite:GPSLatitude' in tags:
        item.flags.add('invalid_gps')
    return item


def reference_rank(path, phone_dir):
    folder = path.rpartition('/')[0]
    bulk = folder == phone_dir or re.search(r'iphone|whatsapp|backup|sicherung', folder, re.I)
    return bool(bulk), not bool(CALENDAR.search(folder)), len(path), path


def load_media(db, phone_dir, today):
    contents = {}
    phone_paths = {}
    locations = []
    for path, ext, digest, raw, error in db.execute(
            'SELECT path,ext,sha256,meta,meta_error FROM files ORDER BY path'):
        if ext not in IMAGES and ext not in VIDEOS:
            continue
        if error:
            continue
        if not raw:
            raise ValueError('Metadata scan incomplete')
        key = digest or path
        item = contents.get(key)
        if not item:
            item = parse_medium(path, ext, json.loads(raw), today)
            contents[key] = item
        else:
            item.copies += 1
            if reference_rank(path, phone_dir) < reference_rank(item.path, phone_dir):
                item.path = path
        locations.append((path, item))
        directory, _, name = path.rpartition('/')
        if directory == phone_dir:
            phone_paths[name.casefold()] = item
    return list(contents.values()), locations, phone_paths


def enrich_iphone(filename, phone_paths, today):
    phone = sqlite3.connect(':memory:')
    phone.deserialize(filename.read_bytes())
    phone.execute('PRAGMA query_only=ON')
    phone.row_factory = sqlite3.Row
    matches = defaultdict(list)
    anchors = []
    for row in phone.execute('''SELECT uuid,datei,aufnahme_utc,tz_offset_s,lat,lon,art,
                                breite,hoehe,screenshot FROM asset WHERE datei IS NOT NULL'''):
        item = phone_paths.get(row['datei'].casefold())
        if item:
            matches[item.path].append((item, row))
    phone.close()
    for entries in matches.values():
        item, row = entries[0]
        if len(entries) != 1:
            item.flags.add('iphone_ambiguous')
            continue
        item.screenshot |= bool(row['screenshot'])
        if item.kind != row['art']:
            item.flags.add('iphone_type')
            continue
        if item.dimensions and row['breite'] and row['hoehe']:
            if item.dimensions != tuple(sorted((row['breite'], row['hoehe']))):
                item.flags.add('iphone_dimensions')
                continue
        utc = datetime.fromisoformat(row['aufnahme_utc'])
        offset = row['tz_offset_s']
        if not valid_date(utc.date(), today):
            item.flags.add('iphone_invalid_time')
            continue
        dt = utc.astimezone(timezone(timedelta(seconds=offset))) if offset is not None else utc
        if item.captured:
            if not item.captured.tzinfo and offset is None:
                item.flags.add('iphone_offset_unknown')
                continue
            if seconds_between(item.captured, dt) > 5:
                item.flags.add('iphone_time_conflict')
                continue
        item.iphone = row['uuid']
        gps = coordinate(row['lat'], row['lon'])
        if gps and not item.screenshot:
            anchors.append((utc, gps, item))
        if item.gps and gps and metres(item.gps, gps) > 100:
            item.flags.add('iphone_gps_conflict')
        if not item.captured:
            item.propose('time', dt.isoformat(), 'iphone', 'review', item.iphone)
        elif item.captured.tzinfo is None and offset is not None:
            item.propose('offset_seconds', offset, 'iphone', 'high', item.iphone)
        if not item.gps and not item.screenshot:
            item.propose('gps', gps, 'iphone', 'high' if item.captured else 'review', item.iphone)
    return anchors, matches


def phone_neighbours(anchors, matches):
    anchors.sort(key=lambda anchor: anchor[0])
    times = [a[0] for a in anchors]
    for entries in matches.values():
        item, row = entries[0]
        if not item.iphone or item.flags or item.screenshot or item.gps or 'gps' in item.suggestions:
            continue
        target = datetime.fromisoformat(row['aufnahme_utc'])
        index = bisect.bisect_left(times, target)
        if not 0 < index < len(times) or target == times[index]:
            continue
        t1, gps1, before = anchors[index-1]
        t2, gps2, after = anchors[index]
        if before.flags or after.flags or before.partner == after.path:
            continue
        if max((target-t1).total_seconds(), (t2-target).total_seconds()) > 120:
            continue
        if metres(gps1, gps2) > 100 or abs(gps1[1]-gps2[1]) > 180:
            continue
        midpoint = tuple((x+y)/2 for x, y in zip(gps1, gps2))
        item.propose('gps', midpoint, 'iphone_neighbours', 'review', before.path, after.path)


def live_photos(media):
    groups = defaultdict(list)
    for item in media:
        if item.identifier:
            groups[item.identifier].append(item)
    for group in groups.values():
        if len(group) != 2 or group[0].kind == group[1].kind:
            for item in group:
                item.flags.add('live_unpaired' if len(group) == 1 else 'live_ambiguous')
            continue
        a, b = group
        a.partner, b.partner = b.path, a.path
        if a.captured and b.captured and seconds_between(a.captured, b.captured) > 5:
            flag = 'live_time_conflict'
            if seconds_between(local_time(a.captured), local_time(b.captured)) <= 5:
                flag = 'live_offset_conflict'
            a.flags.add(flag)
            b.flags.add(flag)
            continue
        for item, peer in ((a, b), (b, a)):
            if not item.gps and not item.screenshot:
                item.propose('gps', peer.gps, 'live_photo', 'high', peer.path)
            if not item.captured and peer.captured:
                item.propose('time', peer.captured.isoformat(), 'live_photo', 'high', peer.path)
            if item.captured and not item.captured.tzinfo and peer.captured and peer.captured.tzinfo:
                item.propose('offset_seconds', int(peer.captured.utcoffset().total_seconds()),
                             'live_photo', 'high', peer.path)


def suggest_dates(item, today):
    if item.captured or 'time' in item.suggestions:
        return
    path = PurePosixPath(item.path)
    match = FILENAME_TIME.search(path.stem)
    if match:
        try:
            value = datetime.strptime(''.join(match.groups()), '%Y%m%d%H%M%S')
            if valid_date(value.date(), today):
                item.propose('time', value.isoformat(), 'filename', 'review', path.name)
                return
        except ValueError:
            pass
    for part in reversed(path.parts):
        day = calendar_day(part, today)
        if day:
            item.propose('day', day.isoformat(), 'filename' if part == path.name else 'folder',
                         'review', part)
            break


def suggest_positions(media):
    groups = defaultdict(list)
    for item in media:
        if item.captured and item.camera and not item.screenshot and not item.flags:
            folder = item.path.rpartition('/')[0]
            groups[folder, item.camera, item.captured.date()].append(item)
    for group in groups.values():
        anchors = sorted((i for i in group if i.gps and not (i.partner and i.kind == 'video')),
                         key=lambda i: local_time(i.captured))
        times = [local_time(i.captured) for i in anchors]
        for item in group:
            if item.gps or 'gps' in item.suggestions:
                continue
            target = local_time(item.captured)
            index = bisect.bisect_left(times, target)
            if not 0 < index < len(times) or target == times[index]:
                continue
            before, after = anchors[index-1], anchors[index]
            if max((target-times[index-1]).total_seconds(), (times[index]-target).total_seconds()) > 120:
                continue
            offsets = {i.captured.utcoffset() for i in (before, item, after) if i.captured.tzinfo}
            if len(offsets) > 1 or metres(before.gps, after.gps) > 100:
                continue
            if abs(before.gps[1]-after.gps[1]) > 180:
                continue
            midpoint = tuple((x+y)/2 for x, y in zip(before.gps, after.gps))
            item.propose('gps', midpoint, 'neighbours', 'review', before.path, after.path)


def sequence_times(media):
    sequences = defaultdict(dict)
    for item in media:
        if item.flags or item.screenshot or not item.camera or (item.partner and item.kind == 'video'):
            continue
        path = PurePosixPath(item.path)
        match = re.fullmatch(r'([A-Za-z_-]+)(\d{3,8})', path.stem)
        if match:
            seq = sequences[path.parent, item.camera, match[1]]
            index = int(match[2])
            seq[index] = item if index not in seq else None
    for seq in sequences.values():
        for index, item in seq.items():
            if not item or item.captured or 'time' in item.suggestions:
                continue
            a, b = seq.get(index-1), seq.get(index+1)
            if not a or not b or not a.captured or not b.captured:
                continue
            if a.captured.utcoffset() != b.captured.utcoffset() or a.captured.date() != b.captured.date():
                continue
            if 0 < (b.captured-a.captured).total_seconds() <= 240:
                interval = [a.captured.isoformat(), b.captured.isoformat()]
                item.propose('interval', interval, 'sequence', 'review', a.path, b.path)


def save(db, media, locations):
    db.execute('DROP VIEW IF EXISTS review_queue')
    db.execute('DROP TABLE IF EXISTS simulation')
    db.execute('DROP TABLE IF EXISTS media')
    db.execute('DROP TABLE IF EXISTS media_paths')
    db.execute('''CREATE TABLE media(path TEXT PRIMARY KEY, kind TEXT, copies INTEGER,
        camera TEXT, captured TEXT, date_source TEXT, latitude REAL, longitude REAL,
        iphone_uuid TEXT, screenshot INTEGER, apple_id TEXT, partner TEXT, flags TEXT)''')
    db.execute('CREATE TABLE media_paths(path TEXT PRIMARY KEY, reference TEXT)')
    db.execute('''CREATE TABLE simulation(path TEXT, field TEXT, value TEXT, method TEXT,
        confidence TEXT, evidence TEXT, PRIMARY KEY(path,field))''')
    db.executemany('INSERT INTO media_paths VALUES(?,?)', ((p, i.path) for p, i in locations))
    db.executemany('INSERT INTO media VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', (
        (i.path, i.kind, i.copies, i.camera, i.captured.isoformat() if i.captured else None,
         i.source, *(i.gps or (None,None)), i.iphone, int(i.screenshot), i.identifier,
         i.partner, ','.join(sorted(i.flags))) for i in media))
    db.executemany('INSERT INTO simulation VALUES(?,?,?,?,?,?)', (
        (i.path, key, json.dumps(value, ensure_ascii=False), method, confidence,
         json.dumps(evidence, ensure_ascii=False)) for i in media
        for key, (value, method, confidence, evidence) in i.suggestions.items()))
    db.execute('''CREATE VIEW review_queue AS
        SELECT m.path, m.flags, m.captured IS NULL AS missing_time,
               m.latitude IS NULL AND NOT m.screenshot AS missing_gps,
               (SELECT group_concat(s.method) FROM simulation s WHERE s.path=m.path) AS proposals
        FROM media m WHERE m.flags<>'' OR m.captured IS NULL OR (m.latitude IS NULL AND NOT m.screenshot)''')


def simulate(db, phone_dir=None, iphone=None):
    today = date.today()
    db.execute('BEGIN IMMEDIATE')
    if not db.execute('SELECT source FROM settings WHERE id=1').fetchone():
        raise ValueError('Archive database required')
    if db.execute('''SELECT 1 FROM files WHERE sha256 IS NULL AND size IN
                  (SELECT size FROM files GROUP BY size HAVING count(*)>1) LIMIT 1''').fetchone():
        raise ValueError('Hash scan incomplete')
    media, locations, phone_paths = load_media(db, phone_dir, today)
    if iphone:
        if not phone_paths:
            raise ValueError('No media found in the selected phone directory')
        anchors, matches = enrich_iphone(iphone, phone_paths, today)
    live_photos(media)
    if iphone:
        phone_neighbours(anchors, matches)
    for item in media:
        suggest_dates(item, today)
    suggest_positions(media)
    sequence_times(media)
    save(db, media, locations)
    db.commit()
    print('Readable paths:', len(locations), 'distinct media:', len(media))
    print('Flags:', Counter(flag for i in media for flag in i.flags))
    print('Proposals:', db.execute('SELECT field,method,count(*) FROM simulation GROUP BY 1,2').fetchall())


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--iphone', type=Path)
    parser.add_argument('--phone-dir')
    args = parser.parse_args()
    if bool(args.iphone) != bool(args.phone_dir):
        parser.error('Supply --iphone and --phone-dir together')
    connection = sqlite3.connect(args.db.resolve(strict=True).as_uri() + '?mode=rw', uri=True)
    try:
        simulate(connection, args.phone_dir, args.iphone)
    finally:
        connection.close()
