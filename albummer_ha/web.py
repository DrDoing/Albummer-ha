"""Local read-only browser for an Albummer-ha analysis snapshot."""
import argparse
import http.client
import json
import secrets
import subprocess
from collections import defaultdict
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit
try:
    from .immich_sync import transfer, SyncError
    from .places import Places
    from .review_store import DecisionStore, proposal_key
    from .previews import preview
    from .copy_plan import render as render_plan
except ImportError:
    from immich_sync import transfer, SyncError
    from places import Places
    from review_store import DecisionStore, proposal_key
    from previews import preview
    from copy_plan import render as render_plan


def number(value):
    return f'{value:,}'.replace(',', '.')


def gib(value):
    return f'{value / 2**30:.1f}'.replace('.', ',') + ' GiB'


def load(path, immutable=False):
    uri = path.resolve(strict=True).as_uri() + '?mode=ro'
    if immutable:
        uri += '&immutable=1'
    db = sqlite3.connect(uri, uri=True)
    try:
        db.execute('BEGIN')
        files, total = db.execute('SELECT count(*),sum(size) FROM files').fetchone()
        media, dates, gps = db.execute('SELECT count(*),count(captured),count(latitude) FROM media').fetchone()
        kinds = db.execute('SELECT kind,count(*) FROM media GROUP BY kind').fetchall()
        groups = defaultdict(list)
        sizes = {}
        refs = set()
        for digest, size, name, reference in db.execute('''SELECT f.sha256,f.size,f.path,m.reference
            FROM files f LEFT JOIN media_paths m USING(path)
            WHERE f.sha256 IS NOT NULL AND f.size>0 ORDER BY f.path'''):
            groups[digest].append(name)
            sizes[digest] = size
            if reference:
                refs.add(reference)
        rows = [(sizes[key]*(len(names)-1), key, names) for key,names in groups.items() if len(names)>1]
        rows.sort(reverse=True)
        extra = sum(len(names)-1 for _,_,names in rows)
        saved = sum(row[0] for row in rows)
        return (files,total,media,dates,gps,kinds,extra,saved),rows,refs
    finally:
        db.close()


def overview(stats, groups):
    files,total,media,dates,gps,kinds,extra,saved = stats
    cards = ''.join(f'<article><small>{label}</small><strong>{value}</strong><span>{detail}</span></article>'
                    for label,value,detail in [('Archivumfang',gib(total),number(files)+' Dateien'),
                    ('Medieninhalte',number(media),'nach Abzug gleicher Inhalte'),
                    ('Zusätzliche Kopien',number(extra),number(len(groups))+' Dublettengruppen'),
                    ('Einsparpotenzial',gib(saved),'bei einer Datei je Inhalt')])
    bars = ''.join(f'<div class="metric"><label>{label}<b>{number(n)} · {n/max(media,1):.1%}</b></label><meter min="0" max="{max(media,1)}" value="{n}"></meter></div>'.replace('%',' %')
                   for label,n in [('Aufnahmezeit vorhanden',dates),('GPS vorhanden',gps)])
    split = ' · '.join(number(n)+(' Fotos' if kind=='foto' else ' Videos') for kind,n in kinds)
    return f'<h1>Archivübersicht</h1><section class="cards">{cards}</section><section class="panels"><article><h2>Metadaten</h2><p>{split}</p>{bars}<p><a href="./review">Metadaten-Prüfliste öffnen →</a></p></article><article><h2>Größte Dublettengruppen</h2>'+''.join(
        f'<a class="row" href="./duplicates?q={digest}"><span>{escape(Path(names[0]).name)}</span><b>{gib(saved_bytes)}</b></a>'
        for saved_bytes,digest,names in groups[:5])+'<p><a href="./duplicates">Alle Gruppen ansehen →</a></p></article></section>'


