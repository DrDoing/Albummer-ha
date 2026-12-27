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

  function updateCount() {
    el('count').textContent = photos.length + ' Bilder im Ordner · ' + selected.size + ' ausgewählt';
    el('save').disabled = busy || !selected.size || !el('coords').value.trim();
  }

  function draw() {
    const visible = photos.filter(p => !el('missing').checked || !p.gps);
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
      check.disabled = !!p.gps;
      check.checked = selected.has(p.path);
      check.onchange = () => {
        if (check.checked) selected.add(p.path);
        else selected.delete(p.path);
        updateCount();
      };
      tile.append(check, img, document.createTextNode(name(p.path)));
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
    el('coords').readOnly = source !== 'input';
    const ref = references[el('reference').selectedIndex];
    el('reference-preview').hidden = !ref;
    if (source === 'photo' && ref) el('reference-preview').src = preview(ref.path);
    el('coords').value = source === 'map' ? mapPoint : source === 'input' ? manualPoint : ref?.gps.join(', ') || '';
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
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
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
  el('source').onchange = () => { locationChanged(); if (el('source').value === 'photo') loadRefs(); };
  el('reference').onchange = locationChanged;
  el('ref-folder').onchange = loadRefs;
  el('folder').onchange = loadFolder;
  el('missing').onchange = () => { page = 0; draw(); };
  el('prev').onclick = () => { page--; draw(); };
  el('next').onclick = () => { page++; draw(); };
  el('all').onclick = () => { for (const p of photos) if (!p.gps) selected.add(p.path); draw(); };
  el('none').onclick = () => { selected.clear(); draw(); };
  el('save').onclick = async () => {
    busy = true;
    updateCount();
    const fields = {paths: [...selected], folder: el('folder').value, reference: el('reference').value,
      source: el('source').value, accuracy: el('accuracy').value, coordinates: el('coords').value};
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
      el('message').textContent = result.saved + ' Ortszuweisungen gespeichert · ' + result.skipped + ' übersprungen.';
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
      el('message').textContent = result.undone + ' Ortszuweisungen zurückgenommen.';
      el('undo').hidden = true;
      await loadFolder();
    } catch { el('message').textContent = 'Zurücknehmen fehlgeschlagen.'; }
    finally { el('undo').disabled = false; }
  };
  el('ref-folder').replaceChildren(...Array.from(el('folder').options, option => option.cloneNode(true)));
  loadFolder();
})();
