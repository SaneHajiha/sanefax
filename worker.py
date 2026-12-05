import os,re,time,json,sqlite3,subprocess,shutil,fcntl,tempfile
from pathlib import Path
R=Path('/var/lib/sanefax/shared'); S=Path('/var/spool/asterisk'); D=S/'sanefax-data'
def db():return sqlite3.connect(R/'fax.db',timeout=15)
def update(i,s,d='',p=0):
 with db() as c:c.execute("UPDATE jobs SET status=?,detail=?,pages=?,stage='' WHERE id=?",(s,d,p,i))
def client(args):
 with tempfile.TemporaryDirectory(prefix='sanefax-hyla-') as home:
  Path(home,'.hylarc').write_text('Host: localhost\nJobFmt: "%j|%J|%a|%P|%D|%s"\n')
  env=dict(os.environ,HOME=home,LC_ALL='C',FAXSERVER='localhost',FAXUSER='asterisk')
  return subprocess.run(args,env=env,capture_output=True,text=True,timeout=45,check=True).stdout
def parse_status(text):
 rows=[]
 for line in text.splitlines():
  f=line.split('|',5)
  if len(f)!=6 or not f[0].strip().isdigit():continue
  j,tag,state,pages,dials,detail=(x.strip() for x in f)
  if not re.fullmatch(r'\d+\s*:\s*\d+',pages) or not re.fullmatch(r'\d+\s*:\s*\d+',dials):raise ValueError('Invalid HylaFAX counters')
  rows.append((j,tag,state,int(pages.split(':')[0]),int(pages.split(':')[1]),int(dials.split(':')[0]),detail))
 return rows
def snapshot():
 active=client(['faxstat','-h','localhost','-s'])
 done=client(['faxstat','-h','localhost','-d'])
 if 'scheduler on localhost: Running' not in active or 'scheduler on localhost: Running' not in done:raise ValueError('HylaFAX scheduler unavailable')
 return parse_status(active)+parse_status(done)
def dial_string(prefix,number,digits,before):
 if not re.fullmatch(r'[0-9]{0,8}',prefix) or not re.fullmatch(r'[0-9]{3,18}',number):raise ValueError('Invalid destination')
 if not re.fullmatch(r'[0-9,*#]{0,40}',digits):raise ValueError('Invalid IVR')
 # Hayes comma pause is modem-defined, not guaranteed to equal one second.
 # Two commas as initial experimental profile for IVR; preserve explicit comma sequence.
 return prefix+number+(',,,'+digits if digits and not digits.startswith(',') else digits)
def sync(rows):
 bytag={}
 for row in rows:
  if row[1]:bytag.setdefault(row[1],[]).append(row)
 with db() as c:
  jobs=c.execute("SELECT id,engine_tag,engine_id,stage,status FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown') AND engine_tag!=''").fetchall()
 for i,tag,jid,stage,status in jobs:
  matches=bytag.get(tag,[])
  # A duplicate tag or reused job id is not automatically resolved.
  if len(matches)!=1 or (jid and matches[0][0]!=jid):
   if len(matches)>1 or (matches and jid):update(i,'unknown','No confirmed result: HylaFAX identifier conflict')
   continue
  j,_,state,pages,total,dials,detail=matches[0]
  with db() as c:
   c.execute("UPDATE jobs SET engine_id=?,engine_dials=?,pages=?,detail=? WHERE id=?",(j,dials,pages,detail[:500],i))
   if state=='D' and total>0 and pages==total:
    c.execute("UPDATE jobs SET status='success',stage='' WHERE id=?",(i,))
   elif state=='F':
    c.execute("UPDATE jobs SET status=?,stage='' WHERE id=?",('unknown' if pages else 'failed',i))
   elif state=='D':
    c.execute("UPDATE jobs SET status='unknown',stage='',detail='No confirmed result: page count mismatch' WHERE id=?",(i,))
   elif stage!='cancel_requested':
    c.execute("UPDATE jobs SET status='dispatching',stage=? WHERE id=?",('hylafax_active' if state=='R' else 'hylafax_queued',i))
  if stage=='cancel_requested' and state not in ('D','F'):
   # Remove only a job whose exact tag and ID were verified in the active snapshot.
   # Removal is not evidence that no page was received.
   try:
    client(['faxrm','-h','localhost',j])
    with db() as c:c.execute("UPDATE jobs SET status='unknown',stage='cancel_requested',detail='No confirmed result: removal requested; verify destination' WHERE id=?",(i,))
   except (OSError,subprocess.SubprocessError):pass
def tick():
 try:rows=snapshot()
 except (OSError,subprocess.SubprocessError,ValueError) as e:
  print('HylaFAX status unavailable:',type(e).__name__,flush=True);return
 sync(rows)
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('worker_heartbeat',str(int(time.time()))))
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone():return
  row=c.execute("SELECT id,number,dtmf,answer_wait,owner FROM jobs WHERE direction='out' AND status='queued' AND due<=? ORDER BY created LIMIT 1",(int(time.time()),)).fetchone()
  if not row:return
  i,n,digits,before,owner=row
  policy=c.execute('SELECT can_send FROM user_policy WHERE owner=?',(owner,)).fetchone()
  if policy and not policy[0]:
   c.execute("UPDATE jobs SET status='failed',detail='Destination denied: user send disabled' WHERE id=?",(i,));return
  if not re.fullmatch('[a-f0-9]{32}',i):return
  try:dial=dial_string(settings.get('dial_prefix',''),n,digits,before)
  except ValueError:
   c.execute("UPDATE jobs SET status='failed',detail='Conversion or policy error' WHERE id=?",(i,));return
  src=R/'docs'/i; pdf=R/'docs'/(i+'.pdf')
  # Validate/convert locally BEFORE committing submission intent.
  try:
   with src.open('rb') as f:magic=f.read(1024)
   if re.search(rb'%PDF-[0-9]\.[0-9]',magic):shutil.copyfile(src,pdf)
   else:subprocess.run(['tiff2pdf','-o',str(pdf),str(src)],check=True,timeout=90,capture_output=True)
  except (OSError,subprocess.SubprocessError):
   c.execute("UPDATE jobs SET status='failed',detail='Conversion or policy error' WHERE id=?",(i,));return
  tag='SF'+i
  if any(r[1]==tag for r in rows):
   c.execute("UPDATE jobs SET status='unknown',engine_tag=?,detail='No confirmed result: existing tag' WHERE id=?",(tag,i));return
  c.execute("UPDATE jobs SET status='dispatching',stage='submitting',started=?,attempts=attempts+1,engine_tag=?,dial_number=? WHERE id=?",(int(time.time()),tag,dial,i))
 # Durable intent is committed before the external submission. Never re-submit on timeout/crash.
 try:
  out=client(['sendfax','-h','localhost','-n','-m','-i',tag,'-t','1','-T','1','-d',dial,str(pdf)])
  ids=re.findall(r'request id is (\d+)',out,re.I)
  if len(ids)!=1:raise ValueError('Unconfirmed submission')
  with db() as c:c.execute("UPDATE jobs SET engine_id=?,stage=CASE WHEN stage='cancel_requested' THEN stage ELSE 'hylafax_queued' END WHERE id=?",(ids[0],i))
 except (OSError,subprocess.SubprocessError,ValueError):
  with db() as c:c.execute("UPDATE jobs SET status='unknown',detail='No confirmed result: HylaFAX submission uncertain' WHERE id=?",(i,))
if __name__=='__main__':
 with (D/'worker.lock').open('w') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  while True:
   try:tick()
   except Exception as e:print(type(e).__name__,str(e),flush=True)
   time.sleep(3)
