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
  const syncMode = () => el('mode').value === 'sync';
  const gpsMode = () => el('mode').value === 'gps';
  let pendingRequest = 0, reviewed = [];
  function eligible(p) {
    if (syncMode()) {
      const field = el('sync-field').value;
      return (field !== 'day' && p.gpsEdit) || (field !== 'gps' && p.dayEdit);
    }
    return dateMode() || !p.gps;
  }
  let history = [], suggestedDay = '', historyRequest = 0;
  const visiblePhotos = () => photos.filter(p =>
    (!syncMode() || eligible(p)) && (!gpsMode() || !el('missing').checked || !p.gps) &&
    (!el('date-filter').value || Boolean(p.day) === (el('date-filter').value === 'present')));

  function updateCount() {
    el('preview-sync').disabled = busy || !selected.size;
    if (!busy && (reviewed.length || el('changes').childElementCount)) {
      reviewed = [];
      el('changes').replaceChildren();
      el('apply-sync').hidden = true;
    }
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
    const currentPage = visible.slice(page * perPage, (page + 1) * perPage);
    el('select-page').disabled = !currentPage.some(eligible);
    el('select-page').onclick = () => selectPhotos(currentPage);
    for (const p of currentPage) {
      const tile = document.createElement('label');
      tile.className = 'tile';
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.alt = '';
      img.src = preview(p.path);
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.disabled = !eligible(p);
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

  async function refreshFolders() {
    const request = ++pendingRequest;
    const filter = el('pending').value;
    let pending = {};
    if (filter) {
      try {
        const response = await fetch('./places-pending');
        if (!response.ok) throw new Error();
        pending = await response.json();
      } catch {
        el('message').textContent = 'Ordnerfilter konnte nicht geladen werden.';
        return;
      }
    }
    if (request !== pendingRequest) return;
    const folder = el('folder');
    const previous = folder.value;
    const options = Array.from(el('ref-folder').options).filter(option => {
      const flags = pending[option.value] || [];
      return !filter || (filter === 'any' ? flags.length : flags.includes(filter));
    });
    folder.replaceChildren(...options.map(option => option.cloneNode(true)));
    if (options.some(option => option.value === previous)) folder.value = previous;
    folder.disabled = !options.length;
    await loadFolder();
  }
  el('pending').onchange = refreshFolders;

  async function loadFolder() {
    const request = ++folderRequest;
    selected.clear();
    photos = [];
    page = 0;
    draw();
    if (el('folder').disabled) {
      el('count').textContent = 'Keine Ordner mit diesen offenen Aufgaben.';
      return;
    }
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

  let points;
  function mark(point, title = '') {
    mapPoint = point.lat.toFixed(6) + ', ' + point.lng.toFixed(6);
    el('place-title').value = title;
    if (marker) marker.setLatLng(point);
    else marker = L.circleMarker(point, {radius: 8, color: '#b44120', fillOpacity: 0.9}).addTo(map);
    marker.bringToFront();
    locationChanged();
  }
  async function showPoints() {
    if (!map) return;
    points.clearLayers();
    if (!el('show-points').checked) return;
    try {
      const response = await fetch('./places-history');
      if (!response.ok) throw new Error();
      const items = await response.json();
      if (!el('show-points').checked) return;
      points.clearLayers();
      for (const item of items) {
        const text = document.createElement('span');
        text.textContent = [item.title, item.locality].filter(Boolean).join(' · ');
        L.circleMarker(item.coords, {radius: 6, color: '#175548', fillOpacity: 0.8, bubblingMouseEvents: false})
          .bindTooltip(text).on('click', () => mark(L.latLng(item.coords), item.title)).addTo(points);
      }
    } catch { el('search-status').textContent = 'Gespeicherte Orte konnten nicht geladen werden.'; }
  }
  el('show-points').onchange = showPoints;
  el('open-map').onclick = () => {
    el('map').hidden = false;
    el('open-map').hidden = true;
    map = L.map('map').setView([51, 10], 5);
    points = L.layerGroup().addTo(map);
    showPoints();
    L.tileLayer.wms('https://sgx.geodatenzentrum.de/wms_topplus_open', {
      layers: 'web', format: 'image/png', maxZoom: 19, referrerPolicy: 'no-referrer',
      attribution: 'Kartendarstellung: © <a href="https://www.bkg.bund.de">BKG</a> (' + new Date().getFullYear() +
        ') <a href="https://www.govdata.de/dl-de/by-2-0">dl-de/by-2-0</a> · <a href="https://sgx.geodatenzentrum.de/web_public/gdz/datenquellen/datenquellen_topplusopen.html">Datenquellen</a>'
    }).on('tileerror', () => { el('message').textContent = 'Kartenkachel nicht verfügbar. Referenzbild und Koordinateneingabe sind weiterhin möglich.'; }).addTo(map);
    map.on('click', event => mark(event.latlng.wrap()));
  };
  el('matches').onchange = () => {
    const [lon, lat] = JSON.parse(el('matches').value);
    const point = L.latLng(lat, lon);
    if (!map) el('open-map').click();
    map.setView(point, 16);
    mark(point);
  };
  el('address-form').onsubmit = async event => {
    event.preventDefault();
    const query = el('address').value.trim();
    if (!query || el('search-address').disabled) return;
    const matches = el('matches');
    matches.hidden = true;
    matches.replaceChildren();
    el('search-address').disabled = true;
    mapPoint = '';
    if (marker) {
      marker.remove();
      marker = null;
    }
    locationChanged();
    el('search-status').textContent = 'Adresse wird gesucht …';
    try {
      const params = new URLSearchParams({q: query, limit: 6, lang: 'de'});
      const response = await fetch('https://photon.komoot.io/api/?' + params,
        {referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(12000)});
      if (!response.ok) throw new Error();
      for (const item of (await response.json()).features) {
        const p = item.properties;
        const label = [...new Set([p.name, p.street, p.housenumber, p.postcode, p.city, p.country].filter(Boolean))].join(' ');
        matches.add(new Option(label, JSON.stringify(item.geometry.coordinates)));
      }
      matches.hidden = !matches.length;
      el('search-status').textContent = matches.length ? 'Bitte Treffer und Kartenpunkt prüfen.' : 'Keine Treffer.';
      if (matches.length) matches.onchange();
    } catch { el('search-status').textContent = 'Adresssuche nicht erreichbar. Bitte direkt auf der Karte wählen.'; }
    finally { el('search-address').disabled = false; }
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
      showPoints();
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
    el('gps-filter').hidden = el('gps-editor').hidden = !gpsMode();
    el('sync-editor').hidden = !syncMode();
    el('save').hidden = el('save-hint').hidden = syncMode();
    el('pending').disabled = syncMode();
    if (syncMode() && el('pending').value) {
      el('pending').value = '';
      refreshFolders();
    }
    if (gpsMode() && map) map.invalidateSize();
    el('date-editor').hidden = !dateMode();
    if (syncMode()) el('date-filter').value = '';
    el('all').textContent = 'Alle passenden Bilder auswählen';
    el('save').textContent = dateMode() ? 'Datum für Auswahl speichern' : 'Ort für Auswahl speichern';
    filterChanged();
  };
  el('day').oninput = updateCount;
  el('prev').onclick = () => { page--; draw(); };
  el('next').onclick = () => { page++; draw(); };
  function selectPhotos(items) {
    for (const photo of items) {
      if (eligible(photo)) selected.add(photo.path);
    }
    draw();
  }
  el('all').onclick = () => selectPhotos(visiblePhotos());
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
      if (el('folder').value === fields.folder) await refreshFolders();
      showPoints();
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
      await refreshFolders();
      showPoints();
    } catch { el('message').textContent = 'Zurücknehmen fehlgeschlagen.'; }
    finally { el('undo').disabled = false; }
  };
  el('zone').oninput = updateCount;
  el('sync-field').onchange = () => {
    el('zone-row').hidden = el('sync-field').value === 'gps';
    filterChanged();
  };
  async function sync(apply) {
    if (busy) return;
    const jobs = apply ? reviewed : [...selected].map(path => ({
      path, field: el('sync-field').value, zone: el('zone').value.trim()
    }));
    if (apply && !confirm('Änderungen für ' + jobs.length + ' Bilder in Immich speichern?')) return;
    reviewed = [];
    busy = true;
    el('changes').replaceChildren();
    el('apply-sync').hidden = true;
    const controls = Array.from(el('places').querySelectorAll('button,input,select')).filter(c => !c.disabled);
    for (const control of controls) control.disabled = true;
    try {
      for (const job of jobs) {
        const line = document.createElement('p');
        line.textContent = name(job.path) + ' · ';
        el('changes').append(line);
        const response = await fetch(apply ? './immich-apply' : './immich-preview', {
          method: 'POST', headers: {'Content-Type': 'application/json', 'X-Albummer-Token': el('places').dataset.token},
          body: JSON.stringify(job)});
        const result = await response.json();
        line.textContent += result.message;
        if (!response.ok) {
          line.textContent += ' Vorgang angehalten.';
          break;
        }
        if (result.signature) {
          if (reviewed.some(item => item.signature === result.signature)) {
            line.textContent += ' · Gleiches Archivbild, wird einmal übernommen.';
          } else {
            reviewed.push({...job, signature: result.signature});
          }
        }
      }
      el('apply-sync').hidden = !reviewed.length;
    } catch { el('message').textContent = 'Übertragung unterbrochen. Bitte erneut prüfen.'; }
    finally {
      busy = false;
      for (const control of controls) control.disabled = false;
    }
  }
  el('preview-sync').onclick = () => sync(false);
  el('apply-sync').onclick = () => sync(true);
  el('ref-folder').replaceChildren(...Array.from(el('folder').options, option => option.cloneNode(true)));
  loadFolder();
})();
