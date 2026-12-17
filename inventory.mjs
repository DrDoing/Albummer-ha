import { createHash } from 'node:crypto';
import { lstat, open, opendir, realpath } from 'node:fs/promises';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { parseArgs } from 'node:util';
import { pathToFileURL } from 'node:url';

const appId = 0x414c424d;
const schema = `
  CREATE TABLE settings (source TEXT NOT NULL);
  CREATE TABLE content (
    sha256 TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL CHECK (bytes >= 0)
  ) STRICT;
  CREATE TABLE occurrence (
    path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL REFERENCES content(sha256),
    preferred INTEGER NOT NULL,
    directory TEXT NOT NULL,
    stem TEXT NOT NULL,
    extension TEXT NOT NULL
  ) STRICT;
  CREATE INDEX occurrence_hash ON occurrence(sha256);
  CREATE INDEX occurrence_stem ON occurrence(directory, stem);
  CREATE VIEW reference_file AS
    SELECT sha256, path, copies FROM (
      SELECT sha256, path, count(*) OVER (PARTITION BY sha256) AS copies,
        row_number() OVER (PARTITION BY sha256 ORDER BY preferred DESC, path) AS position
      FROM occurrence
    ) WHERE position = 1;
  CREATE VIEW live_photo_candidate AS
    SELECT photo.path AS photo_path, movie.path AS movie_path
    FROM occurrence AS photo JOIN occurrence AS movie
      ON photo.directory = movie.directory AND photo.stem = movie.stem
    WHERE photo.extension IN ('.jpg', '.jpeg', '.heic', '.heif') AND movie.extension = '.mov';
`;

async function* files(directory) {
  for await (const entry of await opendir(directory)) {
    const name = path.join(directory, entry.name);
    if (entry.isDirectory()) yield* files(name);
    else if (entry.isFile()) yield name;
  }
}

export async function fingerprint(file) {
  const handle = await open(file, 'r');
  try {
    const before = await handle.stat({ bigint: true });
    const hash = createHash('sha256');
    let bytes = 0;
    for await (const chunk of handle.createReadStream({ autoClose: false })) {
      hash.update(chunk);
      bytes += chunk.length;
    }
    const after = await handle.stat({ bigint: true });
    if (BigInt(bytes) !== before.size || before.size !== after.size || before.mtimeNs !== after.mtimeNs) {
      throw new Error(`Datei während des Lesens geändert: ${file}`);
    }
    return { hash: hash.digest('hex'), bytes };
  } finally {
    await handle.close();
  }
}

export async function inventory(source, database, prefer) {
  const root = await realpath(source);
  const dbPath = path.join(await realpath(path.dirname(path.resolve(database))), path.basename(database));
  const relative = path.relative(root, dbPath);
  if (!(relative === '..' || relative.startsWith('..' + path.sep) || path.isAbsolute(relative))) {
    throw new Error('Datenbank außerhalb des Quellordners anlegen.');
  }
  const existing = await lstat(dbPath).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  if (existing && (!existing.isFile() || existing.nlink > 1)) {
    throw new Error('Für die Datenbank eine reguläre, eigenständige Datei verwenden.');
  }
  if (prefer && (prefer.includes('/') || prefer.includes('\\') || ['.', '..'].includes(prefer))) {
    throw new Error('--prefer erwartet den Namen eines direkten Unterordners.');
  }
  const db = new DatabaseSync(dbPath);
  try {
    db.exec('PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000; BEGIN IMMEDIATE');
    const { application_id } = db.prepare('PRAGMA application_id').get();
    if (application_id === 0 && !db.prepare('SELECT 1 FROM sqlite_schema LIMIT 1').get()) {
      db.exec(schema);
      db.exec(`PRAGMA application_id=${appId}; PRAGMA user_version=1`);
      db.prepare('INSERT INTO settings VALUES (?)').run(root);
    } else {
      if (application_id !== appId || db.prepare('PRAGMA user_version').get().user_version !== 1) {
        throw new Error('Unbekannte Inventardatenbank.');
      }
      if (path.relative(db.prepare('SELECT source FROM settings').get().source, root) !== '') {
        throw new Error('Diese Datenbank gehört zu einem anderen Quellordner.');
      }
    }
    db.exec('DELETE FROM occurrence;');
    const addContent = db.prepare('INSERT INTO content VALUES (?, ?) ON CONFLICT(sha256) DO NOTHING');
    const addPath = db.prepare('INSERT INTO occurrence VALUES (?, ?, ?, ?, ?, ?)');
    for await (const file of files(root)) {
      const rel = path.relative(root, file).split(path.sep).join('/');
      const { dir, name, ext } = path.posix.parse(rel);
      const { hash, bytes } = await fingerprint(file);
      addContent.run(hash, bytes);
      addPath.run(rel, hash, Number(Boolean(prefer && rel.startsWith(prefer + '/'))), dir, name, ext.toLowerCase());
    }
    db.exec('DELETE FROM content WHERE NOT EXISTS (SELECT 1 FROM occurrence WHERE occurrence.sha256 = content.sha256)');
    const result = db.prepare(`
      SELECT (SELECT count(*) FROM occurrence) AS files, count(*) AS contents,
        coalesce(sum(copies - 1), 0) AS extra_copies,
        count(*) FILTER (WHERE copies > 1) AS duplicate_groups
      FROM reference_file
    `).get();
    db.exec('COMMIT');
    return result;
  } finally {
    db.close(); // SQLite rolls back any uncommitted transaction.
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  try {
    const { values } = parseArgs({ options: {
      source: { type: 'string' }, db: { type: 'string' }, prefer: { type: 'string' }
    } });
    if (!values.source || !values.db) throw new Error('Aufruf: node inventory.mjs --source ORDNER --db DATEI [--prefer UNTERORDNER]');
    console.log(JSON.stringify(await inventory(values.source, values.db, values.prefer), null, 2));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
