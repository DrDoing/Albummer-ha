import { execFile } from 'node:child_process';
import { access } from 'node:fs/promises';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { parseArgs, promisify } from 'node:util';
import { pathToFileURL } from 'node:url';
import { fingerprint } from './inventory.mjs';

const execute = promisify(execFile);
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

export async function verifyPhotos(database, exiftool = 'exiftool') {
  await access(database);
  const db = new DatabaseSync(database);
  try {
    db.exec('PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000; BEGIN IMMEDIATE');
    if (db.prepare('PRAGMA application_id').get().application_id !== 0x414c424d) {
      throw new Error('Albummer-Inventar erforderlich.');
    }
    const { source } = db.prepare('SELECT source FROM settings').get();
    const files = db.prepare(`SELECT r.path, r.sha256, o.extension FROM reference_file r
      JOIN occurrence o ON o.path=r.path
      WHERE o.extension IN ('.jpg','.jpeg','.heic','.heif','.mov')`).all();
    db.exec(`CREATE TABLE IF NOT EXISTS live_photo (
      apple_id TEXT PRIMARY KEY, photo_sha256 TEXT NOT NULL UNIQUE REFERENCES content ON DELETE CASCADE,
      movie_sha256 TEXT NOT NULL UNIQUE REFERENCES content ON DELETE CASCADE
    ) STRICT; DELETE FROM live_photo;`);
    const groups = new Map();
    for (const { path: rel, sha256, extension } of files) {
      const file = path.join(source, rel);
      const movie = extension === '.mov';
      const tag = movie ? 'Keys:ContentIdentifier' : 'Apple:ContentIdentifier';
      const { stdout } = await execute(exiftool, ['-j', '-G1', '-' + tag, file], { windowsHide: true });
      const [meta] = JSON.parse(stdout);
      if (meta.Error || meta['ExifTool:Error']) throw new Error('Metadaten unlesbar: ' + rel);
      const id = meta[tag]?.trim().toLowerCase();
      if ((await fingerprint(file)).hash !== sha256) throw new Error('Inventar aktualisieren: ' + rel);
      if (!id || !uuid.test(id)) continue;
      if (!groups.has(id)) groups.set(id, { photo: [], movie: [] });
      groups.get(id)[movie ? 'movie' : 'photo'].push(sha256);
    }
    const insert = db.prepare('INSERT INTO live_photo VALUES (?, ?, ?)');
    let pairs = 0;
    for (const [id, { photo, movie }] of groups) {
      if (photo.length === 1 && movie.length === 1) {
        insert.run(id, photo[0], movie[0]);
        pairs++;
      }
    }
    db.exec('COMMIT');
    return pairs;
  } finally {
    db.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  try {
    const { values } = parseArgs({ options: { db: { type: 'string' }, exiftool: { type: 'string' } } });
    if (!values.db) throw new Error('Aufruf: node live-photos.mjs --db DATEI [--exiftool PROGRAMM]');
    console.log(JSON.stringify({ confirmed_pairs: await verifyPhotos(values.db, values.exiftool) }));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
