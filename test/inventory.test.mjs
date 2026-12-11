import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import { inventory } from '../inventory.mjs';

test('Inventur erhält Fundstellen, bevorzugte Referenz und getrennte Bestandteile', async t => {
  const tmp = await mkdtemp(path.join(tmpdir(), 'albummer-'));
  t.after(() => rm(tmp, { recursive: true, force: true }));
  const source = path.join(tmp, 'eingang');
  const dbPath = path.join(tmp, 'inventar.sqlite');
  for (const dir of ['kopien', 'originale']) {
    await mkdir(path.join(source, dir), { recursive: true });
    await writeFile(path.join(source, dir, 'beispiel.jpg'), 'bild');
  }
  await writeFile(path.join(source, 'originale', 'beispiel.MOV'), 'bewegung');
  await assert.rejects(inventory(source, path.join(source, 'inventar.sqlite')), /außerhalb/);
  for (let pass = 0; pass < 2; pass++) {
    const result = await inventory(source, dbPath, 'originale');
    assert.deepEqual({ ...result }, { files: 3, contents: 2, extra_copies: 1, duplicate_groups: 1 });
  }
  const db = new DatabaseSync(dbPath, { readOnly: true });
  try {
    assert.equal(db.prepare('SELECT path FROM reference_file WHERE copies=2').get().path, 'originale/beispiel.jpg');
    assert.equal(db.prepare('SELECT movie_path FROM live_photo_candidate').get().movie_path, 'originale/beispiel.MOV');
  } finally {
    db.close();
  }
  await assert.rejects(inventory(tmp, dbPath), /außerhalb/);
  await assert.rejects(inventory(path.join(source, 'kopien'), dbPath), /anderen Quellordner/);
  await writeFile(path.join(source, 'neu.jpg'), 'neues bild');
  const next = await inventory(source, dbPath, 'originale');
  assert.deepEqual({ ...next }, { files: 4, contents: 3, extra_copies: 1, duplicate_groups: 1 });
});
