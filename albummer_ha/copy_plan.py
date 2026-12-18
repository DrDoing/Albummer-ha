"""Build an incremental archive plan and render the read-only plan page."""
import argparse
from collections import defaultdict
from contextlib import closing
import hashlib
from html import escape
from pathlib import Path, PurePosixPath
import sqlite3
from urllib.parse import urlencode


def identity(row):
    return row['sha256'] or 'stat:' + row['path'] + ':' + str(row['size']) + ':' + str(row['mtime'])


def build(inventory, plan, source_root=None):
    with closing(sqlite3.connect(inventory.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as src:
        src.row_factory = sqlite3.Row
        files = {r['path']:dict(r) for r in src.execute('SELECT path,size,mtime,ext,sha256,meta_error FROM files')}
        media = {r['path']:dict(r) for r in src.execute('SELECT path,kind,partner,flags FROM media')}
        refs = dict(src.execute('SELECT path,reference FROM media_paths'))
    with closing(sqlite3.connect(plan,timeout=30)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS items(
          target TEXT PRIMARY KEY COLLATE NOCASE, source TEXT NOT NULL, content_key TEXT NOT NULL,
          size INTEGER NOT NULL, mtime INTEGER NOT NULL, expected_sha TEXT, kind TEXT NOT NULL,
          pair TEXT, status TEXT NOT NULL DEFAULT 'planned', verified_sha TEXT, error TEXT,
          pilot INTEGER NOT NULL DEFAULT 0)''')
        db.execute('CREATE INDEX IF NOT EXISTS content_idx ON items(content_key)')
        db.execute('CREATE TABLE IF NOT EXISTS sources(path TEXT PRIMARY KEY,target TEXT NOT NULL)')
        db.execute('DELETE FROM sources')
        existing = {r[0]:r[1] for r in db.execute('SELECT content_key,target FROM items ORDER BY status DESC')}
        occupied = {r[0].casefold():r[1] for r in db.execute('SELECT target,content_key FROM items')}
        verified = {r[0]:r[1] for r in db.execute("SELECT verified_sha,target FROM items WHERE status='verified' AND kind IN ('foto','video')")}
        verified_sizes={r[0] for r in db.execute("SELECT size FROM items WHERE status='verified' AND kind IN ('foto','video')")}
        targets = {}

        def place(source, target, kind, pair=None, contextual=False):
            row = files[source]
            key = identity(row)
            if contextual:
                key += ':'+target
            reused = existing.get(key) or (verified.get(row['sha256']) if not contextual and kind in ('foto','video') else None)
            if not reused and not contextual and not row['sha256'] and row['size'] in verified_sizes:
                if source_root is None:
                    raise ValueError('Incremental imports require --source for new files with already archived sizes')
                with (source_root/source).open('rb') as stream:
                    digest=hashlib.file_digest(stream,'sha256').hexdigest()
                reused=verified.get(digest)
                row['sha256']=digest
            if reused:
                db.execute("UPDATE items SET source=?,mtime=? WHERE target=? AND status<>'verified'",(source,row['mtime'],reused))
                return reused
            candidate = target
            if candidate.casefold() in occupied and occupied[candidate.casefold()] != key:
                p = PurePosixPath(target)
                suffix = hashlib.sha256(key.encode()).hexdigest()[:12]
                candidate = str(p.with_name(p.stem+'~'+suffix+p.suffix))
                if contextual and target.startswith('Medien/'):
                    candidate='Begleitdateien/Konflikte/'+candidate.removeprefix('Medien/')
                if candidate.casefold() in occupied and occupied[candidate.casefold()] != key:
                    raise ValueError('Target collision: '+candidate)
            occupied[candidate.casefold()] = key
            existing[key] = candidate
            db.execute('''INSERT OR IGNORE INTO items(target,source,content_key,size,mtime,expected_sha,kind,pair)
                VALUES(?,?,?,?,?,?,?,?)''',(candidate,source,key,row['size'],row['mtime'],row['sha256'],kind,pair))
            return candidate

        for path,row in sorted(media.items(),key=lambda item:(item[1]['kind']!='foto',item[0])):
            if path in targets:
                continue
            partner = row['partner']
            target = 'Medien/'+path
            group = min(path,partner) if partner in media else None
            targets[path] = place(path,target,row['kind'],group)
            if partner in media and partner not in targets:
                photo_target = PurePosixPath(targets[path])
                partner_path = PurePosixPath(partner)
                targets[partner] = place(partner,str(photo_target.with_suffix(partner_path.suffix)),
                                          media[partner]['kind'],group)
        # Map every occurrence to its chosen archive copy; keep companion context.
        mapped = {path:targets[ref] for path,ref in refs.items()}
        siblings = defaultdict(set)
        for path,target in mapped.items():
            p=PurePosixPath(path)
            siblings[(str(p.parent),p.stem.casefold())].add(target)
        for path,row in files.items():
            if path in mapped:
                continue
            p=PurePosixPath(path)
            stem = p.stem
            if row['ext']=='.xmp' and PurePosixPath(stem).suffix:
                stem=PurePosixPath(stem).stem
            linked = siblings.get((str(p.parent),stem.casefold()),set())
            photos=[t for t in linked if PurePosixPath(t).suffix.lower() in {'.jpg','.jpeg','.heic','.heif','.png'}]
            if row['ext'] in {'.aae','.xmp'} and len(photos)==1:
                photo=PurePosixPath(photos[0])
                target=str(photo.with_suffix('.aae')) if row['ext']=='.aae' else str(photo)+'.xmp'
                kind='Begleitdatei'
            elif row['meta_error']:
                target='Prueffaelle/'+path
                kind='Lesefehler'
            else:
                # Preserve sidecars with ambiguous or format-specific folder context.
                target='Begleitdateien/'+path
                kind='Begleitdatei'
            mapped[path]=place(path,target,kind,contextual=True)
        db.executemany('INSERT INTO sources VALUES(?,?)',mapped.items())
        db.execute("DELETE FROM items WHERE status<>'verified' AND target NOT IN (SELECT target FROM sources)")
        # Pilot contains complete Live Photo groups and companion files for selected media.
        if not db.execute('SELECT 1 FROM items WHERE pilot=1 LIMIT 1').fetchone():
            chosen=set()
            companions={r[0] for r in db.execute("SELECT target FROM items WHERE kind='Begleitdatei'")}
            candidates=db.execute("""SELECT target,pair FROM items WHERE kind='foto'
                AND pair IS NOT NULL AND size<15000000 ORDER BY target""").fetchall()
            candidates.sort(key=lambda r: not (str(PurePosixPath(r[0]).with_suffix('.aae')) in companions
                                               or r[0]+'.xmp' in companions))
            for target,pair in candidates:
                chosen.update(r[0] for r in db.execute('SELECT target FROM items WHERE pair=?',(pair,)))
                if len(chosen)>=100:break
            if len(chosen)<100:
                chosen.update(r[0] for r in db.execute("SELECT target FROM items WHERE kind='foto' LIMIT ?",(100-len(chosen),)))
            for target in list(chosen):
                p=PurePosixPath(target)
                chosen.update(r[0] for r in db.execute('SELECT target FROM items WHERE target IN (?,?)',(str(p.with_suffix('.aae')),target+'.xmp')))
            db.executemany('UPDATE items SET pilot=1 WHERE target=?',((t,) for t in chosen))
        print('Plan',db.execute('SELECT kind,count(*),sum(size) FROM items GROUP BY kind').fetchall())
        print('Pilot',db.execute('SELECT kind,count(*),sum(size) FROM items WHERE pilot=1 GROUP BY kind').fetchall())
        print('Fundstellen',db.execute('SELECT count(*) FROM sources').fetchone()[0])


def render(plan, params):
    if not plan or not plan.exists():
        return '<h1>Kopierplan</h1><p>Es liegt noch kein Kopierplan vor.</p>'
    search=params.get('q',[''])[0]
    status=params.get('status',[''])[0]
    pilot=params.get('pilot',[''])[0]=='1'
    with closing(sqlite3.connect(plan.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        totals=db.execute('SELECT count(*),sum(size),sum(status=\'verified\'),sum(status=\'error\') FROM items').fetchone()
        mapped=db.execute('SELECT count(*) FROM sources').fetchone()[0]
        where=' WHERE instr(lower(source),lower(?))>0 OR instr(lower(target),lower(?))>0'
        where=' WHERE ('+where.removeprefix(' WHERE ')+')'
        args=[search,search]
        if status:
            where+=' AND status=?';args.append(status)
        if pilot:where+=' AND pilot=1'
        count=db.execute('SELECT count(*) FROM items'+where,args).fetchone()[0]
        pages=max(1,(count+49)//50)
        raw=params.get('page',['1'])[0]
        page=min(pages,max(1,int(raw))) if raw.isdigit() and len(raw)<8 else 1
        rows=db.execute('SELECT source,target,kind,size,status,error FROM items'+where+' ORDER BY target LIMIT 50 OFFSET ?',(*args,(page-1)*50)).fetchall()
    def n(v):return f'{v or 0:,}'.replace(',','.')
    cards=''.join(f'<article><small>{label}</small><strong>{value}</strong></article>' for label,value in
                  [('Zieldateien',n(totals[0])),('Planumfang',f'{totals[1]/2**30:.1f} GiB'),('Verifiziert',n(totals[2])),('Fehler',n(totals[3]))])
    html=f'<h1>Kopierplan</h1><section class="cards">{cards}</section><p>{n(mapped)} zugeordnete Fundstellen · Ziel XDRIVE/Albummer-ha/Archiv</p><form><input name="q" value="{escape(search,quote=True)}" placeholder="Quelle oder Ziel"><select name="status"><option value="">Alle Status</option>'+''.join(f'<option value="{s}" {"selected" if status==s else ""}>{l}</option>' for s,l in [('planned','Geplant'),('verified','Verifiziert'),('error','Fehler')])+f'</select><label><input type="checkbox" name="pilot" value="1" {"checked" if pilot else ""}> Pilot</label><button>Filtern</button></form><p>{n(count)} Dateien · Seite {page} von {n(pages)}</p>'
    for source,target,kind,size,st,error in rows:
        html+=f'<details><summary><b>{escape(PurePosixPath(target).name)}</b><span>{escape(kind)} · {n(size)} Byte · {escape(st)}</span></summary><p>Quelle · {escape(source)}</p><p>Ziel · {escape(target)}</p>{escape(error or "")}</details>'
    for p,label in [(page-1,'← Zurück'),(page+1,'Weiter →')]:
        if 1<=p<=pages:html+=f'<a class="pager" href="?{escape(urlencode(dict(q=search,status=status,pilot=1 if pilot else "",page=p)))}">{label}</a>'
    return html


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--inventory',type=Path,required=True)
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--source',type=Path)
    args=parser.parse_args()
    build(args.inventory,args.plan,args.source)
