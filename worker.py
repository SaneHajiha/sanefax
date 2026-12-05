import os,re,time,json,sqlite3,subprocess,shutil,fcntl,tempfile,secrets,math
from datetime import datetime

from pathlib import Path
H=Path('/var/spool/hylafax')
SMART_FLAG=Path('/etc/sanefax-smart.enabled')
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
    token=c.execute('SELECT claimed FROM fax_route_tokens WHERE job=?',(i,)).fetchone()
    if token and not token[0]:c.execute("UPDATE jobs SET detail=? WHERE id=?",('Smart route unclaimed: '+detail[:400],i))
    elif token and c.execute("SELECT 1 FROM fax_route_events WHERE job=? AND event='scan' AND detail IN ('TIMEOUT','ERROR','HANGUP')",(i,)).fetchone() and not c.execute("SELECT 1 FROM fax_route_events WHERE job=? AND event IN ('dtmf','handoff')",(i,)).fetchone():c.execute("UPDATE jobs SET detail=? WHERE id=?",('Smart IVR stopped before DTMF: '+detail[:400],i))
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
def bounded_tail(path,limit=262144):
 with path.open('rb') as f:
  f.seek(0,2);size=f.tell();f.seek(max(0,size-limit))
  data=f.read(limit).decode('utf-8','replace')
 return data.splitlines()[1:] if size>limit else data.splitlines()
def session_metrics(lines):
 dial=connect=end=None
 for line in lines:
  m=re.match(r'^(\w{3} \d{2} \d{2}:\d{2}:\d{2}\.\d+):',line)
  if not m:continue
  try:t=datetime.strptime(m[1],'%b %d %H:%M:%S.%f').replace(year=2000).timestamp()
  except ValueError:continue
  if ']: DIAL ' in line and dial is None:dial=t
  if ']: --> [7:CONNECT]' in line and dial is not None and connect is None:connect=t
  if 'SESSION END' in line:end=t
 def delta(v):
  return round(v-dial,2) if v is not None and dial is not None and 0<=v-dial<=3600 else None
 return delta(connect),delta(end)
# Class 1 HylaFAX trace uses wire-bit-order FCF bytes, not canonical printed T.30 codes.
# Restricted to frames observed in the supplied successful Class 1 SEND trace.
HDLC_FCF={0x04:'NSF',0x02:'CSI',0x01:'DIS',0xc2:'TSI',0xc1:'DCS',0x21:'CFR',0x31:'MCF',0xfd:'PPS',0xdf:'DCN'}
def decode_hdlc(trace):
 m=re.fullmatch(r'(-->|<--)\s+HDLC<(\d+):([0-9A-Fa-f ]+)>',trace)
 if not m:return None
 try:raw=bytes.fromhex(m[3])
 except ValueError:return None
 if len(raw)!=int(m[2]) or len(raw)<3 or raw[0]!=255 or raw[1] not in (0xc0,0xc8):return None
 direction='rx' if m[1]=='-->' else 'tx'
 # Incoming trace includes FCS; outgoing command trace excludes it.
 if direction=='rx' and len(raw)<5:return None
 name=HDLC_FCF.get(raw[2])
 if not name:return None
 if (direction,name) not in {('rx','NSF'),('rx','CSI'),('rx','DIS'),('tx','TSI'),('tx','DCS'),('rx','CFR'),('rx','MCF'),('tx','PPS'),('tx','DCN')}:return None
 return direction,name
