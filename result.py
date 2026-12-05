#!/usr/bin/python3
import sys,re,json,os
from pathlib import Path
while True:
 line=sys.stdin.readline()
 if not line or not line.strip():break
if len(sys.argv)==7:
 i,d,n,s,p,e=sys.argv[1:]
 if re.fullmatch('[a-f0-9]{32}',i) and d in ('in','out'):
  root=Path('/var/lib/sanefax/shared/results')
  os.umask(0o007)
  tmp=root/(i+'.tmp')
  tmp.write_text(json.dumps(dict(id=i,direction=d,number=n,status=s,pages=p,error=e)))
  os.replace(tmp,root/(i+'.json'))
