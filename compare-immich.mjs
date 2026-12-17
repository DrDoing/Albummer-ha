import { execFile } from 'node:child_process';
import { X509Certificate } from 'node:crypto';
import { access } from 'node:fs/promises';
import { request } from 'node:https';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { fingerprint } from './inventory.mjs';

const execute = promisify(execFile);

function search(server, folder, page) {
  const key = process.env.IMMICH_API_KEY?.trim();
  if (!key) throw new Error('IMMICH_API_KEY fehlt.');
  const url = new URL('/api/search/metadata', server);
  if (url.protocol !== 'https:') throw new Error('HTTPS erforderlich.');
  const options = { method: 'POST', headers: { 'x-api-key': key, 'Content-Type': 'application/json' } };
  const pem = process.env.ALBUMMER_CERT_PEM;
  if (pem) {
    const pinned = new X509Certificate(pem);
    options.ca = pem;
    options.checkServerIdentity = (_, cert) => {
      if (!pinned.raw.equals(cert.raw)) return new Error('Abweichendes Serverzertifikat.');
    };
  }
  return new Promise((resolve, reject) => {
    const req = request(url, options, response => {
      let body = '';
      response.setEncoding('utf8');
      response.on('data', chunk => { body += chunk; });
      response.on('error', reject);
      response.on('end', () => {
        if (response.statusCode !== 200) return reject(new Error('Immich HTTP ' + response.statusCode));
        try {
          resolve(JSON.parse(body).assets);
        } catch (error) {
          reject(error);
        }
      });
    });
    req.setTimeout(15000, () => req.destroy(new Error('Zeitüberschreitung bei Immich.')));
    req.on('error', reject);
    req.end(JSON.stringify({ originalPath: folder + '/', withExif: true, size: 100, page }));
  });
}

async function loadAssets(server, folder) {
  const assets = new Map();
  let page = 1;
  while (true) {
    const { items, nextPage } = await search(server, folder, page);
    for (const asset of items) {
      if (path.posix.dirname(asset.originalPath) !== folder) continue;
      const name = path.posix.basename(asset.originalPath);
      if (assets.has(name)) throw new Error('Mehrdeutiger Immich-Pfad: ' + name);
      assets.set(name, asset);
    }
    if (!nextPage) return assets;
    if (!(Number(nextPage) > page)) throw new Error('Ungültige Seitennummer.');
    page = Number(nextPage);
  }
}