def parse_session_report(lines):
 events=[];counts={'v21':0,'hdlc':0};first={};protocol={};negotiated={};remote={};pending=None;training=False
 def mark(key,t,source):
  if key not in protocol:protocol[key]=dict(time=t,count=0,source=source)
  protocol[key]['count']+=1
 def record(key,label,state,detail,stamp):
  if key not in first:
   first[key]=len(events);events.append(dict(label=label,state=state,detail=detail,time=stamp))
 for line in lines:
  m=re.match(r'^\w{3} \d{2} (\d{2}:\d{2}:\d{2}\.\d+):',line)
  if not m:continue
  t=m[1]
  # Accept raw HDLC only when the modem command sequence subsequently reports OK.
  trace=line.split(']: ',1)[-1]
  decoded=decode_hdlc(trace)
  if decoded:pending=(decoded,t)
  elif trace=='--> [2:OK]' and pending:
   (direction,name),stamp=pending
   mark(direction+'_'+name,stamp,'Class 1 HDLC + modem OK')
   record(direction+'_'+name,name,'done','HDLC · '+direction.upper(),stamp)
   pending=None
  elif re.search(r'(?:ERROR|NO CARRIER|TIMEOUT|BAD FCS|SESSION END)',trace,re.I):pending=None
  rate=re.fullmatch(r'REMOTE best rate (\d{4,5}) bit/s',trace)
  if rate and int(rate[1]) in (2400,4800,7200,9600,12000,14400,16800,19200,21600,24000,26400,28800,31200,33600):remote['max_speed']=int(rate[1])
  for prefix,key in [('NSF remote fax equipment: ','equipment'),('NSF remote station ID: ','station'),('REMOTE max ','capability'),('REMOTE format support: ','formats'),('REMOTE supports ','support'),('REMOTE best vres ','resolution')]:
   if trace.startswith(prefix):
    value=trace[len(prefix):][:160]
    if key in ('capability','support'):remote.setdefault(key,[]);remote[key]=list(dict.fromkeys(remote[key]+[value]))[:12]
    else:remote[key]=value
  train=re.fullmatch(r'SEND training at (v\.\d+) (\d+) bit/s',trace,re.I)
  if train:
   training=True;negotiated['modulation']=train[1];record('training_start','شروع آموزش مودم','done',train[0],t)
  if trace=='TRAINING succeeded' and training:
   mark('tx_TCF',t,'TRAINING succeeded (implicit TCF)')
   record('training_success','آموزش مودم','done','TRAINING succeeded',t)
   training=False
  if trace.startswith('TRAINING failed'):
   record('training_failed','آموزش مودم','failed',trace[:120],t);training=False
  if trace=='SEND begin page':record('page_begin','شروع انتقال صفحه','done','SEND begin page',t)
  if trace=='SEND end page':record('page_end','پایان انتقال صفحه','done','SEND end page',t)
  if trace.startswith('USE 2-D ') or trace.startswith('USE 1-D '):negotiated['format']=trace[4:][:80]
  frame=re.search(r'^(SEND|RECV|RECEIVE)\s+(?:(send|recv)\s+)?(?:HDLC\s+)?(DIS|DCS|TCF|CFR|FTT|MCF|EOP|MPS|EOM|DCN|DTC|PPR|RNR|RR|RTN|RTP|PPS)\b',trace,re.I)
  if frame:
   direction='tx' if (frame[2] or frame[1]).upper()=='SEND' else 'rx'
   name=frame[3].upper();key=direction+'_'+name
   if key not in protocol:mark(key,t,'explicit HylaFAX trace');record(key,name,'done','HylaFAX · '+direction.upper(),t)
  for name in ('CNG','CED'):
   if re.search(r'\b(?:detected|received|sending|sent)\s+'+name+r'\b|\b'+name+r'\s+(?:tone\s+)?(?:detected|received|sent)\b',trace,re.I):
    key='tone_'+name
    if key not in protocol:protocol[key]=dict(time=t,count=0)
    protocol[key]['count']+=1
  speed=re.search(r'(?:^|\s)(?:USE|USING)\s+([0-9]{4,5})\s+(?:bit/s|bps)\b',trace,re.I)
  if speed and int(speed[1]) in (2400,4800,7200,9600,12000,14400,16800,19200,21600,24000,26400,28800,31200,33600):negotiated['speed']=int(speed[1])
  if re.search(r'\b(?:USE|USING)\s+(?:ECM|error correction mode)\b',trace,re.I):negotiated['ecm']='on'
  if re.search(r'\b(?:USE|USING)\s+(?:non-ECM|no ECM)\b',trace,re.I):negotiated['ecm']='off'
  if ']: DIAL ' in line:record('dial','شماره‌گیری مودم','done','درخواست ATDT',t)
  elif ']: --> [7:CONNECT]' in line and 'dial' in first:record('connect','CONNECT مودم','done','اتصال مودم؛ نه پاسخ قطعی SIP',t)
  elif 'TIMEOUT: receiving HDLC frame data' in line:
   counts['hdlc']+=1;record('hdlc','دریافت HDLC','warn','پایان مهلت دریافت فریم',t)
  elif 'TIMEOUT: waiting for v.21 carrier' in line:
   counts['v21']+=1;record('v21','مذاکره V.21','warn','پایان مهلت Carrier',t)
  elif 'T.30 T1 timeout' in line:record('t1','مذاکره T.30','failed','پایان مهلت T1',t)
  elif 'SESSION END' in line:record('end','پایان نشست','done','پایان فعالیت مودم',t)
 for key in counts:
  if key in first:events[first[key]]['detail']+=' · '+str(counts[key])+' بار'
 return dict(version=3,events=sorted(events,key=lambda e:e['time']),counts=counts,protocol=protocol,negotiated=negotiated,remote=remote)
