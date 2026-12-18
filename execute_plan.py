"""Execute a planned copy over an existing SSH connection, with SHA-256 verification."""
import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path, PurePosixPath
import shlex
import sqlite3
import subprocess
import tempfile


COPY_FUNCTION = r'''
set -u
umask 022
copy_one() (
  id="$1"; src="$2"; dst="$3"; size="$4"; mtime="$5"; expected="$6"
  fail() { printf 'ERR\t%s\t%s\n' "$id" "$1"; exit 0; }
  [ -f "$src" ] && [ ! -L "$src" ] || fail source_unavailable
  [ "$(stat -c %s "$src")" = "$size" ] || fail source_size_changed
  [ "$(stat -c %Y "$src")" = "$mtime" ] || fail source_time_changed
  hash=$(sha256sum < "$src") || fail source_hash_failed
  hash=${hash%% *}
  [ -z "$expected" ] || [ "$hash" = "$expected" ] || fail source_hash_changed
  if [ -e "$dst" ] || [ -L "$dst" ]; then
    [ -f "$dst" ] && [ ! -L "$dst" ] || fail target_not_regular
  else
    mkdir -p "$(dirname "$dst")" || fail mkdir_failed
    tmp=$(mktemp "$(dirname "$dst")/.albummer-copy.XXXXXXXX") || fail temp_failed
    trap 'rm -f "$tmp"' EXIT
    cp -p "$src" "$tmp" || fail copy_failed
    copied=$(sha256sum < "$tmp") || fail target_hash_failed
    [ "${copied%% *}" = "$hash" ] || fail copy_hash_mismatch
    [ "$(stat -c %s "$src")" = "$size" ] && [ "$(stat -c %Y "$src")" = "$mtime" ] || fail source_changed
    mv -n "$tmp" "$dst" || fail move_failed
  fi
  [ "$(stat -c %s "$dst")" = "$size" ] || fail target_size_conflict
  final=$(sha256sum < "$dst") || fail target_hash_failed
  [ "${final%% *}" = "$hash" ] || fail target_hash_conflict
  printf 'OK\t%s\t%s\n' "$id" "$hash"
)
'''


def safe_path(root, relative):
    p=PurePosixPath(relative)
    if p.is_absolute() or '..' in p.parts or '\\' in relative or '\n' in relative or '\t' in relative:
        raise ValueError('Unsafe archive path')
    return str(PurePosixPath(root)/p)


def publish(db, ssh, remote):
    with tempfile.TemporaryDirectory() as directory:
        snapshot=Path(directory)/'plan.sqlite'
        with closing(sqlite3.connect(snapshot)) as dest:
            db.backup(dest)
        with snapshot.open('rb') as stream:
            digest=hashlib.file_digest(stream,'sha256').hexdigest()
        destination=shlex.quote(remote)
        command=f'''set -eu
dst={destination}
test ! -L "$dst"
umask 077
tmp=$(mktemp "$(dirname "$dst")/.albummer-plan.XXXXXXXX")
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
hash=$(sha256sum < "$tmp")
test "${{hash%% *}}" = {digest}
mv "$tmp" "$dst"
'''
        with snapshot.open('rb') as stream:
            subprocess.run(ssh+[command],stdin=stream,check=True)


def execute(db, ssh, source, target, pilot=False, batch_size=100, publish_path=None):
    where="status<>'verified'" + (' AND pilot=1' if pilot else '')
    rows=db.execute('SELECT target,source,size,mtime,expected_sha FROM items WHERE '+where+' ORDER BY target').fetchall()
    print('Pending:',len(rows),flush=True)
    if not rows and publish_path:
        publish(db,ssh,publish_path)
    for offset in range(0,len(rows),batch_size):
        batch=rows[offset:offset+batch_size]
        commands=[COPY_FUNCTION, 'test -d '+shlex.quote(source)+' || exit 2',
                  'test -d '+shlex.quote(str(PurePosixPath(target).parent))+' || exit 2']
        for i,(dst,src,size,mtime,expected) in enumerate(batch):
            args=(str(i),safe_path(source,src),safe_path(target,dst),str(size),str(mtime//10**9),expected or '')
            commands.append('copy_one '+' '.join(map(shlex.quote,args)))
        result=subprocess.run(ssh+['sh -s'],input='\n'.join(commands).encode(),capture_output=True)
        seen=set()
        errors=0
        with db:
            for line in result.stdout.decode().splitlines():
                parts=line.split('\t')
                if len(parts)!=3 or parts[0] not in ('OK','ERR') or not parts[1].isdigit():
                    continue
                status,index,value=parts; index=int(index)
                if index>=len(batch) or index in seen:continue
                seen.add(index)
                if status=='OK':
                    db.execute("UPDATE items SET status='verified',verified_sha=?,error=NULL WHERE target=?",(value,batch[index][0]))
                else:
                    errors+=1
                    db.execute("UPDATE items SET status='error',error=? WHERE target=?",(value,batch[index][0]))
        print('Processed:',offset+len(seen),'of',len(rows),'errors in batch:',errors,flush=True)
        if publish_path and ((offset//batch_size+1)%20==0 or offset+len(batch)==len(rows) or errors):
            publish(db,ssh,publish_path)
        if result.returncode or len(seen)!=len(batch) or errors:
            raise RuntimeError('Copy interrupted; verified results saved. Inspect plan before resuming.')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--target',required=True)
    parser.add_argument('--ssh-host',required=True)
    parser.add_argument('--ssh-key',type=Path,required=True)
    parser.add_argument('--ssh-port',default='22')
    parser.add_argument('--publish-plan',help='Absolute remote path of the app plan snapshot')
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--pilot',action='store_true')
    mode.add_argument('--all',action='store_true')
    args=parser.parse_args()
    ssh=['ssh','-T','-F','NUL' if os.name=='nt' else '/dev/null',
         '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','IdentityAgent=none','-o','StrictHostKeyChecking=yes',
         '-o','UpdateHostKeys=no','-o','ConnectTimeout=10','-i',str(args.ssh_key),'-p',args.ssh_port,args.ssh_host]
    with closing(sqlite3.connect(args.plan.resolve(strict=True).as_uri()+'?mode=rw',uri=True)) as db:
        execute(db,ssh,args.source,args.target,args.pilot,publish_path=args.publish_plan)