def duplicates(groups, refs, params):
    query = params.get('q',[''])[0].strip()
    term = query.casefold()
    sort = params.get('sort',['bytes'])[0]
    rows = [r for r in groups if not term or term in r[1] or any(term in n.casefold() for n in r[2])]
    if sort=='copies':
        rows.sort(key=lambda r:len(r[2]),reverse=True)
    pages = max(1,(len(rows)+24)//25)
    raw = params.get('page',['1'])[0]
    page = min(pages,max(1,int(raw))) if raw.isascii() and raw.isdigit() and len(raw)<8 else 1
    html = f'''<h1>Duplikatprüfung</h1><p>Bytegleiche Dateien mit identischer Größe und SHA-256-Prüfsumme. Leere Dateien sind ausgenommen.</p>
    <form><input aria-label="Suche" name="q" placeholder="Dateiname, Ordner oder SHA-256 suchen" value="{escape(query,quote=True)}">
    <select aria-label="Sortierung" name="sort"><option value="bytes">Größtes Einsparpotenzial</option>
    <option value="copies" {'selected' if sort=='copies' else ''}>Meiste Fundstellen</option></select><button>Suchen</button></form>
    <p>{number(len(rows))} Gruppen · Seite {page} von {number(pages)}</p>'''
    for saved,digest,names in rows[(page-1)*25:page*25]:
        ref = next((name for name in names if name in refs),None)
        size = saved//(len(names)-1)
        html += f'<details><summary><b>{escape(Path(ref or names[0]).name)}</b><span>{len(names)} Fundstellen · {number(saved)} Byte zusätzlich</span></summary><p>{number(size)} Byte pro Datei · SHA-256 <code>{digest}</code></p><ul>'
        for name in names:
            html += '<li>'+escape(name)+(' <em>Archivreferenz</em>' if name==ref else '')+'</li>'
        html += '</ul></details>'
    if not rows:
        html += '<p>Keine passenden Gruppen gefunden.</p>'
    for n,label in [(page-1,'← Zurück'),(page+1,'Weiter →')]:
        if 1<=n<=pages:
            html += '<a class="pager" href="?'+escape(urlencode(dict(q=query,sort=sort,page=n)))+'">'+label+'</a>'
    return html


FIELDS = {'time': 'Aufnahmezeit', 'day': 'Möglicher Aufnahmetag', 'gps': 'GPS-Position',
          'offset_seconds': 'Zeitzonenversatz', 'interval': 'Möglicher Zeitraum'}
METHODS = {'iphone': 'iPhone-Export', 'live_photo': 'Live Photo', 'filename': 'Dateiname',
           'folder': 'Ordnername', 'neighbours': 'Nachbaraufnahmen',
           'iphone_neighbours': 'iPhone-Nachbaraufnahmen', 'sequence': 'Aufnahmeserie'}
CONFIDENCE = {'high': 'Hoch', 'review': 'Prüfung erforderlich'}
FLAGS = {'live_offset_conflict': 'Live Photo: abweichender Zeitzonenversatz',
         'live_time_conflict': 'Live Photo: abweichende Aufnahmezeit',
         'live_ambiguous': 'Live Photo: mehrdeutige Zuordnung',
         'live_unpaired': 'Live Photo: Partner fehlt', 'iphone_dimensions': 'iPhone: abweichende Bildmaße',
         'iphone_time_conflict': 'iPhone: abweichende Zeit', 'iphone_gps_conflict': 'iPhone: abweichendes GPS',
         'invalid_time': 'Auffälliges Datum', 'invalid_gps': 'Ungültiges GPS',
         'media_type_conflict': 'Dateiendung widerspricht Medientyp'}


def load_review(path, immutable=False):
    uri = path.resolve(strict=True).as_uri() + '?mode=ro'
    if immutable:
        uri += '&immutable=1'
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    try:
        proposals = defaultdict(list)
        for row in db.execute('SELECT * FROM simulation ORDER BY field,method'):
            proposals[row['path']].append(dict(row))
        rows = [dict(row) for row in db.execute('''SELECT path,kind,copies,camera,captured,date_source,
            latitude,longitude,screenshot,partner,flags,
            coalesce(sha256, media.path || ':' || size || ':' || mtime) AS content_key FROM media JOIN files USING(path)
            WHERE captured IS NULL OR latitude IS NULL OR coalesce(flags,'')<>''
              OR path IN (SELECT path FROM simulation) ORDER BY path''')]
        for row in rows:
            row['proposals'] = proposals[row['path']]
        return rows
    finally:
        db.close()


def load_preview_paths(path, immutable):
    uri = path.resolve(strict=True).as_uri() + '?mode=ro' + ('&immutable=1' if immutable else '')
    with closing(sqlite3.connect(uri, uri=True)) as db:
        paths = {r[0] for r in db.execute('SELECT path FROM media_paths')}
        iphone = {uuid: name for uuid,name in db.execute('SELECT iphone_uuid,path FROM media WHERE iphone_uuid IS NOT NULL')}
        source = db.execute('SELECT source FROM settings WHERE id=1').fetchone()[0]
    return paths, iphone, Path(source)


def available_proposals(row):
    proposals = list(row['proposals'])
    fields = {p['field'] for p in proposals}
    for field,missing in [('time',row['captured'] is None),('gps',row['latitude'] is None or row['longitude'] is None)]:
        if missing and (field=='gps' or field not in fields) and (field!='time' or not fields.intersection({'day','interval'})):
            proposals.append(dict(field=field,value='null',method='manual',confidence='review',evidence='[]'))
    return proposals


def correction_input(p, saved=None):
    if saved and saved[0]=='corrected':
        p = dict(p,value=saved[1])
    if p['value']=='null':
        return ''
    return proposal_value(p)


def preview_card(name, caption):
    link = './preview?' + urlencode({'path':name})
    return f'<figure><img loading="lazy" src="{escape(link,quote=True)}" alt="Vorschau nicht verfügbar"><figcaption>{escape(caption)}<br>{escape(name)}</figcaption></figure>'


def review_detail(row, server):
    decisions = server.decisions.latest()
    html = f'<p><a href="./review">← Zur Prüfliste</a></p><h1>{escape(Path(row["path"]).name)}</h1><p class="filepath">{escape(row["path"])}</p>'
    gps = 'Fehlt' if row['latitude'] is None or row['longitude'] is None else f"{row['latitude']:.6f}, {row['longitude']:.6f}"
    html += f'<div class="review-values"><div>Aufnahmezeit<b>{escape(row["captured"] or "Fehlt")}</b></div><div>GPS<b>{gps}</b></div><div>Kamera<b>{escape(row["camera"] or "Unbekannt")}</b></div></div>'
    references = []
    if row['partner']:
        references.append(row['partner'])
    for p in row['proposals']:
        for value in json.loads(p['evidence']):
            reference = value if value in server.preview_paths else server.iphone_paths.get(value)
            if reference and reference != row['path'] and reference not in references:
                references.append(reference)
    html += '<section class="preview-grid">'+preview_card(row['path'],'Aufnahme')
    html += ''.join(preview_card(ref,'Referenzaufnahme') for ref in references)+'</section>'
    for p in available_proposals(row):
        key = proposal_key(p)
        saved = decisions.get((row['content_key'],p['field'],key))
        value = 'Manuelle Eingabe' if p['method']=='manual' else proposal_value(p)
        html += f'<article class="decision"><h2>{escape(FIELDS[p["field"]])}</h2><p><b>{escape(value)}</b> · {escape(METHODS.get(p["method"],"Manuell"))} · {escape(CONFIDENCE[p["confidence"]])}</p>'
        evidence = json.loads(p['evidence'])
        if evidence:
            html += '<p class="filepath">Referenzen · '+escape(' · '.join(map(str,evidence)))+'</p>'
        if saved:
            label = {'accepted':'Bestätigt','rejected':'Abgelehnt','corrected':'Korrigiert'}[saved[0]]
            corrected = (' · '+escape(proposal_value(dict(p,value=saved[1])))) if saved[1] else ''
            html += f'<p class="saved">{label}{corrected} · {escape(saved[2])}</p>'
        html += f'''<form method="post" action="./decision">
        <input type="hidden" name="token" value="{server.csrf_token}">
        <input type="hidden" name="path" value="{escape(row['path'],quote=True)}">
        <input type="hidden" name="key" value="{key}">
        <input aria-label="Korrigierter Wert" name="correction" value="{escape(correction_input(p,saved),quote=True)}" placeholder="Korrigierter Wert">
        <button name="action" value="corrected">Korrektur speichern</button>'''
        if p['method']!='manual':
            html += '<button name="action" value="accepted">Bestätigen</button><button class="reject" name="action" value="rejected">Ablehnen</button>'
        html += '</form></article>'
    return html


def proposal_value(proposal):
    value = json.loads(proposal['value'])
    if proposal['field'] == 'gps':
        return f'{value[0]:.6f}, {value[1]:.6f}'
    if proposal['field'] == 'offset_seconds':
        sign = '+' if value >= 0 else '-'
        hours, remainder = divmod(abs(value), 3600)
        minutes = remainder // 60
        return f'UTC{sign}{hours:02d}:{minutes:02d}'
    if isinstance(value, list):
        return ' bis '.join(map(str, value))
    return str(value)


def matches_review(row, category):
    if category == 'time':
        return row['captured'] is None
    if category == 'gps':
        return row['latitude'] is None or row['longitude'] is None
    if category == 'proposals':
        return bool(row['proposals'])
    if category == 'conflicts':
        return bool(row['flags'])
    return True


def select_options(options, selected):
    return ''.join(f'<option value="{escape(key)}" {"selected" if key==selected else ""}>{escape(label)}</option>'
                   for key, label in options.items())


def review(rows, params, decisions=None):
    categories = {'all': 'Alle Prüffälle', 'time': 'Aufnahmezeit fehlt', 'gps': 'GPS fehlt',
                  'proposals': 'Mit Vorschlag', 'conflicts': 'Auffälligkeiten'}
    query = params.get('q', [''])[0].strip()
    category = params.get('category', ['all'])[0]
    method = params.get('method', [''])[0]
    confidence = params.get('confidence', [''])[0]
    include_screenshots = params.get('screenshots', [''])[0] == '1'
    decision_filter = params.get('decision',[''])[0]
    decisions = decisions or {}
    eligible = [r for r in rows if include_screenshots or not r['screenshot']]
    filtered = [r for r in eligible if matches_review(r, category) and query.casefold() in r['path'].casefold()
                and (not method and not confidence or any(
                    (not method or p['method']==method) and (not confidence or p['confidence']==confidence)
                    for p in r['proposals']))]
    def statuses(row):
        return [decisions.get((row['content_key'],p['field'],proposal_key(p))) for p in available_proposals(row)]
    if decision_filter:
        filtered = [r for r in filtered if (any(s is None for s in statuses(r)) if decision_filter=='open'
                    else any(s and s[0]==decision_filter for s in statuses(r)))]
    pages = max(1, (len(filtered)+24)//25)
    raw = params.get('page', ['1'])[0]
    page = min(pages, max(1, int(raw))) if raw.isascii() and raw.isdigit() and len(raw)<8 else 1
    state = dict(q=query, category=category, method=method, confidence=confidence,
                 screenshots='1' if include_screenshots else '', decision=decision_filter)
    cards = ''.join(f'<a class="review-card" href="?{escape(urlencode(dict(state,category=k,page=1)))}">'
                    f'<small>{label}</small><strong>{number(sum(matches_review(r,k) for r in eligible))}</strong></a>'
                    for k,label in categories.items() if k!='all')
    html = f'''<h1>Metadaten-Prüfliste</h1><section class="cards review-cards">{cards}</section>
    <form><input aria-label="Datei oder Ordner" name="q" placeholder="Datei oder Ordner suchen" value="{escape(query,quote=True)}">
    <select aria-label="Prüffall" name="category">{select_options(categories,category)}</select>
    <select aria-label="Quelle" name="method">{select_options({'':'Alle Quellen',**METHODS},method)}</select>
    <select aria-label="Vertrauensstufe" name="confidence">{select_options({'':'Alle Vertrauensstufen',**CONFIDENCE},confidence)}</select>
    <select aria-label="Entscheidung" name="decision">{select_options({'':'Alle Entscheidungen','open':'Offen','accepted':'Bestätigt','rejected':'Abgelehnt','corrected':'Korrigiert'},decision_filter)}</select>
    <button>Filtern</button><label class="checkbox"><input type="checkbox" name="screenshots" value="1" {'checked' if include_screenshots else ''}> Screenshots einbeziehen</label></form>
    <p>{number(len(filtered))} Medien · Seite {page} von {number(pages)}</p>'''
    for row in filtered[(page-1)*25:page*25]:
        missing = []
        if row['captured'] is None:
            missing.append('Aufnahmezeit fehlt')
        if row['latitude'] is None or row['longitude'] is None:
            missing.append('GPS fehlt')
        if row['flags']:
            missing.append('Auffälligkeit')
        if row['proposals']:
            missing.append(f"{len(row['proposals'])} Vorschlag/Vorschläge")
        status = ' · '.join(missing)
        decided = sum(s is not None for s in statuses(row))
        link = './review-item?' + urlencode({'path':row['path']})
        gps = 'Fehlt' if row['latitude'] is None or row['longitude'] is None else f"{row['latitude']:.6f}, {row['longitude']:.6f}"
        html += f'''<details><summary><b>{escape(Path(row['path']).name)}</b><span>{escape(status)}</span></summary>
        <p class="filepath">{escape(row['path'])}</p><p><a href="{escape(link)}">Bilder ansehen und prüfen →</a> · {decided} Entscheidungen</p><div class="review-values">
        <div><small>Aktuelle Aufnahmezeit</small><b>{escape(row['captured'] or 'Fehlt')}</b><small>{escape(row['date_source'] or '')}</small></div>
        <div><small>Aktuelle GPS-Position</small><b>{gps}</b></div>
        <div><small>Kamera</small><b>{escape(row['camera'] or 'Unbekannt')}</b></div></div>'''
        if row['partner']:
            html += f"<p>Live-Photo-Partner · {escape(row['partner'])}</p>"
        if row['flags']:
            html += '<p class="warning">'+escape(' · '.join(FLAGS.get(f,f) for f in row['flags'].split(',')))+'</p>'
        for p in row['proposals']:
            evidence = json.loads(p['evidence'])
            html += f'''<div class="proposal"><div><small>{escape(FIELDS.get(p['field'],p['field']))}</small>
            <b>{escape(proposal_value(p))}</b></div><div><small>Quelle · {escape(METHODS.get(p['method'],p['method']))}</small>
            <span>{escape(CONFIDENCE.get(p['confidence'],p['confidence']))}</span></div>
            <p>Referenzen · {escape(' · '.join(map(str,evidence)))}</p></div>'''
        if not row['proposals']:
            html += '<p>Kein automatischer Vorschlag vorhanden.</p>'
        html += '</details>'
    if not filtered:
        html += '<p>Keine passenden Medien gefunden.</p>'
    for n,label in [(page-1,'← Zurück'),(page+1,'Weiter →')]:
        if 1<=n<=pages:
            html += '<a class="pager" href="?'+escape(urlencode(dict(state,page=n)))+'">'+label+'</a>'
    return html


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f4f4ee;color:#192f2b;font:16px/1.5 'Segoe UI',sans-serif}
header{background:#173a34;color:white;padding:18px max(5vw,24px);display:flex;align-items:center;gap:40px;flex-wrap:wrap}
header strong{font: bold 23px Georgia,serif}nav{display:flex;gap:20px}nav a{color:#d7e5df;text-decoration:none}
nav .active{color:white;border-bottom:2px solid #e8ba70}header small{margin-left:auto;color:#bed3c8}
main{max-width:1280px;margin:auto;padding:36px 5vw 64px}h1,h2{font-family:Georgia,serif;font-weight:500;line-height:1.15}
h1{font-size:clamp(36px,5vw,60px);margin:10px 0 28px}h2{font-size:26px;margin:0 0 14px}
.cards,.panels{display:grid;grid-template-columns:repeat(4,1fr);gap:15px;margin-bottom:20px}
article,details{background:#fffefa;border:1px solid #d5dad1;border-radius:9px;padding:22px}
.cards article{border-top:4px solid #719687}.cards article:last-child{border-top-color:#bd904c}
.cards strong{display:block;font:500 clamp(26px,3vw,42px) Georgia,serif;margin:13px 0}
.cards span,p,summary span{color:#50635c}.panels{grid-template-columns:1fr 1fr}.row,label,summary{display:flex;justify-content:space-between;gap:10px}
.row{padding:9px 0;border-bottom:1px solid #e1e5df;text-decoration:none}.row span,li,code{overflow-wrap:anywhere}
a{color:#206350}.metric{margin:20px 0}meter{width:100%;height:18px;accent-color:#28715c}
form{display:flex;gap:10px;flex-wrap:wrap}input,select,button{padding:11px;border:1px solid #b9c9bf;border-radius:5px;font:inherit}
input{flex:1;min-width:190px}button{background:#23594c;color:white;cursor:pointer}details{margin:8px 0;padding:14px 18px}
summary{cursor:pointer;flex-wrap:wrap}summary b:before{content:'▸ ';color:#729284}details[open] summary b:before{content:'▾ '}
li{margin:8px 0}em{color:#28644d;font-size:13px}.pager{display:inline-block;margin:15px 20px 0 0}
.review-card{padding:16px;background:#fffefa;border:1px solid #d5dad1;border-radius:9px;text-decoration:none}
.review-card strong{display:block;font:500 30px Georgia,serif;margin-top:8px}.checkbox{align-items:center;justify-content:flex-start;flex-basis:100%}.checkbox input{flex:0;min-width:0}
.review-values{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:15px;padding:12px;background:#f4f4ee;border-radius:5px}
.review-values b,.review-values small,.proposal b,.proposal small{display:block;overflow-wrap:anywhere}
.filepath,.proposal p{overflow-wrap:anywhere}.warning{color:#85531a}.proposal{display:grid;grid-template-columns:1fr 1fr;gap:8px;padding:14px 0;border-top:1px solid #d5dad1}.proposal p{grid-column:1/-1;margin:0;font-size:14px}
.preview-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:15px;margin:20px 0}.preview-grid figure{margin:0;background:#fffefa;padding:12px;border:1px solid #d5dad1;border-radius:8px}.preview-grid img{width:100%;height:230px;object-fit:contain;background:#e7e9e3}.preview-grid figcaption{overflow-wrap:anywhere;font-size:14px}.decision{margin:12px 0}.reject{background:#904d39}.saved{color:#206350;font-weight:bold}
@media(max-width:600px){.review-values,.proposal{grid-template-columns:1fr}}
@media(max-width:850px){.cards{grid-template-columns:1fr 1fr}.panels{grid-template-columns:1fr}header{gap:16px}header small{display:none}}
@media(max-width:480px){.cards{grid-template-columns:1fr}.cards article{padding:14px}.cards strong{margin:3px 0}}
"""


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime, status=200):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.server.ingress and self.client_address[0] != '172.30.32.2':
            self.send_error(403)
            return
        route = urlsplit(self.path).path
        if route in ('/places-save', '/places-undo', '/places-title', '/immich-preview', '/immich-apply'):
            if self.headers.get('X-Albummer-Token') != self.server.csrf_token:
                self.send_error(403)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4194304:
                    raise ValueError('Auswahl zu groß oder leer.')
                fields = json.loads(self.rfile.read(length))
                if route.startswith('/immich-'):
                    result = transfer(self.server, fields, route == '/immich-apply')
                elif route == '/places-title':
                    result = self.server.places.rename(fields, self.server.decisions)
                elif route == '/places-undo':
                    result = self.server.places.undo(fields['batch'], self.server.decisions)
                else:
                    result = self.server.places.assign(fields, self.server.decisions)
            except SyncError as error:
                self.reply(json.dumps(dict(message=str(error))).encode(), 'application/json', 409)
                return
            except (OSError, http.client.HTTPException):
                self.reply(b'{"message":"Verbindung fehlgeschlagen. Stand erneut pruefen."}', 'application/json', 502)
                return
            except (TypeError, KeyError, ValueError, AttributeError):
                self.reply(b'Ungueltige Auswahl oder Koordinaten.', 'text/plain', 400)
                return
            self.reply(json.dumps(result).encode(), 'application/json')
            return
        if route != '/decision':
            self.send_error(404)
            return
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= 16384:
                raise ValueError('Ungültige Anfrage.')
            fields = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True)
            get = lambda key: fields[key][0]
            if not secrets.compare_digest(get('token'),self.server.csrf_token):
                self.send_error(403)
                return
            row = self.server.review_by_path[get('path')]
            proposal = next(p for p in available_proposals(row) if proposal_key(p)==get('key'))
            self.server.decisions.save(row,proposal,get('action'),get('correction'))
        except (ValueError,TypeError,KeyError,StopIteration,UnicodeError) as exc:
            self.send_error(400,'Ungültige oder unvollständige Prüfdaten')
            return
        self.send_response(303)
        self.send_header('Location','./review-item?'+urlencode({'path':row['path']}))
        self.end_headers()

    def do_GET(self):
        if self.server.ingress and self.client_address[0] != '172.30.32.2':
            self.send_error(403)
            return
        url = urlsplit(self.path)
        params = parse_qs(url.query)
        if url.path == '/places-pending':
            rows = self.server.places.pending(self.server.decisions)
            self.reply(json.dumps(rows).encode(), 'application/json')
            return
        if url.path == '/places-history':
            rows = self.server.places.history(self.server.decisions)
            self.reply(json.dumps(rows).encode(), 'application/json')
            return
        if url.path == '/places-list':
            folder = params.get('folder', [''])[0]
            rows = self.server.places.listing(folder, self.server.decisions)
            self.reply(json.dumps(rows).encode(), 'application/json')
            return
        static = {'/leaflet.js': 'text/javascript', '/places.js': 'text/javascript',
                  '/leaflet.css': 'text/css', '/places.css': 'text/css'}
        if url.path in static:
            asset = Path(__file__).with_name('static') / url.path[1:]
            self.reply(asset.read_bytes(), static[url.path] + '; charset=utf-8')
            return
        if url.path == '/preview':
            name = params.get('path',[''])[0]
            if name not in self.server.preview_paths:
                self.send_error(404)
                return
            try:
                body = preview(self.server.media_root,name)
            except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type','image/jpeg')
            self.send_header('Cache-Control','private, max-age=300')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        stats,groups,refs = self.server.inventory
        if url.path not in ('/', '/duplicates', '/review', '/review-item', '/copy-plan', '/places'):
            self.send_error(404)
            return
        overview_page = url.path=='/'
        if overview_page:
            content, title = overview(stats, groups), 'Übersicht'
        elif url.path == '/duplicates':
            content, title = duplicates(groups, refs, parse_qs(url.query)), 'Duplikatprüfung'
        elif url.path=='/review':
            content, title = review(self.server.review_rows, params,self.server.decisions.latest()), 'Metadaten-Prüfliste'
        elif url.path=='/places':
            content,title = self.server.places.page(self.server.csrf_token),'Ort und Datum'
        elif url.path=='/copy-plan':
            content,title = render_plan(self.server.plan,params),'Kopierplan'
        else:
            row = self.server.review_by_path.get(params.get('path',[''])[0])
            if row is None:
                self.send_error(404)
                return
            content,title = review_detail(row,self.server),'Metadaten prüfen'
        body = f'''<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
        <title>{title} · Albummer-ha</title><style>{STYLE}</style><header><strong>Albummer-ha</strong><nav>
        <a class="{'active' if overview_page else ''}" href="./">Übersicht</a>
        <a class="{'active' if url.path=='/duplicates' else ''}" href="./duplicates">Duplikatprüfung</a>
        <a class="{'active' if url.path.startswith('/review') else ''}" href="./review">Metadaten</a>
        <a class="{'active' if url.path=='/places' else ''}" href="./places">Ort und Datum</a>
        <a class="{'active' if url.path=='/copy-plan' else ''}" href="./copy-plan">Kopierplan</a></nav><small>Lokale Auswertung</small></header>
        <main>{content}</main></html>'''.encode()
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db',type=Path,required=True)
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--ingress',action='store_true')
    parser.add_argument('--media-root',type=Path)
    parser.add_argument('--decisions',type=Path)
    parser.add_argument('--plan',type=Path)
    args = parser.parse_args()
    inventory = load(args.db, immutable=args.ingress)
    review_rows = load_review(args.db, immutable=args.ingress)
    preview_paths, iphone_paths, source = load_preview_paths(args.db,args.ingress)
    with ThreadingHTTPServer(('0.0.0.0' if args.ingress else '127.0.0.1',args.port),Handler) as server:
        server.inventory = inventory
        server.review_rows = review_rows
        server.review_by_path = {row['path']:row for row in review_rows}
        server.preview_paths,server.iphone_paths = preview_paths,iphone_paths
        server.media_root = args.media_root or source
        server.decisions = DecisionStore(args.decisions or args.db.with_name('review-decisions.sqlite'))
        server.plan = args.plan or args.db.with_name('copy-plan.sqlite')
        server.places = Places(args.db, server.plan, args.ingress)
        server.csrf_token = secrets.token_urlsafe(32)
        server.ingress = args.ingress
        print(f'Albummer-ha ready on port {args.port}: {inventory[0][0]} files', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
