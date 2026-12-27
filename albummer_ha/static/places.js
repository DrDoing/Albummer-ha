(() => {
  const el = id => document.getElementById(id);
  const selected = new Set();
  let lastBatch;
  const perPage = 36;
  let photos = [], references = [], page = 0, busy = false;
  let map, marker, mapPoint = '', manualPoint = '';
  let folderRequest = 0, refRequest = 0;
  const preview = path => './preview?' + new URLSearchParams({path});
  const name = path => path.split('/').pop();
  const dateMode = () => el('mode').value === 'day';
  let history = [], suggestedDay = '', historyRequest = 0;
  const visiblePhotos = () => photos.filter(p =>
    (dateMode() || !el('missing').checked || !p.gps) &&
    (!el('date-filter').value || Boolean(p.day) === (el('date-filter').value === 'present')));

  function updateCount() {
    el('count').textContent = photos.length + (photos.length === 1 ? ' Bild' : ' Bilder') + ' im Ordner · ' + selected.size + ' ausgewählt';
    const value = dateMode() ? el('day').value : el('coords').value.trim();
    el('save-hint').textContent = !selected.size ? 'Bitte oben mindestens ein Bild anhaken.' :
      !value ? (dateMode() ? 'Bitte einen Kalendertag wählen.' : 'Bitte einen Ort auswählen.') : '';
    el('save').disabled = busy || !selected.size || !value;
  }

  function draw() {
    const visible = visiblePhotos();
    const pages = Math.max(1, Math.ceil(visible.length / perPage));
    page = Math.min(page, pages - 1);
    el('photos').replaceChildren();
    for (const p of visible.slice(page * perPage, (page + 1) * perPage)) {
      const tile = document.createElement('label');
      tile.className = 'tile';
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.alt = '';
      img.src = preview(p.path);
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.disabled = !dateMode() && !!p.gps;
      check.checked = selected.has(p.path);
      check.onchange = () => {
        if (check.checked) selected.add(p.path);
        else selected.delete(p.path);
        updateCount();
      };
      tile.append(check, img, document.createTextNode(name(p.path)));
      const day = document.createElement('small');
      day.textContent = p.day ? p.day.split('-').reverse().join('.') : 'Ohne Datum';
      tile.append(day);
      if (p.gps) tile.append(document.createTextNode('GPS vorhanden'));
      el('photos').append(tile);
    }
    el('page').textContent = visible.length ? 'Seite ' + (page + 1) + ' von ' + pages : 'Keine passenden Bilder';
    el('prev').disabled = page === 0;
    el('next').disabled = page + 1 >= pages;
    updateCount();
  }

  async function listing(folder) {
    const result = await fetch('./places-list?' + new URLSearchParams({folder}));
    if (!result.ok) throw new Error();
    return result.json();
  }

  function locationChanged() {
    const source = el('source').value;
    el('map-panel').hidden = source !== 'map';
    el('photo-panel').hidden = source !== 'photo';
    el('history-panel').hidden = source !== 'history';
    el('rename').hidden = source !== 'history';
    el('rename').disabled = !history[el('history').selectedIndex];
    el('coords').readOnly = source !== 'input';
    const ref = references[el('reference').selectedIndex];
    el('reference-preview').hidden = !ref;
    if (source === 'photo' && ref) el('reference-preview').src = preview(ref.path);
    const saved = history[el('history').selectedIndex];
    el('coords').value = source === 'map' ? mapPoint : source === 'input' ? manualPoint :
      source === 'history' ? saved?.coords.join(', ') || '' : ref?.gps.join(', ') || '';
    if (source === 'map' && map) map.invalidateSize();
    updateCount();
  }

  async function loadRefs() {
    const request = ++refRequest;
    references = [];
    el('reference').replaceChildren();
    locationChanged();
    if (el('source').value !== 'photo') return;
    try {
      const rows = await listing(el('ref-folder').value);
      if (request !== refRequest) return;
      references = rows.filter(p => p.gps);
      for (const p of references) el('reference').add(new Option(name(p.path), p.path));
      if (!references.length) el('reference').add(new Option('Kein Bild mit GPS in diesem Ordner', ''));
      locationChanged();
    } catch { if (request === refRequest) el('message').textContent = 'Referenzordner konnte nicht geladen werden.'; }
  }

  async function loadFolder() {
    const request = ++folderRequest;
    selected.clear();
    photos = [];
    page = 0;
    draw();
    const folder = el('folder').value;
    suggestedDay = '';
    for (const part of folder.split('/').reverse()) {
      if (!/^[0-9]{8}$/.test(part)) continue;
      const day = part.slice(0,4) + '-' + part.slice(4,6) + '-' + part.slice(6);
      const check = new Date(day + 'T12:00:00Z');
      if (Number.isFinite(check.getTime()) && check.toISOString().slice(0,10) === day) {
        suggestedDay = day;
        break;
      }
    }
    el('day').value = suggestedDay;
    el('folder-hint').textContent = suggestedDay ? 'Vorschlag aus dem Ordnernamen. Bitte vor dem Speichern prüfen.' : '';
    el('ref-folder').value = folder;
    loadRefs();
    try {
      const rows = await listing(folder);
      if (request !== folderRequest) return;
      photos = rows;
      draw();
    } catch { if (request === folderRequest) el('message').textContent = 'Bildordner konnte nicht geladen werden.'; }
  }

  el('open-map').onclick = () => {
    el('map').hidden = false;
    el('open-map').hidden = true;
    map = L.map('map').setView([51, 10], 5);
    L.tileLayer.wms('https://sgx.geodatenzentrum.de/wms_topplus_open', {
      layers: 'web', format: 'image/png', maxZoom: 19, referrerPolicy: 'no-referrer',
      attribution: 'Kartendarstellung: © <a href="https://www.bkg.bund.de">BKG</a> (' + new Date().getFullYear() +
        ') <a href="https://www.govdata.de/dl-de/by-2-0">dl-de/by-2-0</a> · <a href="https://sgx.geodatenzentrum.de/web_public/gdz/datenquellen/datenquellen_topplusopen.html">Datenquellen</a>'
    }).on('tileerror', () => { el('message').textContent = 'Kartenkachel nicht verfügbar. Referenzbild und Koordinateneingabe sind weiterhin möglich.'; }).addTo(map);
    map.on('click', event => {
      const point = event.latlng.wrap();
      mapPoint = point.lat.toFixed(6) + ', ' + point.lng.toFixed(6);
      if (marker) marker.setLatLng(event.latlng);
      else marker = L.circleMarker(event.latlng, {radius: 7, color: '#173a34', fillOpacity: 0.8}).addTo(map);
      locationChanged();
    });
  };
  el('coords').oninput = () => { manualPoint = el('coords').value; updateCount(); };
  async function loadHistory() {
    const request = ++historyRequest;
    const previous = el('history').value;
    try {
      const response = await fetch('./places-history');
      if (!response.ok) throw new Error();
      const rows = await response.json();
      if (request !== historyRequest || el('source').value !== 'history') return;
      history = rows;
      el('history').replaceChildren();
      for (const item of history) el('history').add(new Option(
        [item.title, item.locality, item.coords.join(', ')].filter(Boolean).join(' · '), item.coords.join(',')));
      if (!history.length) el('history').add(new Option('Noch keine gespeicherten Orte', ''));
      if (history.some(item => item.coords.join(',') === previous)) el('history').value = previous;
      el('history').onchange();
    } catch { el('message').textContent = 'Gespeicherte Orte konnten nicht geladen werden.'; }
  }
  el('history').onchange = () => {
    el('place-title').value = history[el('history').selectedIndex]?.title || '';
    locationChanged();
  };
  el('rename').onclick = async () => {
    try {
      const response = await fetch('./places-title', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Albummer-Token': el('places').dataset.token},
        body: JSON.stringify({coordinates: el('coords').value, title: el('place-title').value})});
      if (!response.ok) throw new Error();
      el('message').textContent = 'Ortstitel gespeichert.';
      await loadHistory();
    } catch { el('message').textContent = 'Ortstitel konnte nicht gespeichert werden.'; }
  };
  el('source').onchange = () => {
    el('place-title').value = '';
    locationChanged();
    if (el('source').value === 'photo') loadRefs();
    if (el('source').value === 'history') loadHistory();
  };
  el('reference').onchange = locationChanged;
  el('ref-folder').onchange = loadRefs;
  el('folder').onchange = loadFolder;
  function filterChanged() { selected.clear(); page = 0; draw(); }
  el('date-filter').onchange = el('missing').onchange = filterChanged;
  el('mode').onchange = () => {
    el('gps-filter').hidden = el('gps-editor').hidden = dateMode();
    el('date-editor').hidden = !dateMode();
    el('all').textContent = 'Alle passenden Bilder auswählen';
    el('save').textContent = dateMode() ? 'Datum für Auswahl speichern' : 'Ort für Auswahl speichern';
    filterChanged();
  };
  el('day').oninput = updateCount;
  el('prev').onclick = () => { page--; draw(); };
  el('next').onclick = () => { page++; draw(); };
  el('all').onclick = () => { for (const p of visiblePhotos()) if (dateMode() || !p.gps) selected.add(p.path); draw(); };
  el('none').onclick = () => { selected.clear(); draw(); };
  el('save').onclick = async () => {
    busy = true;
    updateCount();
    const fields = {paths: [...selected], folder: el('folder').value, reference: el('reference').value,
      field: el('mode').value, day: el('day').value, title: el('place-title').value,
      source: dateMode() ? (el('day').value === suggestedDay ? 'folder' : 'input') : el('source').value,
      accuracy: el('accuracy').value, coordinates: el('coords').value};
    try {
      const response = await fetch('./places-save', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Albummer-Token': el('places').dataset.token},
        body: JSON.stringify(fields)});
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (result.batch) {
        lastBatch = result.batch;
        el('undo').hidden = false;
      }
      const label = fields.field === 'day' ? ' Datumszuweisungen' : ' Ortszuweisungen';
      el('message').textContent = result.saved + label + ' gespeichert · ' + result.skipped + ' übersprungen.';
      if (el('folder').value === fields.folder) await loadFolder();
    } catch { el('message').textContent = 'Speichern fehlgeschlagen. Bitte Auswahl und Koordinaten prüfen.'; }
    finally { busy = false; updateCount(); }
  };
  el('undo').onclick = async () => {
    el('undo').disabled = true;
    try {
      const response = await fetch('./places-undo', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Albummer-Token': el('places').dataset.token},
        body: JSON.stringify({batch: lastBatch})});
      if (!response.ok) throw new Error();
      const result = await response.json();
      el('message').textContent = result.undone + ' Zuweisungen zurückgenommen.';
      el('undo').hidden = true;
      await loadFolder();
    } catch { el('message').textContent = 'Zurücknehmen fehlgeschlagen.'; }
    finally { el('undo').disabled = false; }
  };
  el('ref-folder').replaceChildren(...Array.from(el('folder').options, option => option.cloneNode(true)));
  loadFolder();
})();
