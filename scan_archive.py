"""Read-only archive scan with a resumable local SQLite cache (Python 3.11+)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor


IMAGES = {'.jpg', '.jpeg', '.heic', '.heif', '.png', '.bmp', '.gif', '.webp', '.tiff', '.tif', '.dng'}
VIDEOS = {'.mov', '.mpg', '.mpeg', '.mp4', '.mts', '.m2ts', '.3gp', '.avi', '.m4v', '.mkv'}
TAGS = ['DateTimeOriginal', 'OffsetTimeOriginal', 'SubSecTimeOriginal', 'CreateDate',
        'CreationDate', 'DateCreated', 'MediaCreateDate', 'TrackCreateDate', 'GPSLatitude',
        'GPSLongitude', 'GPSDateTime', 'ContentIdentifier', 'MediaGroupUUID',
        'ImageWidth', 'ImageHeight', 'Model', 'Make', 'FileType', 'Duration', 'Error', 'Warning']


def walk(root, folder):
    with os.scandir(folder) as entries:
        for item in entries:
            if item.is_dir(follow_symlinks=False):
                yield from walk(root, item.path)
            elif item.is_file(follow_symlinks=False):
                stat = item.stat(follow_symlinks=False)
                rel = os.path.relpath(item.path, root).replace(os.sep, '/')
                yield rel, stat.st_size, stat.st_mtime_ns, os.path.splitext(item.name)[1].lower()


def refresh(db, root):
    with db:
        db.execute('CREATE TEMP TABLE current AS SELECT path,size,mtime,ext FROM files WHERE 0')
        db.executemany('INSERT INTO current VALUES(?,?,?,?)', walk(root, root))
        db.execute('CREATE UNIQUE INDEX current_path ON current(path)')
        db.execute('''DELETE FROM files WHERE NOT EXISTS (SELECT 1 FROM current c
                      WHERE c.path=files.path AND c.size=files.size AND c.mtime=files.mtime)''')
        db.execute('INSERT OR IGNORE INTO files(path,size,mtime,ext) SELECT * FROM current')
        db.execute('DROP TABLE current')


def connect(filename, root):
    if filename.is_relative_to(root) or str(filename).startswith('\\\\'):
        raise ValueError('Use a local database outside the archive')
    db = sqlite3.connect(filename, timeout=60)
    db.execute('PRAGMA busy_timeout=60000')
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if tables and not {'files', 'settings'} <= tables:
        db.close()
        raise ValueError('Choose a separate archive scan database')
    db.execute('PRAGMA journal_mode=WAL')
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, source TEXT)')
        db.execute('INSERT OR IGNORE INTO settings VALUES(1,?)', (str(root),))
        if Path(db.execute('SELECT source FROM settings WHERE id=1').fetchone()[0]) != root:
            raise ValueError('This inventory belongs to another source')
        db.execute('''CREATE TABLE IF NOT EXISTS files(
            path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, ext TEXT,
            sha256 TEXT, hash_error TEXT, meta TEXT, meta_error TEXT)''')
        db.execute('CREATE INDEX IF NOT EXISTS file_size ON files(size)')
    return db


def fingerprint(root, row):
    path, size, mtime = row
    try:
        with (root / path).open('rb', buffering=0) as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            stat = os.fstat(stream.fileno())
        if (stat.st_size, stat.st_mtime_ns) != (size, mtime):
            raise OSError('File changed during scan')
        return digest, None, path, size, mtime
    except OSError as exc:
        return None, str(exc), path, size, mtime


def hash_files(db, root, jobs):
    rows = db.execute('''SELECT path,size,mtime FROM files WHERE sha256 IS NULL AND
        size IN (SELECT size FROM files GROUP BY size HAVING count(*)>1)
        ORDER BY size DESC''').fetchall()
    print('Hash candidates:', len(rows), 'bytes:', sum(row[1] for row in rows), flush=True)
    start = time.monotonic()
    done = 0
    with ThreadPoolExecutor(jobs) as pool:
        for index in range(0, len(rows), 128):
            batch = rows[index:index+128]
            results = list(pool.map(lambda row: fingerprint(root, row), batch))
            with db:
                db.executemany('''UPDATE files SET sha256=?, hash_error=?
                    WHERE path=? AND size=? AND mtime=?''', results)
            done += sum(row[1] for row in batch)
            if index % 2048 == 0:
                print('Hashed:', index+len(batch), done, round(time.monotonic()-start), flush=True)
            if all(row[1] for row in results):
                raise OSError('Whole batch failed: ' + results[0][1])


def extract_batch(root, tool, rows):
    names = [str(root / row[0]) for row in rows]
    if any('\n' in name or '\r' in name for name in names):
        raise ValueError('Newline in filename')
    command = [tool, '-charset', 'filename=UTF8', '-api', 'LargeFileSupport=1',
               '-fast', '-j', '-G1', '-n', *['-' + tag for tag in TAGS], '-@', '-']
    try:
        result = subprocess.run(command, input=('\n'.join(names)+'\n').encode(),
                                capture_output=True, timeout=180)
        metadata = json.loads(result.stdout)
    except (ValueError, subprocess.TimeoutExpired) as exc:
        if len(rows) == 1:
            return [(None, str(exc), *rows[0])]
        middle = len(rows) // 2
        return extract_batch(root, tool, rows[:middle]) + extract_batch(root, tool, rows[middle:])
    records = {os.path.normpath(item.pop('SourceFile')): item for item in metadata}
    output = []
    for name, row in zip(names, rows):
        item = records.get(os.path.normpath(name))
        if not item:
            error = 'ExifTool: missing response'
        else:
            error = item.get('ExifTool:Error')
        output.append((None if error else json.dumps(item, ensure_ascii=False), error, *row))
    return output


def extract_files(db, root, jobs, tool):
    rows = [(p, s, t) for p, s, t, ext in db.execute(
        'SELECT path,size,mtime,ext FROM files WHERE meta IS NULL ORDER BY path')
        if ext in IMAGES or ext in VIDEOS]
    print('Metadata candidates:', len(rows), flush=True)
    start = time.monotonic()
    batches = [rows[i:i+200] for i in range(0, len(rows), 200)]
    with ThreadPoolExecutor(jobs) as pool:
        for i, batch in enumerate(pool.map(lambda chunk: extract_batch(root, tool, chunk), batches)):
            with db:
                db.executemany('''UPDATE files SET meta=?, meta_error=?
                    WHERE path=? AND size=? AND mtime=?''', batch)
            if i % 20 == 0:
                print('Metadata:', i*200 + len(batch), round(time.monotonic()-start), flush=True)
            if len(batch) >= 100 and all(row[1] for row in batch):
                raise OSError('Whole metadata batch failed: ' + batch[0][1])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['list', 'hash', 'metadata'])
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--exiftool', default='exiftool')
    args = parser.parse_args()
    root = args.source.resolve(strict=True)
    db = connect(args.db.resolve(), root)
    try:
        if args.stage == 'list':
            refresh(db, root)
        elif args.stage == 'hash':
            hash_files(db, root, args.jobs)
        else:
            extract_files(db, root, args.jobs, args.exiftool)
        print('Files, hashes, metadata, read errors:', db.execute('''SELECT count(*),
              count(sha256), count(meta), count(hash_error)+count(meta_error) FROM files''').fetchone())
    finally:
        db.close()


if __name__ == '__main__':
    main()