function isoDate(raw) {
  if (!raw) return null;
  const match = /^(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?$/.exec(raw);
  if (!match) throw new Error('Unbekanntes Datumsformat: ' + raw);
  return `${match[1]}-${match[2]}-${match[3]}T${match[4]}${match[5] ?? ''}`;
}

export function compareMetadata(tags, asset) {
  const sourceTag = ['ExifIFD:DateTimeOriginal', 'Keys:CreationDate'].find(tag => tags[tag]);
  const date = sourceTag ? isoDate(tags[sourceTag]) : null;
  const offset = date?.slice(19) || tags['ExifIFD:OffsetTimeOriginal'] || null;
  const local = date?.slice(0, 19) ?? null;
  const modified = isoDate(tags['System:FileModifyDate']);
  const exif = asset?.exifInfo;
  const latitude = tags['Composite:GPSLatitude'] ?? null;
  const longitude = tags['Composite:GPSLongitude'] ?? null;
  const result = {
    sourceTag: sourceTag ?? null, local, offset, modified, latitude, longitude,
    immichLocal: asset?.localDateTime?.slice(0, 19) ?? null,
    immichTime: exif?.dateTimeOriginal ?? null, zone: exif?.timeZone ?? null,
    immichLat: exif?.latitude ?? null, immichLon: exif?.longitude ?? null,
    timeStatus: 'missing_asset', gpsStatus: 'missing_asset',
  };
  if (!asset) return result;
  if (!exif) throw new Error('Immich liefert keine EXIF-Daten für ' + asset.originalPath);
  if (!local) {
    const modifiedTime = Date.parse(modified);
    result.timeStatus = Math.floor(modifiedTime / 1000) === Math.floor(Date.parse(result.immichTime) / 1000)
      ? 'matches_mtime' : 'no_capture_date';
  } else if (local !== result.immichLocal) {
    result.timeStatus = 'local_mismatch';
  } else if (!offset) {
    result.timeStatus = 'local_only';
  } else {
    result.timeStatus = Math.floor(Date.parse(local + offset) / 1000) === Math.floor(Date.parse(result.immichTime) / 1000)
      ? 'match' : 'instant_mismatch';
  }
  const coords = [latitude, longitude, result.immichLat, result.immichLon];
  if (coords.every(value => value === null)) result.gpsStatus = 'absent';
  else if (coords.every(Number.isFinite) && Math.abs(latitude - result.immichLat) <= 0.00001
    && Math.abs(longitude - result.immichLon) <= 0.00001) result.gpsStatus = 'match';
  else result.gpsStatus = 'mismatch';
  return result;
}

async function compare({ db: filename, directory, folder, server, exiftool = 'exiftool' }) {
  if (!filename || !directory || !folder?.startsWith('/') || !server) {
    throw new Error('Erforderlich: --db DATEI --directory UNTERORDNER --folder IMMICH-PFAD --server HTTPS-URL');
  }
  await access(filename);
  const db = new DatabaseSync(filename);
  try {
    db.exec('PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000; BEGIN IMMEDIATE');
    if (db.prepare('PRAGMA application_id').get().application_id !== 0x414c424d) {
      throw new Error('Albummer-Inventar erforderlich.');
    }
    const { source } = db.prepare('SELECT source FROM settings').get();
    const files = db.prepare(`SELECT path,sha256 FROM occurrence WHERE directory=?
      AND extension IN ('.jpg','.jpeg','.heic','.heif','.mov') ORDER BY path`).all(directory);
    if (!files.length) throw new Error('Keine Testmedien im Inventar.');
    const pairs = db.prepare('SELECT * FROM live_photo').all();
    const assets = await loadAssets(server, folder);
    if (!assets.size) throw new Error('Keine Medien am angegebenen Immich-Pfad.');
    db.exec(`CREATE TABLE IF NOT EXISTS metadata_check (
      path TEXT PRIMARY KEY, sha256 TEXT NOT NULL REFERENCES content ON DELETE CASCADE,
      original_path TEXT, asset_id TEXT, visibility TEXT, video_id TEXT, pair_status TEXT,
      source_tag TEXT, capture_local TEXT, utc_offset TEXT, modified TEXT, latitude REAL, longitude REAL,
      immich_local TEXT, immich_time TEXT, time_zone TEXT, immich_lat REAL, immich_lon REAL,
      time_status TEXT NOT NULL, gps_status TEXT NOT NULL, checked_at TEXT DEFAULT CURRENT_TIMESTAMP
    ) STRICT;`);
    db.prepare(`DELETE FROM metadata_check
      WHERE path IN (SELECT path FROM occurrence WHERE directory=?)
         OR NOT EXISTS (SELECT 1 FROM occurrence o
                        WHERE o.path=metadata_check.path AND o.sha256=metadata_check.sha256)`).run(directory);
    const insert = db.prepare(`INSERT INTO metadata_check
      (path,sha256,original_path,asset_id,visibility,video_id,pair_status,
       source_tag,capture_local,utc_offset,modified,latitude,longitude,
       immich_local,immich_time,time_zone,immich_lat,immich_lon,time_status,gps_status)
      VALUES (?,?,?,?,?,?,?, ?,?,?,?,?,?, ?,?,?,?,?,?,?)`);
    const summary = { media: files.length, immich: assets.size, time: {}, gps: {}, pairs: {} };
    function count(group, status) {
      group[status] = (group[status] ?? 0) + 1;
    }
    const toolEnv = { ...process.env };
    delete toolEnv.IMMICH_API_KEY;
    for (const file of files) {
      const localFile = path.join(source, file.path);
      const { stdout } = await execute(exiftool, ['-j', '-G1', '-n', '-DateTimeOriginal',
        '-OffsetTimeOriginal', '-CreationDate', '-GPSLatitude', '-GPSLongitude', '-FileModifyDate',
        localFile], { windowsHide: true, env: toolEnv });
      const [tags] = JSON.parse(stdout);
      const { hash, bytes } = await fingerprint(localFile);
      if (hash !== file.sha256) throw new Error('Geänderte Quelle: ' + file.path);
      const asset = assets.get(path.posix.basename(file.path));
      if (asset && (asset.isOffline || asset.exifInfo?.fileSizeInByte !== bytes)) {
        throw new Error('Immich-Datei prüfen: ' + file.path);
      }
      const data = compareMetadata(tags, asset);
      const pair = pairs.find(p => p.photo_sha256 === hash);
      let pairStatus = null;
      if (pair) {
        const movie = files.find(item => item.sha256 === pair.movie_sha256);
        const video = movie && assets.get(path.posix.basename(movie.path));
        pairStatus = video && asset?.livePhotoVideoId === video.id ? 'match' : 'mismatch';
      } else if (asset?.livePhotoVideoId) pairStatus = 'unexpected';
      if (pairStatus) count(summary.pairs, pairStatus);
      count(summary.time, data.timeStatus);
      count(summary.gps, data.gpsStatus);
      insert.run(file.path, hash, asset?.originalPath ?? null, asset?.id ?? null,
        asset?.visibility ?? null, asset?.livePhotoVideoId ?? null, pairStatus,
        data.sourceTag, data.local, data.offset, data.modified, data.latitude, data.longitude,
        data.immichLocal, data.immichTime, data.zone, data.immichLat, data.immichLon, data.timeStatus, data.gpsStatus);
    }
    db.exec('COMMIT');
    return summary;
  } finally {
    db.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  try {
    const { values } = parseArgs({ options: {
      db: { type: 'string' }, directory: { type: 'string' }, folder: { type: 'string' },
      server: { type: 'string' }, exiftool: { type: 'string' },
    } });
    console.log(JSON.stringify(await compare(values), null, 2));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
