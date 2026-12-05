#!/usr/bin/python3
import sys,re,json,os
from pathlib import Path
while True:
 line=sys.stdin.readline()
 if not line or not line.strip():break
if len(sys.argv) in (7,8):
 i,d,n,s,p,e=sys.argv[1:7]
 extra=sys.argv[7] if len(sys.argv)==8 else ''
 if re.fullmatch('[a-f0-9]{32}',i) and d in ('in','out','stage','fallback'):
  root=Path('/var/lib/sanefax/shared/results')
  os.umask(0o007)
  if d=='stage':
   if s in ('answered','ivr','fax'):
    tmp=root/(i+'.stage.tmp');tmp.write_text(s);os.replace(tmp,root/(i+'.stage'))
   sys.exit(0)
  marker=root/(i+'.final')
  if d=='fallback':
   if marker.exists():sys.exit(0)
   d='out'
   if s not in ('SUCCESS','FAILED'):s='UNCONFIRMED';e='No confirmed result: hangup'
  if not p.isdigit():p='0'
  tmp=root/(i+'.tmp')
  tmp.write_text(json.dumps(dict(id=i,direction=d,number=n,status=s,pages=p,error=e,did=extra if d=='in' else '',wait=int(extra) if extra.isdigit() and d=='out' else -1)))
  os.replace(tmp,root/(i+'.json'))
  marker.touch()
