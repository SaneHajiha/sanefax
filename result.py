#!/usr/bin/python3
import sys,re,json,os
from pathlib import Path
while True:
 line=sys.stdin.readline()
 if not line or not line.strip():break
if len(sys.argv) in (7,8):
 i,d,n,s,p,e=sys.argv[1:7]
 did=sys.argv[7] if len(sys.argv)==8 else ''
 if re.fullmatch('[a-f0-9]{32}',i) and d in ('in','out'):
  root=Path('/var/lib/sanefax/shared/results')
  os.umask(0o007)
  tmp=root/(i+'.tmp')
  tmp.write_text(json.dumps(dict(id=i,direction=d,number=n,status=s,pages=p,error=e,did=did)))
  os.replace(tmp,root/(i+'.json'))
