#!/usr/bin/python3
import sys,re,json,os,sqlite3,time
from pathlib import Path
env={}
while True:
 line=sys.stdin.readline()
 if not line or not line.strip():break
 k,_,v=line.partition(':');env[k.strip()]=v.strip()
def setvar(name,value):
 print('SET VARIABLE '+name+' "'+str(value)+'"',flush=True)
 reply=sys.stdin.readline()
 if not reply.startswith('200 result=1'):raise RuntimeError('AGI set variable failed')
def smart():
 mode=sys.argv[1]
 with sqlite3.connect('/var/lib/sanefax/shared/fax.db',timeout=1) as c:
  if mode=='smart-claim':
   setvar('SF_OK','0')
   token=sys.argv[2] if len(sys.argv)==3 else ''
   if not re.fullmatch(r'88997[0-9]{12}',token) or not re.fullmatch(r'IAX2/(6100|6102)-[A-Za-z0-9]+',env.get('agi_channel','')):return
   c.execute('BEGIN IMMEDIATE')
   row=c.execute("""SELECT t.job,t.target,t.digits,t.ring,t.scan,j.answer_wait,j.post_wait FROM fax_route_tokens t JOIN jobs j ON j.id=t.job
    WHERE t.token=? AND t.claimed=0 AND t.expires>=? AND j.direction='out' AND j.status='dispatching' AND j.stage!='cancel_requested'""",(token,int(time.time()))).fetchone()
   if not row:return
   i,target,digits,ring,scan,before,after=row
   if not isinstance(before,int) or not isinstance(after,int) or not 0<=before<=60 or not 0<=after<=60:return
   if not re.fullmatch(r'[a-f0-9]{32}',i) or not re.fullmatch(r'[0-9]{3,26}',target) or not re.fullmatch(r'[0-9*#]{0,20}',digits) or not 15<=ring<=180 or not 2<=scan<=12:return
   if c.execute('UPDATE fax_route_tokens SET claimed=1 WHERE token=? AND claimed=0',(token,)).rowcount!=1:return
   c.execute('INSERT INTO fax_route_events VALUES(?,?,?,?)',(i,'dial',time.time(),'authorized'))
   c.commit()
   for k,v in [('SF_JOB',i),('SF_TARGET',target),('SF_DIGITS',digits),('SF_RING',ring),('SF_SCAN',scan),('SF_BEFORE',before),('SF_AFTER',after),('SF_OK','1')]:setvar(k,v)
  elif mode=='smart-event' and len(sys.argv)==5:
   i,event,detail=sys.argv[2:]
   if not re.fullmatch(r'[a-f0-9]{32}',i) or event not in ('answer','scan','silence','dtmf','handoff','hangup','dial_end'):return
   if not re.fullmatch(r'[A-Za-z0-9_#* .:-]{0,80}',detail):return
   if not re.match(r'^(IAX2/(6100|6102)-|Local/)',env.get('agi_channel','')):return
   if c.execute('SELECT 1 FROM fax_route_tokens WHERE job=? AND claimed=1',(i,)).fetchone():
    c.execute('INSERT OR IGNORE INTO fax_route_events VALUES(?,?,?,?)',(i,event,time.time(),detail))
if len(sys.argv)>1 and sys.argv[1] in ('smart-claim','smart-event'):
 try:smart()
 except (sqlite3.Error,OSError,RuntimeError,ValueError):pass
 sys.exit(0)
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
