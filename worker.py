import os,re,time,json,sqlite3,subprocess,shutil,fcntl
from pathlib import Path
R=Path('/var/lib/sanefax/shared'); S=Path('/var/spool/asterisk'); D=S/'sanefax-data'
def db():return sqlite3.connect(R/'fax.db',timeout=15)
def run(args):subprocess.run(args,check=True,timeout=90,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def update(i,s,d='',p=0):
 with db() as c:c.execute("UPDATE jobs SET status=?,detail=?,pages=?,stage='' WHERE id=?",(s,d,p,i))
def tick():
 for f in (R/'results').glob('*.json'):
  try:
   j=json.loads(f.read_text());i=j['id'];d=j['direction'];assert re.fullmatch('[a-f0-9]{32}',i) and d in ('in','out')
   ok=j['status']=='SUCCESS'; pages=int(j['pages'] or 0)
   if d=='out' and j['status']=='UNCONFIRMED':update(i,'unknown',j['error'][:200],pages);f.unlink();continue
   if d=='in':
    with db() as c:
     did=j.get('did','')
     box=c.execute('SELECT owner FROM mailboxes WHERE did=?',(did,)).fetchone()
     c.execute("INSERT OR IGNORE INTO jobs(id,direction,number,status,created,did,owner) VALUES(?,?,?,?,?,?,?)",(i,d,j['number'],'unknown',int(time.time()),did,box[0] if box else 'admin'))
    if ok:run(['tiff2pdf','-o',str(R/'docs'/(i+'.pdf')),str(D/(i+'.tif'))])
   update(i,('received' if d=='in' else 'success') if ok else ('unknown' if d=='out' and pages>0 else 'failed'),j['error'][:200],pages)
   if ok and d=='out' and pages>0:
    with db() as c:c.execute("INSERT OR REPLACE INTO smart_routes SELECT number,dtmf,substr(dial_number,1,length(dial_number)-length(number)),answer_wait,post_wait FROM jobs WHERE id=? AND dial_number!='' AND dtmf!=''",(i,))
   if ok and d=='in':
    with db() as c:c.execute('INSERT OR IGNORE INTO notifications(owner,job,created) SELECT owner,id,? FROM jobs WHERE id=?',(int(time.time()),i))
   f.unlink()
  except Exception as e:print('result',type(e).__name__,flush=True)
 for f in (R/'results').glob('*.stage'):
  try:
   i=f.stem;stage=f.read_text().strip()
   if re.fullmatch('[a-f0-9]{32}',i) and stage in ('answered','ivr','fax'):
    with db() as c:c.execute("UPDATE jobs SET stage=? WHERE id=? AND status='dispatching'",(stage,i))
   f.unlink()
  except OSError:pass
 # Archived callfiles only confirm termination, not delivery. Never automatically retry.
 with db() as c:
  for (i,) in c.execute("SELECT id FROM jobs WHERE direction='out' AND status='dispatching'").fetchall():
   if not re.fullmatch('[a-f0-9]{32}',i):continue
   p=S/'outgoing_done'/(i+'.call')
   if p.is_file() and not (R/'results'/(i+'.json')).exists():
    try:status=re.findall(r'^Status: (Completed|Expired|Failed)
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('worker_heartbeat',str(int(time.time()))))
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  c.execute("UPDATE jobs SET status='unknown',detail='No confirmed result' WHERE direction='out' AND status='dispatching' AND started<?",(int(time.time())-3600,))
  if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone():return
  row=c.execute("SELECT id,number,dtmf,answer_wait,ring_wait,post_wait,max_retries,owner FROM jobs WHERE direction='out' AND status='queued' AND due<=? ORDER BY created LIMIT 1",(int(time.time()),)).fetchone()
  if not row:return
  i,n,digits,before,ring,after,retries,owner=row
  policy=c.execute('SELECT can_send FROM user_policy WHERE owner=?',(owner,)).fetchone()
  if policy and not policy[0]:
   c.execute("UPDATE jobs SET status='failed',detail='Destination denied: user send disabled' WHERE id=?",(i,));return
  c.execute("UPDATE jobs SET status='dispatching',stage='converting',started=?,attempts=attempts+1 WHERE id=?",(int(time.time()),i))
 try:
  assert re.fullmatch('[a-f0-9]{32}',i) and re.fullmatch('[0-9]{3,18}',n)
  prefix=settings.get('dial_prefix','')
  if not re.fullmatch(r'[0-9]{0,8}',prefix):raise ValueError('Invalid dial prefix')
  dial=prefix+n
  with db() as c:c.execute('UPDATE jobs SET dial_number=? WHERE id=?',(dial,i))
  if not re.fullmatch(r'[0-9,*#]{0,40}',digits) or not 0<=before<=60 or not 15<=ring<=180 or not 0<=after<=60 or not 0<=retries<=3:raise ValueError('Invalid fax profile')
  src=R/'docs'/i;pdf=R/'docs'/(i+'.pdf');tif=D/(i+'.tif')
  with src.open('rb') as f:magic=f.read(1024)
  if re.search(rb'%PDF-[0-9]\.[0-9]',magic):shutil.copyfile(src,pdf)
  else:run(['tiff2pdf','-o',str(pdf),str(src)])
  run(['gs','-dSAFER','-dBATCH','-dNOPAUSE','-sDEVICE=tiffg3','-r204x196','-sPAPERSIZE=a4','-dFIXEDMEDIA','-dPDFFitPage','-sOutputFile='+str(tif),str(pdf)])
 except Exception:
  with db() as c:
   c.execute("UPDATE jobs SET stage='',status=CASE WHEN attempts<=max_retries THEN 'queued' ELSE 'failed' END,due=?,detail='Conversion or policy error' WHERE id=?",(int(time.time())+120,i))
  return
 try:
  f=S/'sanefax-stage'/(i+'.call')
  # Call-file retry applies to failed call origination, never explicitly requeues SendFAX.
  dtmf=digits.replace(',','W')
  f.write_text(f'Channel: Local/{dial}@from-internal/n\nMaxRetries: 0\nRetryTime: 120\nWaitTime: {ring}\nArchive: yes\nContext: sanefax-tx\nExtension: s\nPriority: 1\nSetvar: SF_ID={i}\nSetvar: SF_NUMBER={n}\nSetvar: SF_DTMF={dtmf}\nSetvar: SF_BEFORE={before}\nSetvar: SF_AFTER={after}\n')
  with db() as c:c.execute("UPDATE jobs SET stage='dialing' WHERE id=?",(i,))
  os.rename(f,S/'outgoing'/f.name)
 except Exception:update(i,'unknown','Dispatch uncertain')
if __name__=='__main__':
 with (D/'worker.lock').open('w') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  while True:
   try:tick()
   except Exception as e:print(type(e).__name__,str(e),flush=True)
   time.sleep(3)
,p.read_text(),re.M)
    except OSError:continue
    if status:c.execute("UPDATE jobs SET status='unknown',detail=?,stage='' WHERE id=?",('No confirmed result: callfile '+status[-1],i))
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('worker_heartbeat',str(int(time.time()))))
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  c.execute("UPDATE jobs SET status='unknown',detail='No confirmed result' WHERE direction='out' AND status='dispatching' AND started<?",(int(time.time())-3600,))
  if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone():return
  row=c.execute("SELECT id,number,dtmf,answer_wait,ring_wait,post_wait,max_retries,owner FROM jobs WHERE direction='out' AND status='queued' AND due<=? ORDER BY created LIMIT 1",(int(time.time()),)).fetchone()
  if not row:return
  i,n,digits,before,ring,after,retries,owner=row
  policy=c.execute('SELECT can_send FROM user_policy WHERE owner=?',(owner,)).fetchone()
  if policy and not policy[0]:
   c.execute("UPDATE jobs SET status='failed',detail='Destination denied: user send disabled' WHERE id=?",(i,));return
  c.execute("UPDATE jobs SET status='dispatching',stage='converting',started=?,attempts=attempts+1 WHERE id=?",(int(time.time()),i))
 try:
  assert re.fullmatch('[a-f0-9]{32}',i) and re.fullmatch('[0-9]{3,18}',n)
  prefix=settings.get('dial_prefix','')
  if not re.fullmatch(r'[0-9]{0,8}',prefix):raise ValueError('Invalid dial prefix')
  dial=prefix+n
  with db() as c:c.execute('UPDATE jobs SET dial_number=? WHERE id=?',(dial,i))
  if not re.fullmatch(r'[0-9,*#]{0,40}',digits) or not 0<=before<=60 or not 15<=ring<=180 or not 0<=after<=60 or not 0<=retries<=3:raise ValueError('Invalid fax profile')
  src=R/'docs'/i;pdf=R/'docs'/(i+'.pdf');tif=D/(i+'.tif')
  with src.open('rb') as f:magic=f.read(1024)
  if re.search(rb'%PDF-[0-9]\.[0-9]',magic):shutil.copyfile(src,pdf)
  else:run(['tiff2pdf','-o',str(pdf),str(src)])
  run(['gs','-dSAFER','-dBATCH','-dNOPAUSE','-sDEVICE=tiffg3','-r204x196','-sPAPERSIZE=a4','-dFIXEDMEDIA','-dPDFFitPage','-sOutputFile='+str(tif),str(pdf)])
 except Exception:
  with db() as c:
   c.execute("UPDATE jobs SET stage='',status=CASE WHEN attempts<=max_retries THEN 'queued' ELSE 'failed' END,due=?,detail='Conversion or policy error' WHERE id=?",(int(time.time())+120,i))
  return
 try:
  f=S/'sanefax-stage'/(i+'.call')
  # Call-file retry applies to failed call origination, never explicitly requeues SendFAX.
  dtmf=digits.replace(',','W')
  f.write_text(f'Channel: Local/{dial}@from-internal/n\nMaxRetries: 0\nRetryTime: 120\nWaitTime: {ring}\nContext: sanefax-tx\nExtension: s\nPriority: 1\nSetvar: SF_ID={i}\nSetvar: SF_NUMBER={n}\nSetvar: SF_DTMF={dtmf}\nSetvar: SF_BEFORE={before}\nSetvar: SF_AFTER={after}\n')
  with db() as c:c.execute("UPDATE jobs SET stage='dialing' WHERE id=?",(i,))
  os.rename(f,S/'outgoing'/f.name)
 except Exception:update(i,'unknown','Dispatch uncertain')
if __name__=='__main__':
 with (D/'worker.lock').open('w') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  while True:
   try:tick()
   except Exception as e:print(type(e).__name__,str(e),flush=True)
   time.sleep(3)