def observe(c):
 c.execute('CREATE TABLE IF NOT EXISTS fax_session_reports(job TEXT PRIMARY KEY,data TEXT NOT NULL)')
 for job,commid in c.execute("SELECT job,commid FROM fax_observations WHERE job NOT IN (SELECT job FROM fax_session_reports WHERE data LIKE ?)",('%"version": 3%',)).fetchall():
  if not re.fullmatch(r'\d{9}',commid):continue
  try:lines=bounded_tail(H/'log'/('c'+commid))
  except OSError:continue
  report=parse_session_report(lines)
  if not any(e['label']=='پایان نشست' for e in report['events']):continue
  connect,duration=session_metrics(lines)
  c.execute('INSERT OR REPLACE INTO fax_session_reports VALUES(?,?)',(job,json.dumps(report,ensure_ascii=False)))
  c.execute('UPDATE fax_observations SET connect_seconds=?,duration_seconds=? WHERE job=?',(connect,duration,job))
 # Only exact job tag + numeric job ID; no matching by destination or date.
 jobs={r[1]:(r[0],r[2],r[3],r[4]) for r in c.execute("SELECT id,engine_tag,engine_id,dial_number,status FROM jobs WHERE engine_tag!='' AND engine_id!='' AND status IN ('success','failed') AND id NOT IN (SELECT job FROM fax_observations)")}
 if not jobs:return
 try:lines=bounded_tail(H/'etc/xferfaxlog')
 except OSError:return
 for line in lines:
  f=line.split('\t')
  if len(f)<14 or f[1]!='SEND':continue
  tag=f[5].strip('"'); match=jobs.get(tag)
  if not match:continue
  i,jid,dial,status=match
  token=c.execute('SELECT token FROM fax_route_tokens WHERE job=?',(i,)).fetchone()
  if f[4]!=jid or f[7].strip('"')!=(token[0] if token else dial) or not re.fullmatch(r'ttyIAX[0-9]+',f[3]) or not re.fullmatch(r'\d{9}',f[2]):continue
  detail=f[13].lower()
  outcome='success' if status=='success' else 't1' if 't.30 t1 timeout' in detail else 'training' if 'training' in detail or 'tcf' in detail else 'failed'
  try:connect,duration=session_metrics(bounded_tail(H/'log'/('c'+f[2])))
  except OSError:connect=duration=None
  c.execute("INSERT OR IGNORE INTO fax_observations VALUES(?,?,?,?,?,?,?,?)",(i,dial,f[3],f[2],outcome,connect,duration,'xferfaxlog'))
def choose_modem(c,dial,rows):
 # Prefer alternate modem on a NEW user submission after witnessed T1 failure.
 # No automatic redial; no global configuration change.
 last=c.execute("SELECT modem,outcome FROM fax_observations WHERE dial=? ORDER BY rowid DESC LIMIT 1",(dial,)).fetchone()
 if not last:return 'localhost'
 available=sorted(set(rows))
 if last[1]=='t1':
  other=[m for m in available if m!=last[0]]
  if other:return other[0]+'@localhost'
 if last[1]=='success' and last[0] in available:return last[0]+'@localhost'
 return 'localhost'
def adaptive_plan(c,dial):
 # Only training errors justify rate reduction. T1 precedes speed negotiation.
 last=c.execute("SELECT o.outcome,p.speed FROM fax_observations o LEFT JOIN fax_plans p ON p.job=o.job WHERE o.dial=? ORDER BY o.rowid DESC LIMIT 1",(dial,)).fetchone()
 if not last:return 14400,'baseline'
 outcome,speed=last
 speed=speed if speed in (4800,7200,9600,12000,14400) else 14400
 if outcome=='training':return {14400:9600,12000:9600,9600:7200,7200:4800,4800:4800}[speed],'training'
 if outcome=='success':return speed,'known'
 if outcome=='t1':return speed,'t1'
 return speed,'baseline'
def protocol_adaptive_plan(c,dial):
 speed,reason=adaptive_plan(c,dial)
 # A successful earlier call with confirmed DIS and explicit REMOTE best rate
 # is evidence of peer capability, not a local audio-quality estimate.
 last=c.execute("SELECT o.outcome,r.data FROM fax_observations o LEFT JOIN fax_session_reports r ON r.job=o.job WHERE o.dial=? ORDER BY o.rowid DESC LIMIT 1",(dial,)).fetchone()
 if not last or last[0]!='success' or not last[1]:return speed,reason
 try:
  report=json.loads(last[1]);cap=report.get('remote',{}).get('max_speed')
  if report.get('version')!=3 or not report.get('protocol',{}).get('rx_DIS'):return speed,reason
  if cap in (4800,7200,9600,12000,14400) and cap<speed:return cap,'remote_capability'
 except (TypeError,ValueError,AttributeError):pass
 return speed,reason
def iax_user_contexts(output):
 # The CLI includes secrets: only return the two required context values.
 result={}
 for line in output.splitlines():
  f=line.split()
  if len(f)>=5 and f[0] in ('6100','6102'):
   matches=[v for v in f if v in ('from-internal','sanefax-modems')]
   if len(matches)==1:result[f[0]]=matches[0]
 return result
def smart_path_ok(run):
 users=iax_user_contexts(run('iax2 show users'))
 if set(users)!= {'6100','6102'}:return False
 for context in set(users.values()):
  out=run('dialplan show 88997000000000000@'+context)
  if context=='from-internal':
   if 'from-internal-custom' not in out or 'Goto(sanefax-smart-entry,' not in out:return False
  elif 'sanefax-smart-entry' not in out or 'SaneFax one-time route' not in out:return False
  if out.find('_88997XXXXXXXXXXXX')<0:return False
  if "'_X.'" in out and out.find("'_X.'")<out.find('_88997XXXXXXXXXXXX'):return False
 return True
def smart_ready():
 if not SMART_FLAG.exists():return False
 try:
  st=SMART_FLAG.stat()
  if st.st_uid!=0 or st.st_mode&0o022:return False
  return smart_path_ok(lambda command:subprocess.run(['asterisk','-rx',command],capture_output=True,text=True,check=True,timeout=5).stdout)
 except (OSError,subprocess.SubprocessError):return False
def route_budget(c,dial,requested,before):
 requested=max(15,min(180,int(requested)))
 # Use recent successful observations only; a failure restores full requested budget.
 rows=c.execute("SELECT outcome,connect_seconds FROM fax_observations WHERE dial=? ORDER BY rowid DESC LIMIT 5",(dial,)).fetchall()
 good=[v for outcome,v in rows if outcome=='success' and v is not None and 0<=v<=180]
 ring=min(requested,max(15,math.ceil(max(good)+15))) if good and rows[0][0]=='success' else requested
 scan=max(2,min(12,int(before)+4))
 # Prior successful voice->DTMF time is an observation, not an assumption about prompt semantics.
 history=c.execute("""SELECT b.at-a.at FROM fax_route_events a JOIN fax_route_events b ON b.job=a.job AND b.event='dtmf'
 JOIN jobs j ON j.id=a.job JOIN fax_route_tokens t ON t.job=j.id
 WHERE a.event='answer' AND j.status='success' AND j.dial_number=? AND t.digits!=''
 ORDER BY a.at DESC LIMIT 5""",(dial,)).fetchall()
 valid=[r[0] for r in history if 0<=r[0]<=20]
 if valid:scan=max(2,min(12,math.ceil(max(valid)+2)))
 return ring,scan
def make_route(c,i,target,digits,ring,scan):
 if not re.fullmatch(r'[0-9]{3,26}',target) or not re.fullmatch(r'[0-9*#]{0,20}',digits):raise ValueError('unsupported smart route')
 # Reserved prefix only in dedicated modem context. No re-use, one claim.
 for _ in range(5):
  token='88997'+str(secrets.randbelow(10**12)).zfill(12)
  if not c.execute('SELECT 1 FROM fax_route_tokens WHERE token=?',(token,)).fetchone():
   c.execute('INSERT INTO fax_route_tokens(token,job,target,digits,ring,scan,expires) VALUES(?,?,?,?,?,?,?)',(token,i,target,digits,ring,scan,int(time.time())+600))
   return token
 raise ValueError('route token allocation failed')
def tick():
 try:rows=snapshot()
 except (OSError,subprocess.SubprocessError,ValueError) as e:
  print('HylaFAX status unavailable:',type(e).__name__,flush=True);return
 sync(rows)
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('worker_heartbeat',str(int(time.time()))))
  observe(c)
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  ready=smart_ready() if SMART_FLAG.exists() else False
  c.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)',[('smart_health','ready' if ready else 'not_ready'),('smart_log_read','1' if os.access(H/'etc/xferfaxlog',os.R_OK) else '0')])
  if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone():return
  row=c.execute("SELECT id,number,dtmf,answer_wait,owner,ring_wait FROM jobs WHERE direction='out' AND status='queued' AND due<=? ORDER BY created LIMIT 1",(int(time.time()),)).fetchone()
  if not row:return
  i,n,digits,before,owner,requested_ring=row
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
  except OSError as e:
   c.execute("UPDATE jobs SET status='failed',detail=? WHERE id=?",('Document read error: '+type(e).__name__,i));return
  except subprocess.SubprocessError as e:
   c.execute("UPDATE jobs SET status='failed',detail=? WHERE id=?",('Document conversion error: '+type(e).__name__,i));return
  try:idle=re.findall(r'^Modem (ttyIAX\d+) .*Running and idle',client(['faxstat','-h','localhost','-s']),re.M)
  except (OSError,subprocess.SubprocessError):idle=[]
  host=choose_modem(c,dial,idle) if settings.get('smart_modem','1')=='1' else 'localhost'
  speed,reason=protocol_adaptive_plan(c,dial) if settings.get('smart_speed','1')=='1' else (14400,'baseline')
  tag='SF'+i
  if any(r[1]==tag for r in rows):
   c.execute("UPDATE jobs SET status='unknown',engine_tag=?,detail='No confirmed result: existing tag' WHERE id=?",(tag,i));return
  transport=dial
  if settings.get('smart_live','0')=='1' and ready:
   try:
    ring,scan=route_budget(c,dial,requested_ring,before)
    transport=make_route(c,i,settings.get('dial_prefix','')+n,digits,ring,scan)
   except ValueError:
    transport=dial
    reason='smart_safe_fallback'
  if settings.get('smart_live','0')=='1' and not ready:reason='smart_safe_fallback'
  c.execute('INSERT OR REPLACE INTO fax_plans VALUES(?,?,?,?,?)',(i,speed,0 if transport!=dial else dial.count(','),host,reason))
  c.execute("UPDATE jobs SET status='dispatching',stage='submitting',started=?,attempts=attempts+1,engine_tag=?,dial_number=? WHERE id=?",(int(time.time()),tag,dial,i))
 # Durable intent is committed before the external submission. Never re-submit on timeout/crash.
 try:
  out=client(['sendfax','-h',host,'-n','-m','-B',str(speed),'-i',tag,'-t','1','-T','1','-d',transport,str(pdf)])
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
