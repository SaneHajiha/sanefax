import os, re, time, uuid, secrets, hmac, sqlite3, ipaddress, csv, io, json, hashlib, subprocess
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.chart import BarChart, Reference
from openpyxl.utils import get_column_letter
from datetime import datetime
from flask import Flask, request, session, redirect, abort, send_file, render_template_string, Response, flash, get_flashed_messages
from werkzeug.security import check_password_hash, generate_password_hash
R=Path(os.environ.get('FAX_DATA_DIR','/var/lib/sanefax/shared'))
app=Flask(__name__)
app.secret_key=os.environ['FAX_SECRET']
app.config.update(PERMANENT_SESSION_LIFETIME=1800,MAX_CONTENT_LENGTH=15*1024*1024,SESSION_COOKIE_SECURE=True,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Strict')
def db():
 c=sqlite3.connect(R/'fax.db',timeout=15); c.row_factory=sqlite3.Row; return c
with db() as c:
 c.executescript("""CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,direction TEXT NOT NULL,number TEXT NOT NULL,status TEXT NOT NULL,created INTEGER NOT NULL,pages INTEGER DEFAULT 0,detail TEXT DEFAULT '',owner TEXT DEFAULT 'admin');
 CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY,password TEXT NOT NULL,role TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS contacts(id INTEGER PRIMARY KEY,name TEXT NOT NULL,number TEXT NOT NULL,owner TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,actor TEXT,action TEXT,created INTEGER);
 CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);""")
 c.execute("INSERT OR IGNORE INTO users VALUES('admin',?,'admin')",(os.environ['FAX_PASSWORD_HASH'],))
 c.executescript("""CREATE TABLE IF NOT EXISTS mailboxes(did TEXT PRIMARY KEY,label TEXT NOT NULL,owner TEXT NOT NULL REFERENCES users(name));
 CREATE TABLE IF NOT EXISTS mailbox_members(did TEXT NOT NULL,username TEXT NOT NULL,PRIMARY KEY(did,username));
 CREATE TABLE IF NOT EXISTS mailbox_numbers(did TEXT PRIMARY KEY,public_number TEXT NOT NULL DEFAULT '');
 CREATE TABLE IF NOT EXISTS notes(job TEXT PRIMARY KEY,note TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS fax_resends(parent TEXT NOT NULL, child TEXT PRIMARY KEY, actor TEXT NOT NULL, nonce TEXT UNIQUE NOT NULL, created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS fax_session_reports(job TEXT PRIMARY KEY,data TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS fax_route_tokens(token TEXT PRIMARY KEY,job TEXT UNIQUE NOT NULL,target TEXT NOT NULL,digits TEXT NOT NULL,ring INTEGER NOT NULL,scan INTEGER NOT NULL,expires INTEGER NOT NULL,claimed INTEGER NOT NULL DEFAULT 0);
 CREATE TABLE IF NOT EXISTS fax_route_events(job TEXT NOT NULL, event TEXT NOT NULL, at REAL NOT NULL, detail TEXT NOT NULL, PRIMARY KEY(job,event));
 CREATE TABLE IF NOT EXISTS fax_plans(job TEXT PRIMARY KEY, speed INTEGER NOT NULL, pause_count INTEGER NOT NULL, modem TEXT NOT NULL, reason TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS fax_observations(job TEXT PRIMARY KEY, dial TEXT NOT NULL, modem TEXT NOT NULL, commid TEXT NOT NULL, outcome TEXT NOT NULL, connect_seconds REAL, duration_seconds REAL, evidence TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS smart_routes(number TEXT NOT NULL,dtmf TEXT NOT NULL,prefix TEXT NOT NULL,wait_seconds INTEGER NOT NULL,PRIMARY KEY(number,dtmf,prefix));
 CREATE TABLE IF NOT EXISTS bale_delivery(job TEXT PRIMARY KEY,status TEXT NOT NULL,created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS document_views(job TEXT NOT NULL,viewer TEXT NOT NULL,first_seen INTEGER NOT NULL,last_seen INTEGER NOT NULL,PRIMARY KEY(job,viewer));
 CREATE TABLE IF NOT EXISTS user_policy(owner TEXT PRIMARY KEY,can_send INTEGER NOT NULL DEFAULT 1);
 CREATE TABLE IF NOT EXISTS api_keys(id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, owner TEXT NOT NULL, created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY,owner TEXT NOT NULL,job TEXT NOT NULL UNIQUE,created INTEGER NOT NULL,seen INTEGER DEFAULT 0);""")
 for col,definition in [('did',"TEXT DEFAULT ''"),('due','INTEGER DEFAULT 0'),('started','INTEGER DEFAULT 0'),('source',"TEXT DEFAULT 'SaneFax'"),('archived','INTEGER DEFAULT 0'),('reviewed','INTEGER DEFAULT 0'),('attempts','INTEGER DEFAULT 0'),('max_retries','INTEGER DEFAULT 0'),('dtmf',"TEXT DEFAULT ''"),('answer_wait','INTEGER DEFAULT 0'),('ring_wait','INTEGER DEFAULT 90'),('post_wait','INTEGER DEFAULT 0'),('document_pages','INTEGER DEFAULT 0'),('dial_number',"TEXT DEFAULT ''"),('stage',"TEXT DEFAULT ''"),('hidden','INTEGER DEFAULT 0'),('engine_id',"TEXT DEFAULT ''"),('engine_tag',"TEXT DEFAULT ''"),('engine_dials','INTEGER DEFAULT 0')]:
  if col not in [r[1] for r in c.execute('PRAGMA table_info(jobs)')]: c.execute('ALTER TABLE jobs ADD COLUMN '+col+' '+definition)
with db() as c:
 c.execute("""CREATE TABLE IF NOT EXISTS fax_profiles(owner TEXT NOT NULL, number TEXT NOT NULL, dtmf TEXT NOT NULL, answer_wait INTEGER NOT NULL, ring_wait INTEGER NOT NULL, post_wait INTEGER NOT NULL, PRIMARY KEY(owner,number))""")
def fax_options(form,owner,n):
 with db() as c:
  p=c.execute('SELECT * FROM fax_profiles WHERE owner=? AND number=?',(owner,n)).fetchone()
  defaults=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'default_%'").fetchall())
 def val(key,default):
  value=form.get(key,'')
  return value if value!='' else (p[key] if p else defaults.get('default_'+key,default))
 digits=str(val('dtmf','')).strip()
 extension=str(form.get('destination_extension','')).strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'))
 mode=form.get('route_mode','auto')
 if mode not in ('auto','direct','ivr'):abort(400)
 if extension and not re.fullmatch(r'[0-9*#]{1,20}',extension):abort(400)
 if extension and form.get('dtmf','').strip():abort(400,description='فقط یکی از شماره داخلی یا رشته DTMF را وارد کنید.')
 if mode=='direct':
  if extension or form.get('dtmf','').strip():abort(400,description='برای شماره داخلی، مسیر مستقیم را انتخاب نکنید.')
  digits=''
 elif extension:digits=extension
 elif mode=='ivr' and not digits:abort(400,description='برای مسیر IVR شماره داخلی یا DTMF لازم است.')
 if not re.fullmatch(r'[0-9,*#]{0,40}',digits) or (digits and not any(x.isdigit() or x in '*#' for x in digits)):abort(400)
 try:before=int(val('answer_wait',0));ring=int(val('ring_wait',90));after=int(val('post_wait',0))
 except (ValueError,TypeError):abort(400)
 if extension and not form.get('answer_wait'):
  before=int(defaults.get('default_ivr_wait',2))
 if digits and not form.get('answer_wait') and not p:
  with db() as c:
   prefix=c.execute("SELECT value FROM settings WHERE key='dial_prefix'").fetchone()
   learned=c.execute("SELECT wait_seconds FROM smart_routes WHERE number=? AND dtmf=? AND prefix=?",(n,digits,prefix[0] if prefix else '')).fetchone()
  if learned:before=learned[0]
 if not 0<=before<=60 or not 15<=ring<=180 or not 0<=after<=60:abort(400,description='مقادیر مکث یا انتظار پاسخ خارج از محدوده است.')
 return digits,before,ring,after
def send_defaults():
 with db() as c:s=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'default_%'").fetchall())
 return {k:int(s.get('default_'+k,v)) for k,v in [('answer_wait',0),('ring_wait',90),('post_wait',0),('retries',2),('delay',0),('ivr_wait',2)]}
@app.post('/defaults')
def defaults_save():
 if session['role']!='admin':abort(403)
 vals={}
 for k,lo,hi in [('answer_wait',0,60),('ring_wait',15,180),('post_wait',0,60),('retries',0,3),('delay',0,10080),('ivr_wait',0,60)]:
  try:v=int(request.form.get(k,send_defaults()[k]))
  except (ValueError,KeyError):abort(400)
  if not lo<=v<=hi:abort(400)
  vals['default_'+k]=str(v)
 with db() as c:
  c.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)',vals.items());audit(c,'send defaults changed')
 return redirect('/?tab=settings')
@app.template_filter('datefa')
def datefa(n):
 try:return datetime.fromtimestamp(int(n)).strftime('%Y/%m/%d — %H:%M')
 except (ValueError,TypeError,OverflowError):return '—'
@app.post('/jobs/bulk')
def bulk_jobs():
 ids=list(dict.fromkeys(request.form.getlist('job')))
 action=request.form.get('action')
 if action not in ('trash','restore') or request.form.get('confirm')!='yes' or not 1<=len(ids)<=1000 or any(not re.fullmatch('[a-f0-9]{32}',i) for i in ids):abort(400)
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  for i in ids:
   r=valid_job(c,i)
   if r['status'] in ('queued','dispatching','unknown') or bool(r['hidden'])!=(action=='restore'):abort(409)
  for i in ids:c.execute('UPDATE jobs SET hidden=?,archived=0 WHERE id=?',(int(action=='trash'),i))
  audit(c,'bulk '+action+' count='+str(len(ids)))
 flash(str(len(ids))+(' سند به سطل زباله منتقل شد.' if action=='trash' else ' سند بازگردانده شد.'),'success')
 return return_list('/')
@app.get('/assets/bulk.js')
def bulk_script():
 return Response("""(()=>{const form=document.querySelector('#bulk-form');if(!form)return;
 const boxes=()=>[...document.querySelectorAll('input[data-bulk-job]:not(:disabled)')];
 function update(){const all=boxes(),n=all.filter(x=>x.checked).length,master=document.querySelector('#bulk-master');
 if(master){master.checked=all.length>0&&n===all.length;master.indeterminate=n>0&&n<all.length;}
 document.querySelector('#bulk-count').textContent=n.toLocaleString('fa-IR')+' سند انتخاب شده';
 form.querySelector('button').disabled=n===0;}
 document.addEventListener('change',e=>{if(e.target.id==='bulk-master')boxes().forEach(x=>x.checked=e.target.checked);if(e.target.id==='bulk-master'||e.target.matches('[data-bulk-job]'))update();});
 form.addEventListener('submit',e=>{const n=boxes().filter(x=>x.checked).length;if(!n||!window.confirm(n+' سند انتخاب شده است. ادامه می‌دهید؟'))e.preventDefault();});
 new MutationObserver(update).observe(document.querySelector('[data-live-region="table"]'),{childList:true,subtree:true});update();})();""",mimetype='application/javascript')
@app.post('/job/<i>/hide')
def hide_job(i):
 with db() as c:
  r=valid_job(c,i)
  if r['status'] in ('queued','dispatching','unknown'):abort(409)
  c.execute('UPDATE jobs SET hidden=?,archived=0 WHERE id=?',(0 if r['hidden'] else 1,i));audit(c,'hide '+i)
 return return_list('/?tab=trash' if r['hidden'] else '/')
def list_url(value='',fallback='/'):
 from urllib.parse import urlsplit,parse_qs,urlencode
 if not value or len(value)>2048 or any(ord(x)<32 for x in value) or '\\' in value:return fallback
 p=urlsplit(value)
 if p.scheme or p.netloc or p.path!='/' or p.fragment:return fallback
 tab=parse_qs(p.query).get('tab',['dashboard'])[0]
 return ('/?'+urlencode([(k,v) for k,values in parse_qs(p.query,keep_blank_values=True).items() if k!='_live' for v in values]) if p.query else '/') if tab in ('dashboard','inbox','sent','queue','failed','archive','trash','settings','account','notices','integration','admin','lines') else fallback
@app.context_processor
def navigation():
 return {'list_return':list_url(request.args.get('back','') if request.path.startswith('/job/') else request.full_path),'bale_configured':False}
def return_list(fallback='/'):
 return redirect(list_url(request.form.get('back',''),fallback))
def valid_job(c,i):
 if not re.fullmatch('[a-f0-9]{32}',i):abort(404)
 r=c.execute("SELECT * FROM jobs WHERE id=? AND (?='admin' OR (direction='out' AND owner=?) OR (direction='in' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members mm WHERE mm.did=jobs.did AND mm.username=?))))",(i,session['role'],session['user'],session['user'],session['user'])).fetchone()
 if not r:abort(404)
 return r
def resend_source(c,i):
 r=valid_job(c,i)
 if r['direction']!='out' or r['source']!='SaneFax' or r['status'] not in ('failed','cancelled','success'):abort(409)
 if r['status']=='failed' and (r['pages'] or 0)>0:abort(409,description='بخشی از سند منتقل شده است؛ ابتدا با مقصد هماهنگ کنید.')
 p=R/'docs'/i
 if not p.is_file():abort(404)
 return r,p
@app.get('/job/<i>/resend')
def resend_form(i):
 check_send_permission(session['user'])
 with db() as c:r,p=resend_source(c,i)
 return render_template_string(BASE+RESEND,r=r,nonce=secrets.token_hex(16))
@app.post('/job/<i>/resend')
def resend_submit(i):
 check_send_permission(session['user'])
 nonce=request.form.get('nonce','')
 if not re.fullmatch('[a-f0-9]{32}',nonce) or request.form.get('confirm')!='yes':abort(400)
 new=uuid.uuid4().hex;dest=R/'docs'/new
 try:
  with db() as c:
   c.execute('BEGIN IMMEDIATE')
   r,p=resend_source(c,i)
   existing=c.execute('SELECT child FROM fax_resends WHERE parent=? AND actor=? AND nonce=?',(i,session['user'],nonce)).fetchone()
   if existing:return redirect('/job/'+existing[0],code=303)
   if c.execute("SELECT 1 FROM fax_resends f JOIN jobs j ON j.id=f.child WHERE f.parent=? AND j.status IN ('queued','dispatching','unknown')",(i,)).fetchone():abort(409,description='ارسال مجدد قبلی هنوز تعیین تکلیف نشده است.')
   if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status='unknown' AND number=?",(r['number'],)).fetchone():abort(409,description='نتیجه ارسال قبلی نامشخص است.')
   n=request.form.get('number','').strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'))
   if not number(n):abort(400)
   digits=request.form.get('dtmf','').strip()
   if not re.fullmatch(r'[0-9,*#]{0,40}',digits) or (digits and not any(x.isdigit() or x in '*#' for x in digits)):abort(400)
   try:before,ring,after,retries=[int(request.form[k]) for k in ('answer_wait','ring_wait','post_wait','retries')]
   except (ValueError,KeyError):abort(400)
   if not 0<=before<=60 or not 15<=ring<=180 or not 0<=after<=60 or not 0<=retries<=3:abort(400)
   import shutil
   with p.open('rb') as src,dest.open('xb') as dst:shutil.copyfileobj(src,dst);dst.flush();os.fsync(dst.fileno())
   now=int(time.time())
   c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(new,'out',n,'queued',now,session['user'],now,retries,digits,before,ring,after,r['document_pages']))
   c.execute('INSERT INTO fax_resends VALUES(?,?,?,?,?)',(i,new,session['user'],nonce,now))
   audit(c,'manual resend '+i+' -> '+new)
 except Exception:
  dest.unlink(missing_ok=True)
  raise
 flash('ارسال مجدد با پرونده مستقل در صف قرار گرفت.','success')
 return redirect('/job/'+new,code=303)
RESEND="""<main><section><a href="/job/{{r.id}}">بازگشت به پرونده</a><h1>ارسال مجدد فکس</h1><p>فایل و تنظیمات قبلی آماده‌اند؛ فقط در صورت نیاز تغییر دهید.</p><div class="note">قبل از ارسال، از وضعیت دریافت مقصد مطمئن شوید. ارسال موفق قبلی ممکن است دوباره دریافت شود. این درخواست یک پرونده مستقل ایجاد می‌کند.</div><form method="post" action="/job/{{r.id}}/resend"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="nonce" value="{{nonce}}"><div class="formgrid"><div><label>شماره مقصد</label><input name="number" value="{{r.number}}" required></div><div><label>داخلی / DTMF</label><input name="dtmf" value="{{r.dtmf or ''}}"></div><div><label>مکث قبل از داخلی (ثانیه)</label><input type="number" name="answer_wait" min="0" max="60" value="{{r.answer_wait}}" required></div><div><label>انتظار پاسخ (ثانیه)</label><input type="number" name="ring_wait" min="15" max="180" value="{{r.ring_wait}}" required></div><div><label>مکث بعد از داخلی</label><input type="number" name="post_wait" min="0" max="60" value="{{r.post_wait}}" required></div><div><label>تلاش پیش از شماره‌گیری</label><input type="number" name="retries" min="0" max="3" value="{{r.max_retries}}" required></div></div><p>سند قبلی · {{r.document_pages or '—'}} صفحه</p><label><input type="checkbox" name="confirm" value="yes" required> ارسال مجدد را تایید می‌کنم.</label><button>ارسال مجدد همین سند</button></form></section></main>"""
@app.post('/job/<i>/note')
def job_note(i):
 with db() as c:
  valid_job(c,i)
  c.execute('INSERT OR REPLACE INTO notes VALUES(?,?)',(i,request.form.get('note','')[:2000]));audit(c,'note '+i)
 return redirect('/job/'+i+'?back='+__import__('urllib.parse',fromlist=['quote']).quote(list_url(request.form.get('back','')),safe=''))
@app.post('/job/<i>/archive')
def job_archive(i):
 with db() as c:
  r=valid_job(c,i)
  if r['status'] in ('queued','dispatching','unknown'):abort(409)
  c.execute('UPDATE jobs SET archived=? WHERE id=?',(0 if r['archived'] else 1,i));audit(c,'archive '+i)
 return return_list('/?tab=archive')
def build_timeline(events,report,created):
 from datetime import timedelta
 labels={'dial':('مجوز شماره‌گیری','مصرف مجوز یک‌بارمصرف'),'answer':('پاسخ مسیر','پاسخ مسیر Asterisk'),'scan':('روش IVR',''),'dtmf':('ارسال DTMF','اجرای داخلی تنظیم‌شده'),'handoff':('تحویل به مودم','بازگشت زیرروال'),'hangup':('پایان پایش صوت','شمارنده احتمالی CED'),'dial_end':('نتیجه مسیر','')}
 rows=[]
 for e in events:
  label,desc=labels.get(e['event'],(e['event'],''))
  stamp=datetime.fromtimestamp(e['at'])
  rows.append(dict(sort=e['at'],time=stamp.strftime('%H:%M:%S.%f')[:-4],label=label,detail=desc+' · '+e['detail'],state='warn' if e['event']=='scan' and e['detail'] in ('TIMEOUT','ERROR','HANGUP') else 'done'))
 base=datetime.fromtimestamp(created).replace(hour=0,minute=0,second=0,microsecond=0)
 for e in report.get('events',[]):
  try:
   t=datetime.strptime(e['time'],'%H:%M:%S.%f')
   stamp=base.replace(hour=t.hour,minute=t.minute,second=t.second,microsecond=t.microsecond)
   if stamp.timestamp()<created-43200:stamp+=timedelta(days=1)
   rows.append(dict(e,sort=stamp.timestamp()))
  except (ValueError,TypeError,KeyError):continue
 return sorted(rows,key=lambda x:x['sort'])
def protocol_summary(report,events,r):
 frames=report.get('protocol',{});neg=report.get('negotiated',{})
 result=[]
 for key,label,description in [('tone_CNG','CNG · 1100 Hz','بوق تماس فرستنده'),('tone_CED','CED · 2100 Hz','بوق پاسخ گیرنده'),('rx_DIS','DIS','قابلیت‌های گیرنده'),('tx_DCS','DCS','انتخاب پارامترها'),('tx_TCF','TCF','آزمون کیفیت ارتباط'),('rx_CFR','CFR','آمادگی گیرنده'),('rx_MCF','MCF','تایید دریافت صفحه')]:
  data=frames.get(key);state='done' if data else 'pending';detail=(data['time']+' · '+str(data['count'])+' رخداد · '+data.get('source','گزارش مودم')) if data else 'شاهد صریح ثبت نشده'
  if key=='tone_CED' and not data and events.get('hangup','').isdigit() and int(events['hangup'])>0:state='warn';detail='فرکانس احتمالی: '+events['hangup']
  result.append(dict(label=label,description=description,state=state,detail=detail))
 result.extend([dict(label='سرعت واقعی',description='مقدار گزارش‌شده مودم',state='done' if neg.get('speed') else 'pending',detail=str(neg.get('speed','نامشخص'))+' bps' if neg.get('speed') else 'نامشخص'),dict(label='ECM',description='تصحیح خطا',state='done' if neg.get('ecm') else 'pending',detail=neg.get('ecm','نامشخص')),dict(label='RTP / Jitter',description='نیازمند نمونه‌برداری رسانه مرتبط با تماس',state='pending',detail='اندازه‌گیری نشده'),dict(label='Ringback',description='بوق برگشت تماس',state='pending',detail='اندازه‌گیری نشده'),dict(label='انتقال صفحه',description='نتیجه تاییدشده HylaFAX',state='done' if r['status']=='success' else 'failed' if r['status']=='failed' else 'pending',detail=str(r['pages'])+' صفحه')])
 return result
def diagnosis_history(c,r):
 # Historical evidence, not a live health probe. Never expose other users' numbers or documents.
 # Compare exact dial strings, including IVR and prefix; only completed observed SaneFax jobs.
 end=max(int(r['created']),0)
 # Use current record and earlier submissions only, including identical second timestamps.
 rows=c.execute("""SELECT o.modem,o.outcome,o.dial,j.status,j.number,j.created,j.id
 FROM fax_observations o JOIN jobs j ON j.id=o.job
 WHERE j.direction='out' AND j.source='SaneFax' AND j.created BETWEEN ? AND ?
 AND j.status IN ('success','failed') ORDER BY j.created DESC LIMIT 2000""",(max(0,end-7*86400),end)).fetchall()
 same=[x for x in rows if r['dial_number'] and x['dial']==r['dial_number'] and x['outcome']=='t1' and x['status']=='failed']
 other=[x for x in rows if x['number']!=r['number'] and x['status']=='success' and x['outcome']=='success']
 return dict(t1_count=len(same),modem_count=len({x['modem'] for x in same if x['modem']}),other_success=len(other))
def diagnose_fax(r,report,events,history,observation=None):
 status=r['status'];detail=(r['detail'] or '').lower();pages=int(r['pages'] or 0)
 frames=report.get('protocol',{});counts=report.get('counts',{});stages=report.get('events',[])
 def stage(label,state,desc):return dict(label=label,state=state,detail=desc)
 def result(code,title,summary,location,certainty,action,technical):
  return dict(code=code,title=title,summary=summary,location=location,certainty=certainty,action=action,technical=technical,checks=checks,history=history)
 checks=[]
 if status=='success':
  checks=[stage('نتیجه انتقال','done',str(pages)+' صفحه تایید شده توسط موتور'),stage('پاسخ دیجیتال گیرنده','done' if frames.get('rx_DIS') else 'pending','DIS ثبت شده' if frames.get('rx_DIS') else 'گزارش مستقل DIS موجود نیست')]
  return result('SUCCESS','سند با موفقیت ارسال شد','موتور فکس انتقال سند را تایید کرده است.','انتقال موفق','نتیجه انتقال تایید شده','نیازی به ارسال مجدد نیست.','موفقیت این نشست سلامت دائمی سرور یا مقصد را تضمین نمی‌کند.')
 if status=='unknown':
  return result('UNKNOWN','نتیجه ارسال نامشخص است','تایید قابل اعتماد از نتیجه انتقال در دسترس نیست.','نامشخص','نتیجه نامشخص','تا تعیین تکلیف با مدیر سیستم یا گیرنده تماس بگیرید؛ مجدداً ارسال نکنید.','وضعیت HylaFAX و کانال‌های فعال و شناسه ارسال بررسی شود.')
 if status!='failed':return None
 if pages>0:
  checks=[stage('صفحات منتقل‌شده','warn',str(pages)+' صفحه')]
  return result('PARTIAL','انتقال ناقص سند','بخشی از سند منتقل شده است.','مرحله انتقال صفحات','انتقال جزئی تایید شده','پیش از ارسال مجدد تعداد صفحات دریافتی را از مقصد استعلام کنید.','از ارسال مجدد خودکار جلوگیری شود؛ احتمال تکرار صفحات وجود دارد.')
 if 'destination denied' in detail:
  return result('POLICY','ارسال مجاز نیست','سیاست دسترسی مانع ارسال شده است.','سامانه محلی','علت گزارش‌شده','با مدیر سیستم تماس بگیرید.','مجوز ارسال کاربر و سیاست مقصد بررسی شود.')
 if any(x in detail for x in ('document read error','document conversion error','conversion or policy error')):
  return result('DOCUMENT','آماده‌سازی سند انجام نشد','موتور در مرحله آماده‌سازی فایل با خطا روبرو شده است.','سامانه محلی / فایل','مرحله گزارش‌شده','فایل را بررسی و در صورت نیاز PDF سالم دیگری انتخاب کنید.','مجوز فایل، فضای ذخیره‌سازی و ابزار تبدیل بررسی شود.')
 if (events.get('scan') in ('TIMEOUT','ERROR','HANGUP') and r['dtmf'] and not events.get('dtmf')) or 'smart ivr stopped before dtmf' in detail:
  return result('IVR','مسیر داخلی فکس کامل نشد','ارسال داخلی IVR تایید نشده است.','مسیر IVR','مرحله شکست مشخص','شماره داخلی و مکث پس از پاسخ را بررسی کنید.','اشغال مقصد از این شواهد قابل اثبات نیست.')
 if any(x in detail for x in ('smart route unclaimed','smart modem context not verified','smart prerequisites:','unsupported smart route')):
  return result('LOCAL_ROUTE','مسیر ارسال محلی آماده نیست','مسیر داخلی سامانه تایید نشده است.','سامانه محلی','مرحله گزارش‌شده','با مدیر سیستم تماس بگیرید.','سلامت مسیر هوشمند، مجوز یک‌بارمصرف و Dialplan بررسی شود.')
 checks.append(stage('شماره‌گیری مودم','done' if any(x.get('label')=='شماره‌گیری مودم' for x in stages) else 'pending','رویداد ATDT' if any(x.get('label')=='شماره‌گیری مودم' for x in stages) else 'شاهد موجود نیست'))
 checks.append(stage('پاسخ مسیر','done' if events.get('answer') else 'pending','پاسخ Asterisk ثبت شده؛ نه تایید دستگاه فکس' if events.get('answer') else 'شاهد مستقل موجود نیست'))
 checks.append(stage('سابقه ارسال به سایر مقصدها','done' if history['other_success'] else 'pending',str(history['other_success'])+' ارسال موفق مشاهده‌شده در هفت روز قبل' if history['other_success'] else 'شاهد موفق اخیر موجود نیست'))
 checks.append(stage('بوق پاسخ فکس','done' if frames.get('tone_CED') else 'warn' if events.get('hangup','').isdigit() and int(events['hangup'])>0 else 'pending','گزارش صریح مودم' if frames.get('tone_CED') else 'فقط فرکانس احتمالی؛ نه تایید CED' if events.get('hangup','').isdigit() and int(events['hangup'])>0 else 'اندازه‌گیری نشده'))
 checks.append(stage('دریافت DIS','done' if frames.get('rx_DIS') else 'pending','فریم قابلیت گیرنده ثبت شده' if frames.get('rx_DIS') else 'شاهد معتبر ثبت نشده'))
 checks.append(stage('کیفیت صوت و RTP','pending','اندازه‌گیری مستقل انجام نشده'))
 if ('t.30 t1 timeout' in detail or 't30 t1 timeout' in detail or (observation and observation['outcome']=='t1')) and not frames.get('rx_DIS'):
  checks.append(stage('مذاکره اولیه','failed','T1 / HDLC: '+str(counts.get('hdlc',0))+' / V.21: '+str(counts.get('v21',0))))
  repeated=history['modem_count']>=2 and history['t1_count']>=2 and history['other_success']>0
  return result('PRE_DIS','پاسخ دیجیتال دستگاه فکس مقصد دریافت نشد','تماس به مرحله مذاکره اولیه رسیده اما انتقال صفحه آغاز نشده است.','مقصد یا مسیر صوتی مشترک محتمل‌تر؛ خرابی قطعی مشخص نیست' if repeated else 'دستگاه مقصد، مسیر صوتی یا مودم محلی','مرحله شکست مشخص؛ محل خرابی غیرقطعی','از آماده‌به‌کار بودن فکس مقصد مطمئن شوید. در صورت تکرار، مدیر شبکه مسیر صوتی و خط مخابراتی را بررسی کند.','شکست T1 پیش از DIS؛ کاهش سرعت به تنهایی توجیه ندارد. '+('شکست مشابه روی چند مودم و موفقیت سایر مقصدها ثبت شده؛ این شواهد خرابی عمومی را کمتر محتمل می‌کند، نه اینکه سرور را قطعا تبرئه کند.' if repeated else 'برای تفکیک مقصد از مسیر محلی، آزمون مسیر عادی HylaFAX یا خط مستقل لازم است.'))
 if any(x in detail for x in ('training','tcf')) or any(x.get('label')=='آموزش مودم' and x.get('state')=='failed' for x in stages):
  return result('TRAINING','آموزش مودم ناموفق بود','تنظیم ارتباط برای انتقال سند به نتیجه نرسیده است.','کیفیت مسیر یا سازگاری دو مودم','مرحله گزارش‌شده','با مقصد هماهنگ کنید؛ مدیر می‌تواند سرعت پایین‌تر را برای ارسال جدید آزمایش کند.','پروفایل تطبیقی در شکست آموزش می‌تواند سقف سرعت را کاهش دهد؛ کیفیت RTP هنوز اندازه‌گیری نشده است.')
 if 'ecm' in detail and any(x in detail for x in ('fail','error','timeout','exceed')):
  return result('ECM','تصحیح خطای انتقال ناموفق بود','موتور خطای انتقال در مرحله ECM گزارش کرده است.','مسیر انتقال / گیرنده','علت گزارش‌شده','قبل از ارسال دوباره، وضعیت دریافت را با مقصد بررسی کنید.','کیفیت رسانه و گزارش‌های ECM بررسی شوند؛ ECM خودکار غیرفعال نشود.')
 if any(x in detail for x in ('no mcf','missing mcf','mcf timeout','no response to eop','no response to mps')):
  return result('MCF','تایید دریافت صفحه نرسید','ممکن است گیرنده داده را دریافت کرده باشد ولی تایید نهایی ثبت نشده است.','تایید دریافت','نتیجه دریافت غیرقطعی','قبل از ارسال دوباره حتماً از مقصد استعلام کنید.','MCF یا پاسخ پس از صفحه بررسی شود؛ صفر صفحه ثبت‌شده، نبود دریافت را ثابت نمی‌کند.')
 if any(x in detail for x in ('modem failure','modem error','cannot open modem','no modem available')):
  return result('MODEM','اختلال مودم محلی گزارش شده','موتور نتوانسته از مودم به‌درستی استفاده کند.','سامانه محلی','علت گزارش‌شده','با مدیر سیستم تماس بگیرید.','وضعیت iaxmodem و faxstat و گزارش سرویس‌ها بررسی شود.')
 if events.get('dial_end')=='BUSY' or ('busy' in detail and not events.get('answer')):
  return result('BUSY','موتور وضعیت اشغال گزارش کرده است','مسیر تماس با وضعیت اشغال خاتمه یافته؛ وضعیت فیزیکی خط مقصد مستقل تایید نشده است.','مسیر تماس','علت گزارش‌شده','آماده بودن خط مقصد را بررسی کنید.','اگر تکرار شد، علت SIP و Dialstatus بررسی شود.')
 if any(x in detail for x in ('no answer','noanswer','no-answer')):
  return result('NO_ANSWER','پاسخ تماس دریافت نشد','موتور عدم پاسخ را گزارش کرده است.','مسیر تماس یا مقصد','علت گزارش‌شده','شماره و آماده‌به‌کار بودن دستگاه مقصد را بررسی کنید.','مسیر خروجی و سیگنال پاسخ بررسی شود.')
 if any(x in detail for x in ('congestion','chanunavail','unavailable')):
  return result('ROUTE','مسیر تماس در دسترس نبود','مسیر خروجی یا مقصد در دسترس گزارش نشده است.','مسیر تماس','علت گزارش‌شده','با مدیر سیستم تماس بگیرید.','ترانک و پاسخ SIP و Outbound Route بررسی شوند.')
 if any(x in detail for x in ('no carrier','no fax tone','no fax','no ced')):
  return result('NO_CARRIER','سیگنال معتبر فکس دریافت نشد','موتور عدم دریافت سیگنال فکس را گزارش کرده است.','مقصد یا مسیر صوتی','محل خرابی غیرقطعی','دستگاه مقصد و داخلی IVR را بررسی کنید.','وجود صوت و کیفیت مسیر بررسی شود.')
 return result('UNCLASSIFIED','علت دقیق شکست هنوز مشخص نیست','گزارش موتور برای انتساب خرابی کافی نیست.','نامشخص','شواهد ناکافی','با مدیر سیستم تماس بگیرید و پیش از ارسال مجدد وضعیت دریافت را بررسی کنید.','گزارش خام HylaFAX و Asterisk برای تعیین علت لازم است.')
@app.get('/job/<i>')
def job_detail(i):
 with db() as c:
  r=valid_job(c,i)
  n=c.execute('SELECT note FROM notes WHERE job=?',(i,)).fetchone()
  mailbox_info=c.execute("SELECT b.label,COALESCE(n.public_number,'') AS public_number FROM mailboxes b LEFT JOIN mailbox_numbers n ON n.did=b.did WHERE b.did=?",(r['did'],)).fetchone()
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  blocked=bool(c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown') AND id<>?",(i,)).fetchone())
  route=c.execute('SELECT ring,scan,claimed FROM fax_route_tokens WHERE job=?',(i,)).fetchone()
  events=c.execute('SELECT event,at,detail FROM fax_route_events WHERE job=? ORDER BY at,event',(i,)).fetchall()
  plan=c.execute('SELECT * FROM fax_plans WHERE job=?',(i,)).fetchone()
  observation=c.execute('SELECT * FROM fax_observations WHERE job=?',(i,)).fetchone()
  session_report={}
  if observation:
   try:
    report=c.execute('SELECT data FROM fax_session_reports WHERE job=?',(i,)).fetchone()
    if report:session_report=json.loads(report[0])
   except (sqlite3.Error,ValueError):pass
  history=diagnosis_history(c,r) if r['direction']=='out' else {}
  views=c.execute('SELECT viewer,first_seen,last_seen FROM document_views WHERE job=? AND (?=\'admin\' OR viewer=?)',(i,session['role'],session['user'])).fetchall()
 event_details={e['event']:e['detail'] for e in events}
 timeline=build_timeline(events,session_report,r['created'])
 protocol=protocol_summary(session_report,event_details,r)
 diagnosis=diagnose_fax(r,session_report,event_details,history,observation) if r['direction']=='out' else None
 reason=queue_reason(r,settings,blocked)
 if r['status']=='failed' and event_details.get('scan') in ('TIMEOUT','ERROR','HANGUP') and not any(k in event_details for k in ('dtmf','handoff')):reason=failure_help('Smart IVR stopped before DTMF')
 return render_template_string(BASE+DETAIL,r=r,note=n[0] if n else '',has_pdf=bool(pdf_path(i)),reason=reason,observation=observation,plan=plan,route=route,events=events,session_report=session_report,timeline=timeline,protocol=protocol,diagnosis=diagnosis,mailbox_info=mailbox_info,views=views,bale_configured=bool(settings.get('bale_token') and settings.get('bale_chat')))
def upload_kind(p):
 with p.open('rb') as f:head=f.read(1024)
 if re.search(rb'%PDF-[0-9]\.[0-9]',head):return 'pdf'
 if head.startswith((b'II*\0',b'MM\0*',b'II+\0',b'MM\0+')):return 'tiff'
 return ''
def pdf_from_pages(p,pages):
 if not pages:abort(400,description='سند خالی است.')
 tmp=p.with_name(p.name+'.normalized')
 try:
  pages[0].save(tmp,format='PDF',resolution=150,save_all=True,append_images=pages[1:])
  os.replace(tmp,p)
 finally:
  tmp.unlink(missing_ok=True)
 return len(pages)

def image_document(p):
 from PIL import Image,ImageOps
 import warnings
 pages=[]
 with warnings.catch_warnings():
  warnings.simplefilter('error',Image.DecompressionBombWarning)
  with Image.open(p) as im:
   if im.format not in ('JPEG','PNG','TIFF','BMP','WEBP','GIF','ICO'):abort(400,description='فرمت تصویر پشتیبانی نمی‌شود.')
   frames=im.n_frames if im.format=='TIFF' else 1
   if frames>20:abort(400,description='حداکثر ۲۰ صفحه تصویر مجاز است.')
   for frame in range(frames):
    im.seek(frame)
    if im.width*im.height>25000000:abort(400,description='ابعاد تصویر بیش از حد مجاز است.')
    img=ImageOps.exif_transpose(im).convert('RGBA')
    img.thumbnail((1120,1634))
    page=Image.new('RGB',(1240,1754),'white')
    page.paste(img,((1240-img.width)//2,(1754-img.height)//2),img)
    pages.append(page.convert('L'))
 return pdf_from_pages(p,pages)

def text_font():
 candidates=[Path('/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf'),Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),Path('/usr/share/fonts/dejavu/DejaVuSans.ttf')]
 candidates.extend(Path('/usr/share/fonts').rglob('DejaVuSans.ttf'))
 return next((str(x) for x in candidates if x.is_file()),None)
def text_document(text,p):
 from PIL import Image,ImageDraw,ImageFont,features
 if not text.strip() or len(text)>12000:abort(400,description='متن باید بین ۱ تا ۱۲۰۰۰ نویسه باشد.')
 if not features.check_feature('raqm'):abort(400,description='موتور چیدمان فارسی روی سرور نصب نیست؛ مدیر باید Pillow با RAQM نصب کند.')
 fontpath=text_font()
 if not fontpath:abort(400,description='فونت فارسی DejaVu Sans روی سرور نصب نیست. مدیر باید بسته dejavu-sans-fonts را نصب کند.')
 font=ImageFont.truetype(fontpath,34,layout_engine=ImageFont.Layout.RAQM)
 pages=[];page=Image.new('L',(1240,1754),255);draw=ImageDraw.Draw(page);y=85
 def rtl(s):
  import unicodedata
  return next((unicodedata.bidirectional(c) in ('R','AL') for c in s if unicodedata.bidirectional(c) in ('L','R','AL')),False)
 def line(s,right):
  nonlocal page,draw,y
  if y>1650:
   pages.append(page)
   if len(pages)>=20:abort(400,description='متن بیش از ۲۰ صفحه است.')
   page=Image.new('L',(1240,1754),255);draw=ImageDraw.Draw(page);y=85
  draw.text((1155 if right else 85,y),s,font=font,fill=0,anchor='rt' if right else 'lt',direction='rtl' if right else 'ltr')
  y+=54
 for paragraph in text.replace('\r\n','\n').replace('\r','\n').expandtabs(4).split('\n'):
  right=rtl(paragraph);current=''
  for word in paragraph.split(' '):
   candidate=(current+' '+word).lstrip(' ')
   if draw.textlength(candidate,font=font,direction='rtl' if right else 'ltr')<=1070:current=candidate;continue
   if current:line(current,right);current=''
   for ch in word:
    if draw.textlength(current+ch,font=font,direction='rtl' if right else 'ltr')>1070:
     line(current,right);current=''
    current+=ch
  line(current,right)
 pages.append(page)
 return pdf_from_pages(p,pages)

def save_upload(f,p):
 try:
  f.stream.seek(0)
  with p.open('xb') as out:f.save(out)
  kind=upload_kind(p)
  if kind=='pdf':
   from pypdf import PdfReader
   reader=PdfReader(p,strict=False)
   if reader.is_encrypted:abort(400,description='فایل PDF رمزگذاری شده است. ابتدا یک نسخه بدون رمز تهیه کنید.')
   pages=len(reader.pages)
   if not pages:abort(400,description='فایل PDF هیچ صفحه قابل خواندنی ندارد.')
   return pages
  if Path(f.filename or '').suffix.lower()=='.txt' and not kind:
   raw=p.read_bytes()
   if len(raw)>48000:abort(400,description='فایل متن بیش از حد بزرگ است.')
   try:text=raw.decode('utf-8-sig')
   except UnicodeError:abort(400,description='فایل متن باید UTF-8 باشد.')
   if '\x00' in text:abort(400,description='فایل متن معتبر نیست.')
   return text_document(text,p)
  return image_document(p)
 except Exception as e:
  p.unlink(missing_ok=True)
  from werkzeug.exceptions import HTTPException
  if isinstance(e,HTTPException):raise
  abort(400,description='خواندن سند ناموفق بود. فایل را با PDF Reader باز کنید و در صورت نیاز نسخه PDF جدید ذخیره کنید.')
def pdf_path(i):
 p=R/'docs'/(i+'.pdf')
 if p.is_file():return p
 p=R/'docs'/i
 try:
  if upload_kind(p)=='pdf':return p
 except OSError:pass
 return None
def count_pages(p):
 try:
  if upload_kind(p)=='pdf':
   from pypdf import PdfReader
   return len(PdfReader(p).pages)
 except Exception:pass
 try:
  if upload_kind(p)=='pdf':
   r=subprocess.run(['pdfinfo',str(p)],capture_output=True,text=True,timeout=10,env={**os.environ,'LC_ALL':'C'},check=True)
   match=re.search(r'^Pages:\s+(\d+)\s*$',r.stdout,re.M)
   return int(match.group(1)) if match else 0
  r=subprocess.run(['tiffinfo',str(p)],capture_output=True,text=True,timeout=10,env={**os.environ,'LC_ALL':'C'},check=True)
  return len(re.findall(r'^TIFF Directory at offset',r.stdout,re.M))
 except (OSError,ValueError,subprocess.SubprocessError):return 0
def failure_help(detail):
 d=(detail or '').lower()
 for terms,label,help in [
  (('smart ivr stopped before dtmf',),'مسیر IVR قبل از ارسال داخلی متوقف شده','عدم تشخیص صوت باعث توقف مسیر شده است؛ اشغال واقعی مقصد تایید نشده.'),
  (('smart route unclaimed',),'مسیر داخلی موتور هوشمند تایید نشده','شناسه یک‌بارمصرف در Asterisk مصرف نشده است؛ اشغال واقعی مقصد تایید نشده. گزارش زیرساخت را بررسی کنید.'),
  (('smart modem context not verified','smart prerequisites:'),'مسیر هوشمند آماده نیست','شماره‌گیری انجام نشده است. در تنظیمات موتور هوشمند، بررسی و آماده‌سازی زیرساخت را اجرا کنید.'),
  (('unsupported smart route',),'مسیر یا داخلی IVR نامعتبر است','در مسیر هوشمند، داخلی فقط شامل اعداد و ستاره یا مربع باشد. شماره‌گیری انجام نشده است.'),
  (('document read error',),'فایل سند قابل خواندن نیست','وجود فایل و مجوز خواندن را بررسی کنید؛ هنوز شماره‌گیری نشده است.'),
  (('document conversion error',),'تبدیل سند ناموفق است','گزارش فنی تبدیل را بررسی کنید؛ هنوز شماره‌گیری نشده است.'),
  (('t.30 t1 timeout','t30 t1 timeout'),'شکست مذاکره فکس','مودم فریم معتبر مذاکره را دریافت نکرده است؛ پاسخ SIP، سیگنال CED، کیفیت RTP و گزارش V.21 بررسی شود. افزایش زمان انتظار پاسخ یا کاهش سرعت به تنهایی درمان قطعی نیست.'),
  (('no confirmed result','dispatch uncertain'),'نتیجه ارسال تایید نشده','تماس‌های فعال، فایل صف Asterisk و گزارش موتور فکس بررسی شوند؛ تا تعیین تکلیف ارسال مجدد نکنید.'),
  (('no answer','noanswer','no-answer'),'مقصد پاسخ نداده است','شماره، پیشوند خروجی، سلامت ترانک و زمان انتظار پاسخ را بررسی کنید.'),
  (('busy',),'خط مقصد اشغال است','وضعیت خط مقصد را بررسی کنید و فقط پس از تایید عدم انتقال دوباره تلاش کنید.'),
  (('no carrier','nocARRIER'.lower(),'no fax','no fax tone','no cng','no ced'),'سیگنال فکس دریافت نشده است','شماره داخلی IVR، مکث بعد از پاسخ، دستگاه مقصد و مسیر صدا را بررسی کنید.'),
  (('t.30','t30','timeout','timed out'),'مهلت مذاکره یا انتقال فکس پایان یافته','مسیر IVR، کیفیت RTP، G.711، T.38 و تنظیمات دستگاه مقصد بررسی شوند.'),
  (('conversion or policy error','conversion'),'خطای آماده‌سازی سند یا تنظیمات','PDF، مجوز فایل، فضای دیسک، Ghostscript و گزارش Worker را بررسی کنید.'),
  (('destination denied',),'ارسال به مقصد یا توسط کاربر مجاز نیست','مجوز ارسال کاربر و نسخه پنل را بررسی کنید.'),
  (('hangup','hang up','disconnect'),'تماس قطع شده است','علت قطع تماس در CDR/CEL و گزارش Asterisk بررسی شود.'),
  (('congestion','chanunavail','unavailable'),'مسیر تماس در دسترس نیست','Outbound Route، ترانک و وضعیت کانال خروجی را بررسی کنید.')
 ]:
  if any(t in d for t in terms):return label+' — '+help
 return 'علت دقیق از موتور فکس دریافت نشده است؛ جزئیات فنی و گزارش Asterisk یا HylaFAX بررسی شود.'
def queue_reason(r,settings,blocked):
 if r['status'] in ('dispatching','unknown') and 'stage' in r.keys() and r['stage']=='cancel_requested':return 'درخواست لغو ثبت شد؛ انتظار تایید پایان تماس'
 if r['status']=='queued':
  if blocked:return 'در انتظار تعیین تکلیف ارسال قبلی'
  if r['due']>time.time():return 'زمان‌بندی / انتظار تلاش مجدد'
  if time.time()-int(settings.get('worker_heartbeat','0'))>20:return 'Worker پاسخ نمی‌دهد یا مشغول پردازش است'
  return 'در انتظار پردازش'
 if r['status']=='dispatching':return {'submitting':'ثبت سند در HylaFAX','hylafax_queued':'در صف مودم HylaFAX','hylafax_active':'در حال پردازش در HylaFAX','hylafax_wait':'در انتظار آماده شدن مودم یا مقصد','converting':'در حال تبدیل سند','dialing':'شماره‌گیری مقصد','answered':'پاسخ مقصد؛ بررسی سیگنال','ivr':'DTMF اجرا شد؛ بررسی سیگنال مقصد','fax':'مذاکره و انتقال فکس'}.get(r['stage'],'در حال پردازش')
 if r['status']=='unknown':return failure_help(r['detail'] or 'No confirmed result')
 if r['status']=='failed':return failure_help(r['detail'])
 if r['status'] in ('success','received','cancelled'):return {'success':'ارسال موفق','received':'دریافت موفق','cancelled':'لغو شده'}[r['status']]
 return r['detail'] or {'success':'انتقال موفق','received':'دریافت موفق','cancelled':'لغو شده','imported':'سند وارد شده','legacy_sent':'نتیجه ارسال قدیمی تایید نشده'}.get(r['status'],'—')
def number(n): return bool(re.fullmatch('[0-9]{3,18}',n))
def csrf():
 token=session.get('csrf')
 if not token or not hmac.compare_digest(token,request.form.get('csrf','')): abort(403)
def audit(c,a): c.execute('INSERT INTO audit(actor,action,created) VALUES(?,?,?)',(session.get('user','system'),a,int(time.time())))
@app.before_request
def guard():
 try:
  if ipaddress.ip_address(request.remote_addr) not in ipaddress.ip_network(os.environ['FAX_CIDR']) and request.remote_addr!='127.0.0.1': abort(403)
 except ValueError: abort(403)
 if request.path.startswith('/api/v1/'):
  auth=request.headers.get('Authorization','')
  if not auth.startswith('Bearer '):abort(401)
  digest=hashlib.sha256(auth[7:].encode()).hexdigest()
  with db() as c:
   u=c.execute('SELECT users.name,users.role FROM api_keys JOIN users ON users.name=api_keys.owner WHERE digest=?',(digest,)).fetchone()
  if not u:abort(401)
  from flask import g
  g.api_user=u['name'];g.api_role=u['role']
  return
 if request.endpoint!='login':
  with db() as c: u=c.execute('SELECT role FROM users WHERE name=?',(session.get('user',''),)).fetchone()
  if not u:return redirect('/login')
  session['role']=u[0]
 if request.method=='POST':csrf()
@app.route('/login',methods=['GET','POST'])
def login():
 session.setdefault('csrf',secrets.token_hex(32))
 if request.method=='POST':
  with db() as c:u=c.execute('SELECT * FROM users WHERE name=?',(request.form.get('name',''),)).fetchone()
  if u and check_password_hash(u['password'],request.form.get('password','')):
   session.clear();session.permanent=True;session.update(user=u['name'],role=u['role'],csrf=secrets.token_hex(32));return redirect('/')
  time.sleep(2);abort(403)
 return render_template_string(BASE+'<div class="login"><div class="loginbrand"><span class="brandmark">S</span> SaneFax</div><div class="eyebrow">مرکز ارتباطات سازمانی</div><h1>ورود به پنل فکس</h1><p class="muted">مرکز مدیریت اسناد و ارتباطات</p><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>نام کاربری</label><input name="name" value="admin" autocomplete="username" required><label>رمز عبور</label><input type="password" name="password" autocomplete="current-password" required><button>ورود</button></form></div>')
@app.post('/logout')
def logout():session.clear();return redirect('/login')
@app.post('/job/<i>/review')
def review(i):
 with db() as c:
  valid_job(c,i)
  c.execute('UPDATE jobs SET reviewed=1 WHERE id=?',(i,));audit(c,'review '+i)
 return redirect('/job/'+i+'?back='+__import__('urllib.parse',fromlist=['quote']).quote(list_url(request.form.get('back','')),safe=''))
def date_bound(key,end):
 value=request.args.get(key,'')
 if not value:return 253402300799 if end else 0
 try:return int(datetime.strptime(value,'%Y-%m-%d').timestamp())+(86399 if end else 0)
 except ValueError:abort(400)
def visible(c):
 tab=request.args.get('tab','dashboard')
 status=request.args.get('status','')
 direction=request.args.get('direction','')
 if tab=='sent':status='success';direction='out'
 elif tab=='inbox':direction='in'
 elif tab=='queue':status=''
 elif tab=='failed':status=''
 elif tab=='dashboard' and not status:status=''
 extra={ 'dashboard':" AND status IN ('received','success','imported','queued','dispatching','unknown')" if not request.args.get('status') else '', 'queue':" AND status IN ('queued','dispatching','unknown')",'failed':" AND status IN ('failed','cancelled','legacy_sent')"}.get(tab,'')
 return c.execute("SELECT * FROM jobs WHERE (?='admin' OR (direction='out' AND owner=?) OR (direction='in' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members mm WHERE mm.did=jobs.did AND mm.username=?)))) AND (?='' OR did=?) AND hidden=? AND archived=? AND number LIKE ?  AND (?='' OR CAST(reviewed AS TEXT)=?) AND created>=? AND created<=? AND (?='' OR status=?) AND (?='' OR direction=?) "+extra+" ORDER BY created DESC LIMIT 1000",(session['role'],session['user'],session['user'],session['user'],request.args.get('box',''),request.args.get('box',''),1 if request.args.get('tab')=='trash' else 0,1 if request.args.get('tab')=='archive' else 0,'%'+request.args.get('q','')[:50]+'%',request.args.get('reviewed',''),request.args.get('reviewed',''),date_bound('from',False),date_bound('to',True),status,status,direction,direction)).fetchall()
@app.get('/')
def index():
 with db() as c:
  rows=visible(c); contacts=[]
  seen={r[0] for r in c.execute('SELECT job FROM document_views WHERE viewer=?',(session['user'],))}
  available={r['id'] for r in rows if re.fullmatch('[a-f0-9]{32}',r['id']) and pdf_path(r['id']) is not None}
  blocked=bool(c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone())
  settings=dict(c.execute("SELECT key,value FROM settings WHERE key!='bale_token'").fetchall())
  boxes=c.execute("SELECT b.*,COALESCE(n.public_number,'') AS public_number FROM mailboxes b LEFT JOIN mailbox_numbers n ON n.did=b.did WHERE ?='admin' OR b.owner=? OR EXISTS(SELECT 1 FROM mailbox_members m WHERE m.did=b.did AND m.username=?)",(session['role'],session['user'],session['user'])).fetchall()
  members={(r[0],r[1]) for r in c.execute('SELECT did,username FROM mailbox_members')} if session['role']=='admin' else set()
  box_labels={b['did']:b['label'] for b in boxes}
  route_candidates=[]
  if session['role']=='admin':
   try:route_candidates=json.loads(settings.get('legacy_route_candidates','[]'))
   except (ValueError,TypeError):pass
  users=c.execute('SELECT name,role,COALESCE((SELECT can_send FROM user_policy WHERE owner=users.name),1) AS can_send FROM users').fetchall() if session['role']=='admin' else []
  notices=c.execute("SELECT * FROM notifications WHERE (?='admin' OR owner=?) AND seen=0 ORDER BY created DESC LIMIT 50",(session['role'],session['user'])).fetchall()
  totals=dict(c.execute("SELECT status,count(*) FROM jobs WHERE (?='admin' OR (direction='out' AND owner=?) OR (direction='in' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members mm WHERE mm.did=jobs.did AND mm.username=?)))) AND hidden=0 AND archived=0 GROUP BY status",(session['role'],session['user'],session['user'],session['user'])).fetchall())
  legacy=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'legacy_%'").fetchall()) if session['role']=='admin' else {}
  profiles=c.execute('SELECT * FROM fax_profiles WHERE owner=?',(session['user'],)).fetchall()
  keys=c.execute('SELECT id,owner,created FROM api_keys').fetchall() if session['role']=='admin' else []
  lines=[]
  try:lines=json.loads(legacy.get('legacy_lines','[]'))
  except (ValueError,TypeError):pass
  chart=[]
  today=int(time.time())
  for i in range(6,-1,-1):
   start=(today//86400-i)*86400;end=start+86400
   x=dict(c.execute("SELECT direction,count(*) FROM jobs WHERE (?='admin' OR (direction='out' AND owner=?) OR (direction='in' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members mm WHERE mm.did=jobs.did AND mm.username=?)))) AND created>=? AND created<? GROUP BY direction",(session['role'],session['user'],session['user'],session['user'],start,end)).fetchall())
   chart.append(dict(label=datetime.fromtimestamp(start).strftime('%m/%d'),incoming=x.get('in',0),outgoing=x.get('out',0)))
 return render_template_string(BASE+PAGE,rows=rows,legacy=legacy,totals=totals,contacts=contacts,settings=settings,smart_diag=smart_status() if session['role']=='admin' else {},upgrade_html=render_template_string(UPGRADE_FRAGMENT,upgrade=upgrade_status()) if session['role']=='admin' else '',upgrade=upgrade_status() if session['role']=='admin' else {},smart_fresh=time.time()-int(settings.get('worker_heartbeat','0'))<20,boxes=boxes,members=members,box_labels=box_labels,route_candidates=route_candidates,users=users,notices=notices,lines=lines,keys=keys,profiles=profiles,defaults=send_defaults(),seen=seen,available=available,reasons={r['id']:queue_reason(r,settings,blocked) for r in rows},chart=chart,peak=max([1]+[max(x['incoming'],x['outgoing']) for x in chart]))
def check_send_permission(owner):
 with db() as c:r=c.execute('SELECT can_send FROM user_policy WHERE owner=?',(owner,)).fetchone()
 if r and not r[0]:abort(403)
@app.post('/user-policy')
def user_policy():
 if session['role']!='admin':abort(403)
 owner=request.form.get('owner','')
 with db() as c:
  if not c.execute("SELECT 1 FROM users WHERE name=? AND role='operator'",(owner,)).fetchone():abort(400)
  c.execute('INSERT OR REPLACE INTO user_policy VALUES(?,?)',(owner,int(request.form.get('can_send')=='yes')));audit(c,'user send policy changed '+owner)
 return redirect('/?tab=settings')
@app.errorhandler(400)
def bad_input(e):
 if request.path.startswith('/api/'):return {'error':e.description},400
 if request.path=='/send':
  flash(e.description if e.description!='The browser (or proxy) sent a request that this server could not understand.' else 'شماره، فایل و تنظیمات پیشرفته ارسال را بررسی کنید.','error')
  return redirect('/?tab=compose',code=303)
 return render_template_string(BASE+'<div class="login"><h2>اطلاعات نامعتبر</h2><p>{{message}}</p><a href="/">بازگشت</a></div>',message=e.description),400
@app.post('/send')
def send():
 check_send_permission(session['user'])
 n=re.sub(r'[\s()-]','',request.form.get('number','').translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789')));f=request.files.get('file')
 if not number(n):abort(400,description='شماره مقصد باید ۳ تا ۱۸ رقم باشد؛ داخلی IVR را جداگانه وارد کنید.')
 mode=request.form.get('input_mode','file')
 if mode not in ('file','text'):abort(400)
 if mode=='file' and (not f or not f.filename):abort(400,description='لطفاً فایل یا تصویر را انتخاب کنید.')
 if mode=='text' and f and f.filename:abort(400,description='برای ارسال متن، فایل انتخاب‌شده را پاک کنید.')
 try:delay=int(request.form.get('delay') or send_defaults()['delay']); retries=int(request.form.get('retries') or send_defaults()['retries'])
 except ValueError:abort(400,description='مقادیر زمان‌بندی و تلاش مجدد باید عدد صحیح باشند.')
 if not 0<=delay<=10080 or not 0<=retries<=3:abort(400,description='زمان‌بندی یا تعداد تلاش خارج از محدوده مجاز است.')
 opts=fax_options(request.form,session['user'],n)
 i=uuid.uuid4().hex;p=R/'docs'/i
 document_pages=text_document(request.form.get('fax_text',''),p) if mode=='text' else save_upload(f,p)
 with db() as c:
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),session['user'],int(time.time())+delay*60,retries,*opts,document_pages));audit(c,'queue '+i)
  if request.form.get('remember')=='yes':
   c.execute('INSERT OR REPLACE INTO fax_profiles VALUES(?,?,?,?,?,?)',(session['user'],n,*opts))
 flash('فکس در صف ثبت شد. وضعیت و علت انتظار را در صف ارسال ببینید.','success')
 return redirect('/?tab=queue')
@app.post('/api-key')
def api_key():
 if session['role']!='admin':abort(403)
 owner=request.form.get('owner','')
 token=secrets.token_urlsafe(40);i=uuid.uuid4().hex
 with db() as c:
  if not c.execute("SELECT 1 FROM users WHERE name=? AND role='operator'",(owner,)).fetchone():abort(400)
  c.execute('INSERT INTO api_keys VALUES(?,?,?,?)',(i,hashlib.sha256(token.encode()).hexdigest(),owner,int(time.time())));audit(c,'API key created '+i)
 return render_template_string(BASE+'<div class="login"><h2>کلید API (فقط این بار)</h2><textarea readonly>{{token}}</textarea><p>کلید را در محل امن نگهداری کنید.</p><a href="/?tab=settings">بازگشت</a></div>',token=token)
@app.post('/api-key/<i>/revoke')
def api_revoke(i):
 if session['role']!='admin':abort(403)
 with db() as c:c.execute('DELETE FROM api_keys WHERE id=?',(i,));audit(c,'API key revoked '+i)
 return redirect('/?tab=settings')
@app.get('/api/v1/faxes')
def api_list():
 from flask import g,jsonify
 with db() as c:rows=c.execute('SELECT id,direction,number,status,created,pages,attempts,reviewed FROM jobs WHERE (direction=\'out\' AND owner=?) OR (direction=\'in\' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members m WHERE m.did=jobs.did AND m.username=?))) ORDER BY created DESC LIMIT 100',(g.api_user,g.api_user,g.api_user)).fetchall()
 return jsonify([dict(r) for r in rows])
@app.get('/api/v1/faxes/<i>')
def api_status(i):
 from flask import g,jsonify
 with db() as c:r=c.execute('SELECT id,direction,number,status,created,pages,attempts,reviewed FROM jobs WHERE id=? AND ((direction=\'out\' AND owner=?) OR (direction=\'in\' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members m WHERE m.did=jobs.did AND m.username=?))))',(i,g.api_user,g.api_user,g.api_user)).fetchone()
 if not r:abort(404)
 return jsonify(dict(r))
@app.post('/api/v1/faxes')
def api_send():
 from flask import g,jsonify
 check_send_permission(g.api_user)
 n=request.form.get('number','');f=request.files.get('file')
 mode=request.form.get('input_mode','file')
 if not number(n) or mode not in ('file','text') or (mode=='file' and not f) or (mode=='text' and f):abort(400)
 try:delay=int(request.form.get('delay') or send_defaults()['delay']); retries=int(request.form.get('retries') or send_defaults()['retries'])
 except ValueError:abort(400)
 if not 0<=delay<=10080 or not 0<=retries<=3:abort(400)
 opts=fax_options(request.form,g.api_user,n)
 i=uuid.uuid4().hex;p=R/'docs'/i
 with db() as c:
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  document_pages=text_document(request.form.get('fax_text',''),p) if mode=='text' else save_upload(f,p)
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),g.api_user,int(time.time())+delay*60,retries,*opts,document_pages))
 return jsonify(id=i,status='queued'),202
@app.post('/bale/settings')
def bale_settings():
 if session['role']!='admin':abort(403)
 mode=request.form.get('mode','off')
 token=request.form.get('bot_token','').strip()
 chat=request.form.get('chat_id','').strip()
 if mode not in ('off','text','pdf') or (token and not re.fullmatch(r'[0-9]{3,30}:[A-Za-z0-9_-]{10,160}',token)) or (chat and not re.fullmatch(r'-?[0-9]{1,25}',chat)):
  abort(400,description='تنظیمات بله نامعتبر است.')
 with db() as c:
  old=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'bale_%'").fetchall())
  if not token:token=old.get('bale_token','')
  if mode!='off' and not (token and chat):abort(400,description='توکن و شناسه گفت‌وگو لازم است.')
  # Mark existing receipts as baseline before enabling automatic notifications.
  c.execute("INSERT OR IGNORE INTO bale_delivery(job,status,created) SELECT id,'baseline',? FROM jobs WHERE direction='in'",(int(time.time()),))
  for k,v in [('bale_token',token),('bale_chat',chat),('bale_mode',mode)]:
   c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
  audit(c,'bale settings changed')
 flash('تنظیمات بله ذخیره شد.','success')
 return redirect('/?tab=settings#bale')
@app.post('/bale/test')
def bale_test():
 if session['role']!='admin':abort(403)
 with db() as c:s=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'bale_%'").fetchall())
 from bale import deliver
 ok=deliver(s,'پیام آزمایشی SaneFax',None)
 flash('پیام آزمایشی ارسال شد.' if ok else 'ارسال آزمایشی ناموفق بود؛ توکن، شناسه و ارتباط اینترنت را بررسی کنید.','success' if ok else 'error')
 return redirect('/?tab=settings#bale')
@app.post('/job/<i>/bale')
def bale_manual(i):
 if session['role']!='admin':abort(403)
 with db() as c:
  r=valid_job(c,i)
  if r['direction']!='in' or r['status']!='received':abort(409)
  s=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'bale_%'").fetchall())
 p=pdf_path(i)
 if not p or s.get('bale_mode')!='pdf':abort(409)
 from bale import deliver
 ok=deliver(s,'فکس دریافتی SaneFax',p)
 with db() as c:audit(c,'manual bale '+i+' '+('success' if ok else 'unconfirmed'))
 flash('سند به بله ارسال شد.' if ok else 'نتیجه ارسال به بله تایید نشد.','success' if ok else 'error')
 return redirect('/job/'+i+'?back='+__import__('urllib.parse',fromlist=['quote']).quote(list_url(request.form.get('back','')),safe=''))
@app.post('/settings')
def settings():
 if session['role']!='admin':abort(403)
 prefix=request.form.get('dial_prefix','').strip()
 if not re.fullmatch(r'[0-9]{0,8}',prefix):abort(400)
 with db() as c:
  for k,v in [('dial_prefix',prefix)]:
   c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
  audit(c,'outbound settings changed')
 return redirect('/?tab=settings')
UPGRADE_STATE=Path('/var/lib/sanefax-upgrade/status.json')
UPGRADE_REQUEST=Path('/var/lib/sanefax-upgrade/request')
def upgrade_status():
 try:
  with UPGRADE_STATE.open('r') as f:data=json.loads(f.read(16384))
 except (OSError,ValueError):data={}
 if not isinstance(data,dict):data={}
 try:data['installed']=(UPGRADE_STATE.parent/'installed').read_text().strip()
 except OSError:pass
 data['installed_version']='0.39'
 if data.get('state') not in ('running','checking'):
  for action in ('install','check'):
   if (UPGRADE_REQUEST/action).is_file():
    data.update(state='pending',message='درخواست ثبت شد؛ در انتظار شروع سرویس.',stage=0)
    break
 return data
UPGRADE_FRAGMENT="{% set st=upgrade.get('state','idle') %}<div class=\"upgrade-versions\"><div><small>نسخه نصب‌شده</small><strong dir=\"ltr\">{{upgrade.get('installed_version','0.39')}}</strong><code dir=\"ltr\">{{upgrade.get('installed','—')[:12]}}</code></div><span class=\"upgrade-arrow\" aria-hidden=\"true\">←</span><div><small>نسخه جدید بررسی‌شده</small><strong dir=\"ltr\">{{upgrade.get('latest_version') or '—'}}</strong><code dir=\"ltr\">{{upgrade.get('latest','—')[:12]}}</code></div></div><div data-upgrade-state=\"{{st}}\" class=\"upgrade-state {{'ok' if st in ['success','current','available'] else 'warn' if st in ['failed','blocked','unverified'] else ''}}\"><strong>{{ {'idle':'آماده بررسی','pending':'درخواست ثبت شد','checking':'در حال بررسی نسخه','available':'نسخه جدید آماده نصب','current':'نرم‌افزار به‌روز است','running':'نصب در حال انجام است','success':'نصب موفق','failed':'نصب ناموفق','blocked':'صف فکس مانع نصب است','unverified':'آزمون نسخه تایید نشده'}.get(st,'وضعیت نامشخص') }}</strong><p>{{upgrade.get('message','برای دریافت آخرین نسخه، بررسی را اجرا کنید.')}}</p></div>{% set stage=upgrade.get('stage',0)|int %}<div class=\"upgrade-steps\">{% for no,label in [(1,'بررسی نسخه و آزمون'),(2,'دریافت بسته'),(3,'آزمون محلی و پشتیبان'),(4,'نصب و مهاجرت'),(5,'بررسی سرویس‌ها')] %}<div class=\"upgrade-step {{'complete' if stage>no or (st=='success' and stage==5) else 'active' if stage==no else ''}}\"><span>{{'✓' if stage>no or (st=='success' and stage==5) else no}}</span><small>{{label}}</small></div>{% endfor %}</div><div class=\"upgrade-actions\">{% if st not in ['running','checking','pending'] %}<form method=\"post\" action=\"/upgrade/check\"><input type=\"hidden\" name=\"csrf\" value=\"{{session.csrf}}\"><button class=\"secondary\">↻ بررسی نسخه جدید</button></form>{% endif %}{% if st=='available' %}<form method=\"post\" action=\"/upgrade/install\"><input type=\"hidden\" name=\"csrf\" value=\"{{session.csrf}}\"><button>↓ نصب نسخه جدید</button></form>{% endif %}</div>{% if st=='running' %}<p class=\"muted\">پنل ممکن است موقتاً قطع شود. پس از بازگشت سرویس، نتیجه نمایش داده می‌شود.</p>{% endif %}"
@app.get('/upgrade/status-fragment')
def upgrade_fragment():
 if session['role']!='admin':abort(403)
 return render_template_string(UPGRADE_FRAGMENT,upgrade=upgrade_status())
@app.get('/assets/upgrade.js')
def upgrade_script():
 return Response("""(()=>{const root=document.querySelector('[data-upgrade-poll]');if(!root)return;
 const conn=document.querySelector('#upgrade-connection');
 let sending=false,polling=false,timer=null,controller=null,revision=0,pendingUntil=0;
 function schedule(ms){clearTimeout(timer);timer=setTimeout(poll,ms);}
 async function poll(){
 if(sending||polling){schedule(250);return;}
 polling=true;const rev=revision;controller=new AbortController();
 const timeout=setTimeout(()=>controller.abort(),3500);
 try{
 const response=await fetch('/upgrade/status-fragment',{cache:'no-store',credentials:'same-origin',redirect:'error',signal:controller.signal});
 if(!response.ok)throw Error('offline');
 const html=await response.text();
 if(rev!==revision||sending)return;
 const doc=new DOMParser().parseFromString(html,'text/html');
 const active=doc.querySelector('[data-upgrade-state]');
 const state=active?active.dataset.upgradeState:'';
 if(Date.now()<pendingUntil && !['pending','checking','running','success','failed','blocked','unverified','current'].includes(state))return;
 if(['pending','checking','running'].includes(state))pendingUntil=0;
 if(root.innerHTML!==html)root.innerHTML=html;
 conn.textContent='● ارتباط برقرار';
 }catch(e){if(rev===revision&&!sending)conn.textContent='در انتظار ارتباط با سرویس؛ تلاش خودکار';}
 finally{clearTimeout(timeout);polling=false;controller=null;schedule(500);}
 }
 root.addEventListener('submit',async e=>{const f=e.target;if(!(f instanceof HTMLFormElement))return;e.preventDefault();
 if(sending)return;sending=true;revision++;if(controller)controller.abort();clearTimeout(timer);
 const data=new FormData(f),action=f.action,install=action.endsWith('/install');
 root.querySelectorAll('button').forEach(x=>x.disabled=true);
 const status=root.querySelector('.upgrade-state');
 if(status){status.querySelector('strong').textContent=install?'درخواست نصب در حال ثبت':'درخواست بررسی در حال ثبت';status.querySelector('p').textContent='در حال ارسال درخواست به سرور…';}
 conn.textContent='● ارسال درخواست';
 try{
 const response=await fetch(action,{method:'POST',body:data,credentials:'same-origin',headers:{'X-SaneFax-Async':'1'},redirect:'error'});
 if(!response.ok)throw Error('request');
 pendingUntil=Date.now()+2500;
 if(status){status.querySelector('strong').textContent='درخواست ثبت شد';status.querySelector('p').textContent='در انتظار شروع سرویس کنترل‌شده';}
 conn.textContent='● درخواست پذیرفته شد';
 }catch(e){pendingUntil=0;conn.textContent='ثبت درخواست تایید نشد؛ وضعیت سرور را بررسی کنید';}
 finally{sending=false;clearTimeout(timer);poll();}
 });poll();})();""",mimetype='application/javascript')
@app.post('/upgrade/<action>')
def upgrade_request(action):
 if session['role']!='admin':abort(403)
 if action not in ('check','install'):abort(404)
 if upgrade_status().get('state') in ('running','checking','pending') or (action=='install' and upgrade_status().get('state')!='available'):
  if request.headers.get('X-SaneFax-Async')=='1':return Response('state changed',status=409)
  flash('وضعیت نسخه تغییر کرده است؛ دوباره نسخه جدید را بررسی کنید. اگر نصب در جریان است، درخواست تکراری لازم نیست.','error')
  return redirect('/?tab=settings#software-update',code=303)
 try:
  fd=os.open(str(UPGRADE_REQUEST/action),os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  os.close(fd)
 except FileExistsError:pass
 except OSError:
  if request.headers.get('X-SaneFax-Async')=='1':return Response('unavailable',status=503)
  flash('سرویس به‌روزرسانی آماده نیست.','error')
  return redirect('/?tab=settings#software-update')
 with db() as c:audit(c,'upgrade '+action)
 if request.headers.get('X-SaneFax-Async')=='1':return Response('accepted',status=202)
 flash('درخواست ثبت شد؛ وضعیت را در بخش به‌روزرسانی ببینید.','success')
 return redirect('/?tab=settings#software-update')
SMART_STATUS=Path('/var/lib/sanefax-upgrade/smart.json')
def smart_status():
 try:
  with SMART_STATUS.open() as f:return json.loads(f.read(16000))
 except (OSError,ValueError):return {}
@app.post('/smart/action/<action>')
def smart_action(action):
 if session['role']!='admin':abort(403)
 if action not in ('diagnose','prepare','disable'):abort(404)
 try:
  fd=os.open(str(UPGRADE_REQUEST/('smart-'+action)),os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  os.close(fd)
 except FileExistsError:pass
 except OSError:
  flash('سرویس آماده‌سازی در دسترس نیست.','error')
  return redirect('/?tab=settings#smart-engine')
 with db() as c:audit(c,'smart infrastructure '+action)
 flash('درخواست ثبت شد؛ نتیجه در کارت سلامت نمایش داده می‌شود.','success')
 return redirect('/?tab=settings#smart-engine')
@app.post('/smart/settings')
def smart_settings():
 if session['role']!='admin':abort(403)
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  for k in ('smart_live','smart_speed','smart_modem'):
   v=request.form.get(k,'0')
   if v not in ('0','1'):abort(400)
   c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
  audit(c,'smart settings changed')
 flash('تنظیمات برای ارسال‌های بعدی ذخیره شد؛ وضعیت مسیر زنده تابع پیش‌نیازهای سرور است.','success')
 return redirect('/?tab=settings#smart-engine')
@app.post('/cancel/<i>')
def cancel(i):
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  r=valid_job(c,i)
  if r['direction']!='out' or r['status'] not in ('queued','dispatching','unknown'):abort(409)
  if r['status']=='queued':
   c.execute("UPDATE jobs SET status='cancelled',stage='',detail='Cancelled before dialing' WHERE id=?",(i,))
  else:
   c.execute("UPDATE jobs SET stage='cancel_requested' WHERE id=?",(i,))
  audit(c,'cancel '+i[:32])
 flash('درخواست لغو ثبت شد. در تماس فعال، تایید پایان تماس لازم است.','success')
 return return_list('/?tab=queue')
@app.get('/assets/live.js')
def live_script():
 return Response("(()=>{'use strict';\nconst status=document.querySelector('[data-live-indicator]');\nif(!status)return;\nlet running=false, failures=0, controller=null;\nconst delay=5000;\nfunction blocked(){\n if(document.hidden)return true;\n if(document.querySelector('.modal.opened,.modal:target'))return true;\n if(document.activeElement && document.activeElement.closest('input,textarea,select,[contenteditable=true]'))return true;\n if(document.querySelector('.actionmenu[open]'))return true;\n if(document.querySelector('[data-bulk-job]:checked'))return true;\n return false;\n}\nfunction setStatus(text,state){status.textContent=text;status.dataset.state=state;}\nasync function refresh(){\n if(running||blocked())return;\n running=true;\n try{\n  controller=new AbortController();\n  const timeout=setTimeout(()=>controller.abort(),8000);\n  let response, html;\n  try{\n   const url=new URL(location.href);url.hash='';\n   url.searchParams.set('_live','1');\n   response=await fetch(url,{credentials:'same-origin',cache:'no-store',redirect:'error',signal:controller.signal});\n   if(!response.ok)throw Error('http');\n   html=await response.text();\n  }finally{clearTimeout(timeout)}\n  if(blocked())return;\n  const incoming=new DOMParser().parseFromString(html,'text/html');\n  const current=[...document.querySelectorAll('[data-live-region]')];\n  const next=new Map([...incoming.querySelectorAll('[data-live-region]')].map(e=>[e.dataset.liveRegion,e]));\n  if(!current.length||current.some(e=>!next.has(e.dataset.liveRegion)))throw Error('missing region');\n  for(const old of current){\n   const replacement=next.get(old.dataset.liveRegion);\n   if(old.innerHTML!==replacement.innerHTML){\n    const x=old.scrollLeft,y=old.scrollTop;\n    old.replaceChildren(...[...replacement.childNodes].map(n=>document.importNode(n,true)));\n    old.scrollLeft=x;old.scrollTop=y;\n   }\n  }\n  failures=0;\n  setStatus('● به‌روز · '+new Date().toLocaleTimeString('fa-IR'),'ok');\n }catch(e){failures++;setStatus('ارتباط قطع است؛ تلاش مجدد خودکار','error');}\n finally{running=false;controller=null;}\n}\nfunction loop(){refresh().finally(()=>setTimeout(loop,Math.min(30000,delay*Math.max(1,failures))))}\ndocument.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});\nwindow.addEventListener('pagehide',()=>{if(controller)controller.abort()});\nsetStatus('● به‌روزرسانی خودکار فعال','ok');\nsetTimeout(loop,delay);\n})();",mimetype='application/javascript')
@app.after_request
def secure_headers(response):
 response.headers['Cache-Control']='no-store'
 response.headers['X-Content-Type-Options']='nosniff'
 response.headers['X-Frame-Options']='DENY'
 response.headers['Referrer-Policy']='no-referrer'
 response.headers['Content-Security-Policy']="default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
 return response
@app.post('/mailbox')
def mailbox():
 if session['role']!='admin':abort(403)
 did=request.form.get('did','');label=request.form.get('label','').strip()[:100];owner=request.form.get('owner','')
 if not number(did) or not label:abort(400)
 with db() as c:
  if not c.execute('SELECT 1 FROM users WHERE name=?',(owner,)).fetchone():abort(400)
  public=request.form.get('public_number','').strip()
  if public and not re.fullmatch(r'[+0-9]{3,25}',public):abort(400)
  c.execute('INSERT OR REPLACE INTO mailboxes VALUES(?,?,?)',(did,label,owner))
  c.execute('INSERT OR REPLACE INTO mailbox_numbers VALUES(?,?)',(did,public));audit(c,'mailbox '+did)
 return redirect('/?tab=settings#organizational-boxes')
@app.post('/mailbox/members')
def mailbox_members():
 if session['role']!='admin':abort(403)
 did=request.form.get('did','');names=set(request.form.getlist('members'))
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  if not c.execute('SELECT 1 FROM mailboxes WHERE did=?',(did,)).fetchone():abort(404)
  allowed={r[0] for r in c.execute("SELECT name FROM users WHERE role='operator'")}
  if not names<=allowed:abort(400)
  c.execute('DELETE FROM mailbox_members WHERE did=?',(did,))
  c.executemany('INSERT INTO mailbox_members VALUES(?,?)',[(did,n) for n in names])
  audit(c,'mailbox access '+did)
 return redirect('/?tab=settings#organizational-boxes')
@app.post('/read-notices')
def read_notices():
 with db() as c:c.execute("UPDATE notifications SET seen=1 WHERE (?='admin' OR owner=?)",(session['role'],session['user']))
 return redirect('/')
@app.post('/retry/<i>')
def retry(i):
 check_send_permission(session['user'])
 with db() as c:
  r=c.execute("SELECT * FROM jobs WHERE id=? AND direction='out' AND status='failed' AND (?='admin' OR owner=?)",(i,session['role'],session['user'])).fetchone()
  if not r or r['source']!='SaneFax' or not (r['detail']=='Destination denied' or r['detail'].startswith('Conversion or policy error')):abort(409)
  if not (R/'docs'/i).is_file():abort(409)
  c.execute("UPDATE jobs SET status='queued',due=?,started=0,attempts=0,detail='' WHERE id=? AND status='failed'",(int(time.time()),i));audit(c,'retry '+i)
 return return_list('/?tab=failed')
@app.post('/fax-profile')
def fax_profile():
 n=request.form.get('number','')
 if not number(n):abort(400)
 opts=fax_options(request.form,session['user'],n)
 with db() as c:c.execute('INSERT OR REPLACE INTO fax_profiles VALUES(?,?,?,?,?,?)',(session['user'],n,*opts));audit(c,'fax profile saved')
 return redirect('/?tab=settings')
@app.post('/fax-profile/delete')
def fax_profile_delete():
 with db() as c:c.execute('DELETE FROM fax_profiles WHERE owner=? AND number=?',(session['user'],request.form.get('number','')))
 return redirect('/?tab=account')

@app.post('/password')
def password():
 p=request.form.get('password','');old=request.form.get('old','')
 if not p:abort(400)
 with db() as c:
  r=c.execute('SELECT password FROM users WHERE name=?',(session['user'],)).fetchone()
  if not check_password_hash(r[0],old):abort(403)
  c.execute('UPDATE users SET password=? WHERE name=?',(generate_password_hash(p),session['user']));audit(c,'password change')
 session.clear();return redirect('/login')

@app.post('/user')
def user():
 if session['role']!='admin':abort(403)
 n=request.form.get('name','');p=request.form.get('password','')
 if not re.fullmatch('[a-zA-Z0-9_-]{3,40}',n) or not p:abort(400)
 with db() as c:
  try:c.execute("INSERT INTO users VALUES(?,?,'operator')",(n,generate_password_hash(p)));audit(c,'create user '+n)
  except sqlite3.IntegrityError:abort(409)
 return redirect('/')
@app.get('/document/<i>')
def document(i):
 if not re.fullmatch('[a-f0-9]{32}',i):abort(404)
 with db() as c:r=c.execute("SELECT * FROM jobs WHERE id=? AND (?='admin' OR (direction='out' AND owner=?) OR (direction='in' AND (owner=? OR EXISTS(SELECT 1 FROM mailbox_members mm WHERE mm.did=jobs.did AND mm.username=?))))",(i,session['role'],session['user'],session['user'],session['user'])).fetchone()
 if not r:abort(404)
 p=pdf_path(i)
 if p is None:abort(404)
 response=send_file(p,mimetype='application/pdf',as_attachment=request.args.get('view')!='1',download_name=i+'.pdf')
 if request.args.get('view')=='1' and request.method=='GET' and response.status_code in (200,206):
  now=int(time.time())
  with db() as c:c.execute('INSERT INTO document_views VALUES(?,?,?,?) ON CONFLICT(job,viewer) DO UPDATE SET last_seen=excluded.last_seen',(i,session['user'],now,now))
 return response
@app.get('/report')
def report():
 with db() as c:rows=visible(c)
 labels={'received':'دریافت موفق','success':'ارسال موفق','queued':'در صف','dispatching':'در حال ارسال','unknown':'نامشخص','failed':'ناموفق','cancelled':'لغو شده','imported':'دریافتی آرشیوی','legacy_sent':'ارسال قدیمی تایید نشده'}
 wb=Workbook(); summary=wb.active; summary.title='خلاصه'; ws=wb.create_sheet('تاریخچه فکس')
 for sheet in (summary,ws):
  sheet.sheet_view.rightToLeft=True
  sheet.sheet_view.showGridLines=False
 def header(sheet,row):
  for cell in sheet[row]:
   cell.fill=PatternFill('solid',fgColor='183B65');cell.font=Font(name='Tahoma',bold=True,color='FFFFFF',size=11);cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
  sheet.row_dimensions[row].height=30
 def textcell(cell,value):
  cell.value=str(value if value is not None else '');cell.data_type='s'
 ws.append(['تاریخ ثبت','کاربر','جهت','شماره مقصد یا مبدا','شماره شماره‌گیری‌شده','صفحات سند','صفحات منتقل‌شده','تلاش پردازش','وضعیت','شرح نتیجه','شناسه'])
 header(ws,1)
 counts={}
 for idx,r in enumerate(rows,2):
  status=labels.get(r['status'],'سایر');counts[status]=counts.get(status,0)+1
  ws.append([datefa(r['created']),None,'دریافتی' if r['direction']=='in' else 'ارسالی',None,None,r['document_pages'] or None,r['pages'],r['attempts'],None,None,None])
  for col,key in [(2,'owner'),(4,'number'),(5,'dial_number'),(10,'detail'),(11,'id')]:textcell(ws.cell(idx,col),r[key])
  textcell(ws.cell(idx,9),status)
  for cell in ws[idx]:
   cell.font=Font(name='Tahoma',size=10,color='172B43');cell.alignment=Alignment(vertical='center',horizontal='center' if cell.column!=10 else 'right',wrap_text=cell.column==10)
   if idx%2==0:cell.fill=PatternFill('solid',fgColor='F0F5FA')
  if r['status'] in ('received','success','failed','unknown','queued'):
   ws.cell(idx,9).fill=PatternFill('solid',fgColor={'received':'D9F3E6','success':'D9F3E6','failed':'FDE4E4','unknown':'FFF0CD','queued':'FFF0CD'}[r['status']])
  ws.row_dimensions[idx].height=25
 for col,width in enumerate([24,19,14,24,24,16,19,16,25,55,36],1):ws.column_dimensions[get_column_letter(col)].width=width
 ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
 summary.append(['گزارش مدیریتی SaneFax','مقدار']);header(summary,1)
 summary.append(['تاریخ تهیه',datefa(time.time())]);summary.append(['تعداد رکوردهای خروجی',len(rows)]);summary.append(['دامنه گزارش','فیلترهای فعال؛ حداکثر ۱۰۰۰ رکورد'])
 summary.append(['وضعیت','تعداد']);header(summary,5)
 for label,count in counts.items():summary.append([label,count])
 summary.column_dimensions['A'].width=42;summary.column_dimensions['B'].width=35
 for row in summary.iter_rows(min_row=2):
  if row[0].row==5:continue
  for cell in row:cell.font=Font(name='Tahoma',size=11);cell.alignment=Alignment(horizontal='right',vertical='center',wrap_text=True)
 if counts:
  chart=BarChart();chart.title='توزیع وضعیت فکس‌ها';chart.y_axis.title='تعداد';chart.add_data(Reference(summary,min_col=2,min_row=5,max_row=5+len(counts)),titles_from_data=True);chart.set_categories(Reference(summary,min_col=1,min_row=6,max_row=5+len(counts)));chart.legend=None;summary.add_chart(chart,'D2')
 buf=io.BytesIO();wb.save(buf);buf.seek(0)
 return send_file(buf,mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',as_attachment=True,download_name='SaneFax-report.xlsx')

BASE="""{% macro sidebar(tab) %}<aside><div class="brand"><span class="brandmark">S</span> SaneFax<span class="version"> PRO</span></div><div class="sub">مرکز ارتباطات سازمانی</div><div class="navlabel">فضای کاری</div><a class="{{'on' if tab in ['dashboard','inbox','sent','queue','failed','archive','compose'] else ''}}" href="/">▤ &nbsp; فکس‌ها</a>{% if session.role=='admin' %}<a class="{{'on' if tab in ['settings','admin','lines','integration'] else ''}}" href="/?tab=settings">⚙ &nbsp; تنظیمات</a>{% endif %}<a class="{{'on' if tab=='account' else ''}}" href="/?tab=account">◎ حساب کاربری</a><div class="sidefoot">SaneFax Enterprise<br><small>نسخه آزمایشی ۰٫۳۹</small></div></aside>{% endmacro %}<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SaneFax | مدیریت فکس</title><style>
:root{color-scheme:light;--bg:#f4f6fa;--panel:#fff;--ink:#17243a;--muted:#66758a;--line:#e4e9f1;--accent:#146bce;--soft:#eaf3ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.8 Tahoma,Arial,sans-serif}a{color:var(--accent);text-decoration:none}aside{width:242px;position:fixed;inset:0 0 0 auto;background:#10243e;color:#b9c9de;padding:26px 18px;overflow:auto}aside a{display:block;color:inherit;padding:11px 14px;border-radius:9px;margin:4px 0}aside a:hover,aside a.on{background:#21466d;color:#fff}.brand{font-size:25px;font-weight:bold;color:white;letter-spacing:1px;direction:ltr;text-align:right}.sub{font-size:11px;color:#a6bad2}.navlabel{font-size:11px;color:#8298b4;margin:25px 10px 8px}main{margin-right:242px;padding:28px 34px;max-width:1700px}.top{display:flex;justify-content:space-between;align-items:center;gap:14px;margin-bottom:24px}.top h1{font-size:24px;margin:0}.muted{color:var(--muted);font-size:12px}.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-bottom:24px}.metric,section{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;box-shadow:0 2px 6px #0f244008}.metric strong{display:block;font-size:30px;margin:6px 0}.metric small{color:var(--muted)}section{margin-bottom:20px}h2{font-size:17px;margin:0 0 18px}form.inline{display:inline}input,select,button,.btn{font:inherit;border:1px solid var(--line);border-radius:8px;padding:9px 13px;background:var(--panel);color:var(--ink);margin:3px}button,.btn{background:var(--accent);color:white;cursor:pointer;display:inline-block;border:0}button.secondary,.btn.secondary{background:var(--soft);color:var(--accent)}input[type=file]{max-width:100%}.filters{display:flex;flex-wrap:wrap;align-items:center;gap:5px;margin-bottom:18px}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}th{font-size:12px;background:var(--bg);color:var(--muted);font-weight:normal}td,th{padding:13px 10px;text-align:right;border-bottom:1px solid var(--line)}.pill{display:inline-block;border-radius:7px;background:var(--soft);color:var(--accent);padding:3px 9px;font-size:12px}.received,.success{background:#e2f5e9;color:#157344}.failed{background:#fee8e8;color:#ad3636}.unknown,.queued{background:#fff0d6;color:#875b0b}.empty{text-align:center;padding:45px;color:var(--muted)}.field{display:grid;gap:5px;margin:12px 0}.field label{font-weight:bold}.login{margin:9vh auto;max-width:440px;padding:34px;background:var(--panel);border:1px solid var(--line);border-radius:18px}.login input{width:100%;margin:7px 0}.login button{width:100%;margin:10px 0}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center}.note{border-right:3px solid var(--accent);padding:10px 15px;background:var(--soft);margin:12px 0}.navfoot{margin-top:24px} @media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#101827;--panel:#192537;--ink:#edf2fa;--muted:#a4b2c7;--line:#30405a;--accent:#64aaff;--soft:#243c59}button,.btn{background:#226ac2;color:white}}@media(max-width:850px){aside{position:static;width:auto;padding:15px}aside a{display:inline-block}aside .navlabel{display:none}main{margin:0;padding:16px}.cards{grid-template-columns:repeat(2,1fr)}.top{flex-wrap:wrap}}
.hero{display:flex;justify-content:space-between;align-items:center;gap:12px;background:linear-gradient(115deg,#102c50,#235db2);color:white;padding:25px;border-radius:18px;margin-bottom:22px}.hero h2{font-size:23px;margin:0}.hero p{margin:6px 0;color:#d4e5ff}.hero .btn{background:white;color:#174e94}.bars{display:flex;gap:18px;height:160px;align-items:stretch;direction:ltr}.day{flex:1;display:flex;flex-direction:column;text-align:center;min-width:0}.barpair{display:flex;gap:5px;align-items:flex-end;justify-content:center;flex:1;border-bottom:1px solid var(--line);background:repeating-linear-gradient(to top,transparent 0,transparent 29px,var(--line) 30px)}.barpair i{width:24%;background:#397ce2;border-radius:4px 4px 0 0}.barpair i+i{background:#18a582}.metric:hover{border-color:var(--accent);transform:translateY(-2px)}.metric{transition:.15s}.metric strong{color:var(--ink)}textarea{width:100%;padding:12px;border:1px solid var(--line);border-radius:8px;font:inherit;background:var(--panel);color:var(--ink)}@media(max-width:600px){.hero{align-items:flex-start;flex-direction:column}.hero h2{font-size:18px}.bars{gap:4px}}.version{font-size:10px;color:#8ab9ff}.sidefoot{position:absolute;bottom:22px;color:#8aa2bf;font-size:12px}.summary{margin-bottom:20px}.summary>summary,.advanced>summary,details>summary{cursor:pointer;color:var(--muted);padding:10px}.tabs{display:flex;gap:14px;overflow:auto;border-bottom:1px solid var(--line);margin:-8px 0 20px;white-space:nowrap}.tabs a{padding:10px 12px;color:var(--muted);border-bottom:2px solid transparent}.tabs a.selected{border-color:var(--accent);color:var(--accent);font-weight:bold}.modal{display:none;position:fixed;inset:0;z-index:10;background:#07152bb3;align-items:center;justify-content:center;padding:20px}.modal:target,.modal.opened{display:flex}.modalpanel{max-width:620px;width:100%;max-height:92vh;overflow:auto;background:var(--panel);border-radius:18px;padding:24px;box-shadow:0 20px 70px #0005}.modalhead,.modalactions{display:flex;align-items:center;justify-content:space-between}.modalhead a{font-size:26px}.modalpanel h3{font-size:14px;color:var(--muted);border-bottom:1px solid var(--line);padding-bottom:8px}.modalactions{justify-content:flex-end;margin-top:20px}.advanced{max-width:100%}.advanced[open]{flex-basis:100%}td,th{padding:10px 12px}.scroll tbody tr:hover{background:var(--bg)}aside{width:205px}main{margin-right:205px}.top{margin-bottom:20px} @media(max-width:850px){aside{width:auto}main{margin:0}.sidefoot{display:none}}.composer{padding:0;max-width:680px}.composebanner{background:linear-gradient(120deg,#102b50,#2468c8);color:#fff;padding:22px 26px;display:flex;justify-content:space-between}.composebanner h2{font-size:23px;margin:6px 0}.composebanner p,.composebanner small{color:#dbe9ff;margin:0}.composebanner a{font-size:27px;color:#fff}.composebody{padding:22px 26px}.step{display:grid;grid-template-columns:34px 1fr;gap:12px;margin-bottom:20px}.step>span{width:32px;height:32px;border-radius:10px;background:var(--soft);color:var(--accent);display:grid;place-items:center;font-weight:bold}.step h3{margin:0 0 8px;border:0;color:var(--ink)}.dest{width:100%;font-size:19px;letter-spacing:1px}.upload{border:2px dashed var(--line);border-radius:12px;display:grid;gap:6px;text-align:center;padding:20px;cursor:pointer;background:var(--bg)}.upload small{color:var(--muted)}.upload input{max-width:100%;margin:auto}.defaultsline{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}.defaultsline span{background:var(--soft);color:var(--accent);padding:5px 10px;border-radius:20px;font-size:12px}.composeadvanced{border:1px solid var(--line);border-radius:10px;padding:8px 12px}.formgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.formgrid input{width:100%;min-width:0}.composer .modalactions{padding:16px 26px;border-top:1px solid var(--line);margin:0}.composer .modalactions button{min-width:160px}@media(max-width:500px){.formgrid{grid-template-columns:1fr}.composebody{padding:14px}}.extensionbox{border:1px solid var(--line);border-radius:10px;margin-top:12px;padding:4px 12px}.extensionbox summary{color:var(--accent);font-weight:bold}.extensionbox input{width:100%}.stagehint{display:block;color:var(--muted);font-size:11px;max-width:230px;white-space:normal;margin-top:5px}.scroll tbody tr:nth-child(even){background:var(--bg)}.tabs a.selected{background:var(--soft);border-radius:8px 8px 0 0}.metric strong{font-variant-numeric:tabular-nums}.composer .upload:hover{border-color:var(--accent)}.dispatching{background:#e8efff;color:#2856b0}.top h1{letter-spacing:-.4px}.cards .metric{border-top:3px solid var(--accent)}.bars{height:185px}.hero{padding:18px 22px}.summary[open]>summary{margin-bottom:10px}.scroll th{position:sticky;top:0}.scroll{max-height:70vh}.stagehint{line-height:1.6}.filters input,.filters select{min-height:40px}.tabs{gap:7px}.composer .upload{min-height:130px}button:hover,.btn:hover{filter:brightness(.94)}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}tr.unseen td{font-weight:bold;background:var(--soft)}.scroll td .btn{margin:2px;white-space:nowrap}.notice{padding:14px;border:1px solid #e0b5b5;border-radius:10px;background:#fff0f0;color:#912525;margin:12px 0}.notice.success{background:#e8f7ed;color:#17633b;border-color:#b7dfc7}.loginbrand{font-size:30px;font-weight:800;letter-spacing:-1px;color:#2266b5;margin-bottom:24px}.login label{display:block;margin:12px 0 5px}.login input{height:44px}.login{padding:32px}.top{margin-bottom:20px}main section{border-radius:14px}.scroll td{padding:12px 9px}.scroll td .btn,.scroll td button{font-size:12px;padding:7px 10px}.formgrid>div>small{color:var(--muted)}.formgrid>div>p{font-size:17px;font-weight:600}.row form{margin:0}.tabs{flex-wrap:wrap}.notice.error{display:block}/* SaneFax 0.26 unified design system */
:root{--bg:#f4f6fb;--panel:#fff;--ink:#17243a;--muted:#607086;--line:#e4e9f2;--accent:#375dcc;--soft:#edf1ff;--radius:18px}
body{font-family:Tahoma,Arial,sans-serif;line-height:1.75}aside{width:218px;background:var(--panel);color:var(--muted);border-left:1px solid var(--line);padding:26px 16px}.brand{display:flex;align-items:center;justify-content:flex-end;gap:8px;color:var(--ink);font-size:23px;letter-spacing:-.8px}.brandmark{display:grid;place-items:center;width:34px;height:34px;border-radius:12px;background:#375dcc;color:white;letter-spacing:0;font-size:21px}.sub{color:var(--muted);margin:10px 0 30px}.navlabel,.sidefoot{color:var(--muted)}aside a{font-weight:600;margin:7px 0;padding:12px 14px;border-radius:12px}aside a.on,aside a:hover{background:var(--soft);color:var(--accent)}main{margin-right:218px;padding:32px 38px;max-width:1800px}.top{min-height:64px;gap:18px;margin-bottom:26px}.top h1{font-size:25px;font-weight:700}.top .row{gap:7px}section,.metric{border-radius:var(--radius);box-shadow:0 6px 26px #162c5410;padding:22px;border:1px solid var(--line)}.cards .metric{border-top:1px solid var(--line)}.metric strong{font-size:32px}.hero,.composebanner{background:var(--soft);color:var(--ink);border:1px solid var(--line)}.hero p,.composebanner p,.composebanner small{color:var(--muted)}.composebanner a{color:var(--muted)}.hero .btn{background:var(--accent);color:white}.tabs{gap:5px;border:0;background:var(--bg);border-radius:12px;padding:5px;margin:0 0 20px}.tabs a{border:0;border-radius:9px;padding:10px 14px}.tabs a.selected{border:0;background:var(--panel);box-shadow:0 2px 6px #152b5010;border-radius:9px}.filters{gap:8px}.filters input,.filters select{margin:0;min-height:42px}.filters>input[name=q]{min-width:200px;flex:1}button,.btn{border-radius:10px;padding:10px 15px;font-weight:600}button.secondary,.btn.secondary{background:var(--soft);color:var(--accent)}input,select,textarea{border-radius:10px;box-shadow:none}.scroll{max-height:none;min-height:110px}.scroll tbody tr:nth-child(even){background:transparent}.scroll tbody tr:hover{background:var(--bg)}th{background:var(--panel);font-weight:600}td,th{padding:14px 10px}.scroll td{padding:14px 10px}tr.unseen td{background:transparent;font-weight:600}tr.unseen td:first-child{box-shadow:inset -3px 0 var(--accent)}.pill{border-radius:20px;padding:4px 11px}.iconaction{display:inline-block;padding:6px 8px;font-size:12px;color:var(--accent);border-radius:8px}.iconaction:hover{background:var(--soft)}.actionmenu{display:inline-block;vertical-align:middle;white-space:normal}.actionmenu>summary{list-style:none;padding:5px 9px;border-radius:8px;background:var(--soft);color:var(--accent)}.actionmenu>div{display:grid;gap:4px;padding:6px}.actionmenu form{margin:0}.actionmenu button{width:100%;margin:0}.login{margin:12vh auto;border-radius:26px;box-shadow:0 20px 70px #162c5414;max-width:410px;padding:38px}.loginbrand{color:var(--accent);font-size:34px}.login h1{font-size:23px}.login button{height:46px}.modalpanel{border-radius:24px}.modal{background:#15243b70;backdrop-filter:blur(4px)}.upload{border-radius:16px}.step>span{border-radius:50%}.composeadvanced,.extensionbox{border-radius:14px}.formgrid{gap:16px}.note{border-radius:10px}.notice{border-radius:12px}.summary>summary{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px}.top h1,.brand{letter-spacing:0}#bale{scroll-margin-top:20px}
@media(prefers-color-scheme:dark){:root{--bg:#101827;--panel:#192335;--ink:#e7edf8;--muted:#a9b8cb;--line:#30405a;--accent:#8ca9ff;--soft:#293b61}.hero .btn,button,.btn{background:#375dcc;color:white}}
@media(max-width:850px){aside{width:auto;position:static;border-left:0;border-bottom:1px solid var(--line);padding:12px 16px}aside .sub,.sidefoot{display:none}.brand{justify-content:flex-end}aside a{display:inline-block;margin:4px}main{margin:0;padding:16px}.top{gap:10px}.top h1{font-size:20px}section{padding:14px}.tabs{overflow:auto;flex-wrap:nowrap}.filters>input[name=q]{min-width:140px}.login{margin:8vh 16px;padding:26px}.scroll{overflow:auto}.formgrid{grid-template-columns:1fr}}
/* 0.23: visible workspace overview, shared visual hierarchy */
:root{--accent:#4263d9;--soft:#edf1ff;--bg:#f4f6fb;--panel:#fff;--line:#e4e9f2}
body{background:radial-gradient(ellipse at 12% 0%,#e8edfb 0%,transparent 42%),var(--bg)}.workspaceoverview{margin-bottom:20px}.hero{position:relative;overflow:hidden;isolation:isolate;min-height:145px;padding:26px 30px;background:linear-gradient(115deg,#263a78,#486bd9 68%,#7896f2);color:white;border:0;border-radius:22px;box-shadow:0 12px 30px #304e9a24}.hero:after{content:'';position:absolute;z-index:-1;inset:auto auto -95px -35px;width:280px;height:280px;border:32px solid #ffffff14;border-radius:50%;box-shadow:0 0 0 28px #ffffff0b}.hero h2{font-size:25px;margin:6px 0}.hero p,.hero .eyebrow{color:#e0e8ff}.eyebrow{font-size:10px;font-weight:700;letter-spacing:1.6px;direction:ltr;text-align:right}.hero .btn{background:white;color:#3654b4}.heroart{font-size:60px;color:#ffffffb0;padding:0 24px}.cards{gap:14px;margin-bottom:16px}.metric{position:relative;min-height:140px;padding:20px;overflow:hidden}.metric strong{font-size:34px;margin:4px 0;color:var(--ink)}.metric small{display:block;font-weight:600}.metricicon{float:left;display:grid;place-items:center;width:42px;height:42px;border-radius:14px;background:#e4f6ef;color:#17815e;font-size:23px;font-weight:bold}.tone2 .metricicon{background:#e8edff;color:#4263d9}.tone3 .metricicon{background:#fff0d6;color:#a86a15}.tone4 .metricicon{background:#fce8ea;color:#b74556}.metric:hover{transform:translateY(-2px);box-shadow:0 12px 30px #24396d13}.activity{margin:0 0 18px}.activity section{margin-top:10px}.settingsnav{display:flex;flex-wrap:wrap;gap:12px;margin:0 0 22px}.settingsnav a{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 18px;font-weight:600;box-shadow:0 4px 12px #24396d08}.settingsnav a:hover{color:var(--accent);border-color:var(--accent)}main section{border-radius:22px;padding:24px;box-shadow:0 8px 26px #22355b08}main section>h2{display:flex;align-items:center;gap:9px;font-size:18px}main section>h2:before{content:'';width:5px;height:20px;background:var(--accent);border-radius:8px}.documentmetrics{grid-template-columns:repeat(4,minmax(0,1fr));margin:15px 0}.documentmetrics>div{background:var(--bg);border-radius:14px;padding:15px}.documentmetrics p{margin:8px 0 0}.login{position:relative;border-top:5px solid var(--accent);background:var(--panel);box-shadow:0 20px 70px #29428c22}.loginbrand{display:flex;gap:10px;align-items:center;direction:ltr;justify-content:center}.login .eyebrow{text-align:center}.login h1{text-align:center}.login>p{text-align:center}.composebanner{background:linear-gradient(115deg,#263a78,#486bd9);color:white;border:0}.composebanner p,.composebanner small,.composebanner a{color:#e0e8ff}.upload{background:var(--soft);border-color:#b7c8f4}.stagehint{max-width:180px}.tabs{padding:7px}.tabs a.selected{color:var(--accent)}aside a.on{box-shadow:inset -3px 0 var(--accent)}.scroll tbody tr:hover{background:var(--soft)}.scroll td:first-child{font-size:12px}.iconaction{border:1px solid var(--line)}.secondaryhero{min-height:120px}.documenthero{min-height:120px}
@media(prefers-color-scheme:dark){:root{--bg:#101827;--panel:#192335;--ink:#e7edf8;--muted:#a9b8cb;--line:#30405a;--accent:#8ca9ff;--soft:#293b61}body{background:var(--bg)}}
@media(max-width:850px){.hero{min-height:120px;padding:20px}.hero h2{font-size:20px}.metric{min-height:120px;padding:14px}.documentmetrics{grid-template-columns:repeat(2,minmax(0,1fr))}main section{padding:16px}.settingsnav{gap:8px}.settingsnav a{padding:10px}.heroart{display:none}}
.inputmodes{display:grid;grid-template-columns:1fr 1fr;gap:8px}.inputmodes>input{position:absolute;opacity:0;width:1px;height:1px}.inputmodes>label{padding:12px;border:1px solid var(--line);border-radius:12px;text-align:center;cursor:pointer;font-weight:600}.inputmodes>input:checked+label{background:var(--soft);border-color:var(--accent);color:var(--accent)}.inputmodes>input:focus-visible+label{outline:2px solid var(--accent)}.filemode,.textmode{grid-column:1/-1}.textmode{display:none}.inputmodes>#mode-text:checked~.textmode{display:block}.inputmodes>#mode-text:checked~.filemode{display:none}.textmode textarea{margin-top:8px;resize:vertical;min-height:180px}.inputmodes .upload{margin:0}.inputmodes .upload small{overflow-wrap:anywhere}.routecard{background:var(--bg);border:1px solid var(--line);border-radius:16px;padding:18px;margin:16px 0}.routecard h3{margin:0 0 12px}.routeflow{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.routeflow span{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:8px 12px;font-weight:600}.routeflow i{color:var(--muted);font-style:normal}.liveindicator{display:inline-flex;align-items:center;font-size:12px;padding:5px 10px;border-radius:20px;background:var(--soft);color:var(--accent);white-space:nowrap}.liveindicator[data-state=ok]{background:#e5f5ec;color:#24734d}.liveindicator[data-state=error]{background:#fff0d6;color:#965812}.smart-head{display:flex;justify-content:space-between;align-items:center;gap:12px}.smart-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:16px 0}.smart-metric{display:grid;gap:8px;padding:16px;border:1px solid #8794a233;border-radius:14px;background:#8794a20c}.smart-metric strong{overflow-wrap:anywhere}.smart-warning{padding:14px;border:1px solid #b68b4970;border-radius:12px;line-height:1.9}.smart-form{border:1px solid #8794a240;border-radius:16px;overflow:hidden}.smart-row{display:flex!important;align-items:center;justify-content:space-between;gap:12px;padding:18px;margin:0!important;border-bottom:1px solid #8794a233;cursor:pointer}.smart-row small{display:block;opacity:.75;margin-top:6px}.smart-toggle{display:flex;align-items:center;gap:8px;min-width:110px;position:relative}.smart-toggle input{position:absolute;opacity:0;width:44px;height:26px;margin:0}.smart-track{width:44px;height:26px;border-radius:30px;background:#8b96a7;position:relative;flex:none}.smart-track:after{content:'';position:absolute;top:3px;right:3px;width:20px;height:20px;border-radius:50%;background:white;transition:transform .15s}.smart-toggle input:checked+.smart-track{background:#14966c}.smart-toggle input:checked+.smart-track:after{transform:translateX(-18px)}.smart-toggle input:focus-visible+.smart-track{outline:3px solid #5689dc;outline-offset:3px}.smart-on,.smart-toggle input:checked~.smart-off{display:none}.smart-toggle input:checked~.smart-on{display:inline;color:#14966c}.smart-footer,.smart-actions{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px;flex-wrap:wrap}@media(max-width:700px){.smart-grid{grid-template-columns:1fr}.smart-row{padding:12px}.smart-toggle{min-width:94px}}.upgrade-hero{display:flex;justify-content:space-between;align-items:center;padding:24px;border-radius:18px;background:linear-gradient(120deg,#203b72,#4266c2);color:white;margin-bottom:18px}.upgrade-hero h2,.upgrade-hero p{color:white;margin:6px 0}.upgrade-hero small{letter-spacing:1.6px;opacity:.8}.upgrade-icon{font-size:38px;line-height:1;background:#ffffff20;border:1px solid #ffffff40;border-radius:20px;padding:18px}.upgrade-versions{display:grid;grid-template-columns:1fr 40px 1fr;align-items:center;gap:12px}.upgrade-versions>div{display:grid;gap:6px;padding:18px;border:1px solid #8494ad40;border-radius:14px}.upgrade-versions strong{font-size:28px}.upgrade-versions code{font-size:11px;opacity:.7}.upgrade-arrow{text-align:center;font-size:26px}.upgrade-state{padding:16px;margin:16px 0;border-radius:12px;border:1px solid #8494ad55}.upgrade-state.ok{border-color:#14966c80}.upgrade-state.warn{border-color:#c18c3980}.upgrade-state p{margin:8px 0 0}.upgrade-steps{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin:20px 0}.upgrade-step{display:flex;align-items:center;flex-direction:column;gap:8px;text-align:center;opacity:.55}.upgrade-step span{width:32px;height:32px;display:grid;place-items:center;border:1px solid #8494ad;border-radius:50%}.upgrade-step.complete,.upgrade-step.active{opacity:1}.upgrade-step.complete span{background:#14966c;color:#fff;border-color:#14966c}.upgrade-step.active span{background:#4266c2;color:#fff;border-color:#4266c2}.upgrade-actions{display:flex;gap:10px;justify-content:flex-end;flex-wrap:wrap}.upgrade-actions form{margin:0}.upgrade-shell{border-radius:20px!important}@media(max-width:650px){.upgrade-steps{grid-template-columns:1fr}.upgrade-step{flex-direction:row;text-align:start}.upgrade-versions{grid-template-columns:1fr}.upgrade-arrow{display:none}}.fax-timeline{border:1px solid #8794a240;border-radius:20px;padding:22px;margin:18px 0}.timeline-heading{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px}.timeline-heading h3{margin:5px 0}.timeline-heading small{letter-spacing:1px;opacity:.65}.tl-row{display:flex;gap:14px;align-items:flex-start;position:relative;padding:0 0 24px}.tl-row:not(:last-child):before{content:'';position:absolute;right:15px;top:32px;bottom:0;border-right:2px solid #8794a244}.tl-dot{flex:none;width:32px;height:32px;border-radius:50%;display:grid;place-items:center;background:#8794a225;color:#8794a2;font-size:18px;font-weight:bold}.tl-row.done .tl-dot{background:#14966c20;color:#14966c}.tl-row.warn .tl-dot{background:#c18c3920;color:#c18c39}.tl-row.failed .tl-dot{background:#d64e4e20;color:#d64e4e}.tl-row>div{flex:1;min-width:0}.tl-row small{display:block;opacity:.75;margin-top:6px;line-height:1.7}.tl-row time{font-size:12px;opacity:.8;white-space:nowrap}@media(max-width:600px){.tl-row{flex-wrap:wrap}.tl-row time{margin-right:46px}.fax-timeline{padding:14px}}.bulkbar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border:1px solid var(--line);border-radius:14px;background:var(--bg);margin-bottom:14px;flex-wrap:wrap}.bulkbar form{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.bulkbar small{color:var(--muted)}input[type=checkbox]{accent-color:var(--accent);width:18px;height:18px;vertical-align:middle;cursor:pointer}.danger-action{background:#b83d4b;color:#fff}.bulkbar button:disabled{opacity:.45;cursor:not-allowed}.scroll tr:has([data-bulk-job]:checked){background:var(--soft)}.protocol-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:12px 0}.protocol-item{padding:14px;border:1px solid var(--line);border-radius:14px;background:var(--bg)}.protocol-item b{display:block;font-size:16px}.protocol-item small{display:block;color:var(--muted);line-height:1.6}.protocol-item.done{border-right:3px solid #14966c}.protocol-item.warn{border-right:3px solid #c18c39}.protocol-item.pending{border-right:3px solid #8794a2}.protocol-item.failed{border-right:3px solid #d64e4e}.settings section,.routecard,.documentmetrics{border-radius:18px}.formgrid>div{min-width:0}.top .row{flex-wrap:wrap}main>section>h2{display:flex;align-items:center;gap:8px}main>section>h2:before{content:'';width:4px;height:20px;border-radius:4px;background:var(--accent)}.routecard{border:1px solid var(--line);padding:18px;margin:14px 0;background:var(--bg)}.routecard h3{margin-top:0}.routecard summary{cursor:pointer;color:var(--accent)}.formgrid textarea{max-width:100%}.fax-timeline .tl-row.pending{opacity:.75}@media(max-width:600px){.bulkbar{align-items:flex-start}.protocol-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}.member-row{display:flex;align-items:center;gap:8px;padding:8px;border-bottom:1px solid var(--line)}#organizational-boxes .protocol-grid{grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}.diagnosis-card{border:1px solid var(--line);border-radius:20px;padding:20px;margin:18px 0;background:var(--panel)}.diagnosis-card.good{border-top:4px solid #15966c}.diagnosis-card.uncertain{border-top:4px solid #ca923a}.diagnosis-head{display:flex;gap:14px;align-items:flex-start}.diagnosis-symbol{flex:none;display:grid;place-items:center;width:44px;height:44px;border-radius:14px;background:#d9a64a22;color:#bd8a38;font-size:25px;font-weight:bold}.good .diagnosis-symbol{color:#15966c;background:#15966c18}.diagnosis-head h3{margin:4px 0;font-size:20px}.diagnosis-head p,.diagnosis-action p{margin:5px 0}.diagnosis-meta,.diagnosis-history{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}.diagnosis-meta>div,.diagnosis-history>div{background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:12px}.diagnosis-meta small,.diagnosis-history small,.diagnosis-row small{display:block;color:var(--muted)}.diagnosis-history b{font-size:24px}.diagnosis-action{border-right:4px solid var(--accent);padding:10px 14px;background:var(--soft);border-radius:10px;margin:14px 0}.diagnosis-card details{margin:12px 0;border:1px solid var(--line);padding:12px;border-radius:12px}.diagnosis-card summary{cursor:pointer;font-weight:600}.diagnosis-row{display:flex;gap:12px;padding:9px 0;border-bottom:1px solid var(--line)}.diagnosis-dot{width:24px;height:24px;border-radius:50%;display:grid;place-items:center;background:var(--bg);flex:none;font-weight:bold;color:var(--muted)}.diagnosis-dot.done{color:#15966c}.diagnosis-dot.failed{color:#d64e4e}.diagnosis-dot.warn{color:#ca923a}@media(max-width:600px){.diagnosis-card{padding:14px}.diagnosis-head h3{font-size:17px}}</style>"""
PAGE="""{% set tab=request.args.get('tab','dashboard') %}{% set labels={'received':'دریافت شده','success':'ارسال موفق','queued':'در صف','dispatching':'در حال ارسال','unknown':'نامشخص','failed':'ناموفق','cancelled':'لغو شده','imported':'آرشیو دریافتی','legacy_sent':'ثبت ارسال قدیمی'} %}{% macro token() %}<input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}">{% endmacro %}
{{ sidebar(tab) }}
<main>{% for category,message in ([] if request.args.get('_live')=='1' else get_flashed_messages(with_categories=true)) %}<div class="notice {{category}}" role="alert">{{message}}</div>{% endfor %}<div class="top"><div><div class="muted">مرکز ارتباطات / فکس</div><h1>{{{'dashboard':'فکس‌ها','compose':'ارسال فکس جدید','inbox':'صندوق دریافتی','sent':'صندوق ارسالی','queue':'صف ارسال','failed':'فکس‌های ناموفق','contacts':'دفترچه مخاطبان','notices':'اعلان‌ها','admin':'مدیریت کاربران و صندوق‌ها','integration':'اتصال به ایزابل','account':'حساب کاربری','archive':'آرشیو','lines':'خطوط فکس و سلامت','settings':'تنظیمات'}.get(tab,'صندوق فکس')}}</h1></div><div class="row"><a class="btn secondary" href="/?tab=notices">اعلان‌ها ({{notices|length}})</a><a href="/?tab=account">{{session.user}}</a><form method="post" action="/logout" class="inline">{{token()}}<button class="secondary">خروج</button></form><a class="btn" href="#compose-dialog">＋ فکس جدید</a></div></div>
{% if tab in ['dashboard','inbox','sent','queue','failed','archive','trash'] %}<script src="/assets/live.js" defer></script><div class="workspaceoverview"><div class="hero"><div><div class="eyebrow">SANE FAX / WORKSPACE</div><h2>مدیریت یکپارچه فکس</h2><p>تمام اسناد، وضعیت ارسال و دریافت در یک فضای کاری</p></div><a class="btn" href="/?tab=compose">ارسال سند جدید</a></div><div class="cards" data-live-region="metrics">{% for name,count,link in [('دریافتی',totals.get('received',0)+totals.get('imported',0),'/?tab=inbox&direction=in'),('ارسال موفق',totals.get('success',0),'/?tab=sent&direction=out'),('صف و در حال ارسال',totals.get('queued',0)+totals.get('dispatching',0)+totals.get('unknown',0),'/?tab=queue'),('ناموفق',totals.get('failed',0),'/?tab=failed&status=failed')] %}<a class="metric tone{{loop.index}}" href="{{link}}"><span class="metricicon">{{['↙','↗','◷','!'][loop.index0]}}</span><small>{{name}}</small><strong>{{count}}</strong><small>مشاهده صندوق ←</small></a>{% endfor %}</div>{% if tab=='dashboard' %}<details class="summary activity"><summary>نمودار فعالیت و سلامت اتصال</summary><section><div class="row"><h2>فعالیت هفت روز اخیر</h2><span class="muted">آبی: دریافتی · سبز: ارسالی</span></div><div class="bars">{% for day in chart %}<div class="day"><div class="barpair"><i style="height:{{day.incoming/peak*100}}%" title="دریافتی: {{day.incoming}}"></i><i style="height:{{day.outgoing/peak*100}}%" title="ارسالی: {{day.outgoing}}"></i></div><small>{{day.label}}</small></div>{% endfor %}</div></section>{% if session.role=='admin' %}<section><h2>همگام‌سازی ایزابل</h2><p>{{legacy.get('legacy_status','هنوز گزارشی از همگام‌سازی دریافت نشده است.')}}</p><a href="/?tab=integration">جزئیات اتصال</a></section>{% endif %}</details>{% endif %}</div>{% endif %}
{% if tab in ['dashboard','inbox','sent','queue','failed','archive','trash'] %}<section><nav class="tabs">{% for key,label,url in [('dashboard','صندوق فکس','/'),('inbox','دریافتی','/?tab=inbox&direction=in'),('sent','ارسال موفق','/?tab=sent'),('queue','صف ارسال','/?tab=queue'),('failed','ناموفق و لغو','/?tab=failed'),('archive','آرشیو','/?tab=archive'),('trash','حذف‌شده‌ها','/?tab=trash')] %}<a class="{{'selected' if tab==key else ''}}" href="{{url}}">{{label}}</a>{% endfor %}</nav><div class="row"><h2>{{'صندوق فکس' if tab=='dashboard' else 'فهرست فکس‌ها'}}</h2><span class="liveindicator" data-live-indicator role="status">به‌روزرسانی خودکار</span><a class="btn secondary" href="{{request.full_path}}">↻ تازه‌سازی</a><a class="btn secondary" href="/report?{{request.query_string.decode('utf-8','replace')}}">خروجی Excel</a></div><form class="filters"><input type="hidden" name="tab" value="{{tab}}"><input name="q" value="{{request.args.get('q','')}}" placeholder="جستجوی شماره فکس"><select name="box"><option value="">همه صندوق‌های مجاز</option>{% for b in boxes %}<option value="{{b.did}}" {{'selected' if request.args.get('box')==b.did else ''}}>{{b.label}} · {{b.did}}</option>{% endfor %}</select><select name="direction">{% for key,name in [('','همه مسیرها'),('in','دریافتی'),('out','ارسالی')] %}<option value="{{key}}" {{'selected' if request.args.get('direction','')==key else ''}}>{{name}}</option>{% endfor %}</select><select name="status"><option value="">همه وضعیت‌ها</option>{% for key,name in labels.items() %}<option value="{{key}}" {{'selected' if request.args.get('status')==key else ''}}>{{name}}</option>{% endfor %}</select><details class="advanced"><summary>جستجوی پیشرفته</summary><label>از تاریخ <input type="date" name="from" value="{{request.args.get('from','')}}"></label><label>تا تاریخ <input type="date" name="to" value="{{request.args.get('to','')}}"></label><select name="reviewed"><option value="">همه وضعیت‌های بررسی</option><option value="0" {{'selected' if request.args.get('reviewed')=='0' else ''}}>بدون بررسی</option><option value="1" {{'selected' if request.args.get('reviewed')=='1' else ''}}>بررسی شده</option></select></details><button>جستجو</button></form><div class="bulkbar"><form id="bulk-form" method="post" action="/jobs/bulk">{{token()}}<input type="hidden" name="confirm" value="yes"><input type="hidden" name="action" value="{{'restore' if tab=='trash' else 'trash'}}"><span id="bulk-count" role="status">۰ سند انتخاب شده</span><button class="{{'secondary' if tab=='trash' else 'danger-action'}}" disabled>{{'بازگردانی انتخاب‌شده‌ها' if tab=='trash' else 'حذف انتخاب‌شده‌ها'}}</button></form><small>انتخاب همه: حداکثر ۱۰۰۰ سند نمایش‌داده‌شده؛ حذف قابل بازگشت است.</small></div><script src="/assets/bulk.js" defer></script><div class="scroll" data-live-region="table"><table><thead><tr><th><input type="checkbox" id="bulk-master" aria-label="انتخاب همه اسناد مجاز فهرست"></th><th>تاریخ</th><th>کاربر / صندوق</th><th>جهت</th><th>شماره طرف مقابل</th><th>صفحات (منتقل / سند)</th><th>وضعیت فکس</th><th>مشاهده / بررسی</th><th>عملیات</th></tr></thead><tbody>{% for r in rows %}<tr class="{{'unseen' if r.id not in seen and r.direction=='in' else ''}}"><td><input type="checkbox" name="job" value="{{r.id}}" form="bulk-form" data-bulk-job aria-label="انتخاب سند {{r.number}}" {{'disabled' if r.status in ['queued','dispatching','unknown'] else ''}}></td><td>{{r.created|datefa}}</td><td>{% if r.direction=='in' %}<strong>{{box_labels.get(r.did,'تعیین‌تکلیف‌نشده')}}</strong><small class="stagehint">{{r.did or 'مقصد نامشخص'}}</small>{% else %}{{r.owner}}{% endif %}</td><td>{{'↓ دریافتی' if r.direction=='in' else '↑ ارسالی'}}</td><td><div dir="ltr">{{r.number or '—'}}</div>{% if r.dtmf %}<small class="muted">IVR: <bdi>{{r.dtmf}}</bdi></small>{% endif %}</td><td dir="ltr">{{r.pages or 0}} / {{r.document_pages or '—'}}</td><td><span class="pill {{r.status}}">{{labels.get(r.status,r.status)}}</span>{% if r.status not in ['success','received'] %}<small class="stagehint">{{reasons[r.id]}}</small>{% endif %}</td><td><small class="stagehint">{{'مشاهده شده' if r.id in seen else 'مشاهده نشده'}}</small><span class="pill">{{'بررسی شده' if r.reviewed else 'بدون بررسی'}}</span></td><td><a class="iconaction" title="جزئیات" href="/job/{{r.id}}?back={{list_return|urlencode}}">جزئیات</a>{% if r.id in available %}<a class="iconaction" title="مشاهده سند" href="/document/{{r.id}}?view=1" target="_blank" rel="noopener">مشاهده</a><a class="iconaction" title="دانلود PDF" href="/document/{{r.id}}">دانلود</a>{% else %}<small class="stagehint">فایل موجود نیست</small>{% endif %}<details class="actionmenu"><summary aria-label="عملیات بیشتر">•••</summary><div>{% if r.direction=='out' and r.status in ['queued','dispatching','unknown'] %}<form class="inline" method="post" action="/cancel/{{r.id}}">{{token()}}<button class="secondary">لغو</button></form>{% elif r.status=='failed' and (r.detail.startswith('Destination denied') or r.detail.startswith('Conversion or policy error')) %}<form class="inline" method="post" action="/retry/{{r.id}}">{{token()}}<button>تلاش مجدد</button></form>{% endif %}{% if r.status not in ['queued','dispatching','unknown'] %}<form class="inline" method="post" action="/job/{{r.id}}/hide">{{token()}}<button class="secondary">{{'بازگردانی' if r.hidden else 'حذف از پنل'}}</button></form>{% endif %}</div></details></td></tr>{% else %}<tr><td colspan="9" class="empty">فکسی مطابق این فیلتر وجود ندارد.</td></tr>{% endfor %}</tbody></table></div></section>{% endif %}
<div id="compose-dialog" class="modal {{'opened' if tab=='compose' else ''}}"><div class="modalpanel composer"><div class="composebanner"><div><small> SANE FAX / NEW DOCUMENT </small><h2>ارسال فکس جدید</h2><p>سند را انتخاب کنید؛ باقی مراحل طبق تنظیمات ارسال انجام می‌شود.</p></div><a href="/" aria-label="بستن">×</a></div><form method="post" action="/send" enctype="multipart/form-data">{{token()}}<div class="composebody">{% for category,message in ([] if request.args.get('_live')=='1' else get_flashed_messages(with_categories=true)) %}<div class="notice {{category}}">{{message}}</div>{% endfor %}<div class="step"><span>۱</span><div><h3>شماره مقصد</h3><input class="dest" name="number" dir="ltr" inputmode="tel" required placeholder="02100000000"><small class="muted">مسیر پیش‌فرض خروجی ایزابل</small><details class="extensionbox"><summary>＋ شماره داخلی فکس مقصد (اختیاری)</summary><div class="field"><label>شماره داخلی مقصد</label><input name="destination_extension" inputmode="tel" dir="ltr" maxlength="20" placeholder="123"></div><small class="muted">پس از پاسخ، به مدت پیش‌فرض {{defaults.ivr_wait}} ثانیه مکث می‌کند و داخلی را شماره‌گیری می‌کند.</small></details></div></div><div class="step"><span>۲</span><div><h3>محتوای فکس</h3><div class="inputmodes"><input type="radio" name="input_mode" id="mode-file" value="file" checked><label for="mode-file">▤ فایل یا تصویر</label><input type="radio" name="input_mode" id="mode-text" value="text"><label for="mode-text">✎ نوشتن متن</label><div class="filemode"><label class="upload"><strong>افزودن فایل یا تصویر</strong><small>PDF · TIFF · JPG · PNG · WEBP · BMP · GIF · ICO · TXT (UTF-8)</small><small>حداکثر حجم درخواست ۱۵ مگابایت؛ تبدیل تصاویر به PDF استاندارد A4</small><input type="file" name="file" accept=".pdf,.tif,.tiff,.jpg,.jpeg,.png,.webp,.bmp,.gif,.ico,.txt"></label></div><div class="textmode"><label for="fax-text">متن فکس (فارسی یا انگلیسی)</label><textarea id="fax-text" name="fax_text" dir="auto" maxlength="12000" rows="8" placeholder="متن خود را وارد کنید…"></textarea><small class="muted">ساخت خودکار سند A4 با صفحه‌بندی؛ حداکثر ۱۲۰۰۰ نویسه</small></div></div></div></div><div class="defaultsline"><span>انتظار پاسخ: {{defaults.ring_wait}} ثانیه</span><span>تلاش پردازش: {{defaults.retries}}</span><span>تاخیر: {{defaults.delay}} دقیقه</span></div><details class="composeadvanced"><summary>۳ · تنظیمات پیشرفته و IVR</summary><div class="field"><label>نوع مسیر</label><select name="route_mode"><option value="auto">خودکار / مسیر ذخیره‌شده</option><option value="direct">مستقیم، بدون DTMF</option><option value="ivr">IVR با داخلی یا رشته DTMF</option></select></div><div class="field"><label>مسیر IVR (مثال: ,,,,,,,123)</label><input name="dtmf" dir="ltr" maxlength="40" placeholder="خالی: مستقیم یا مسیر ذخیره‌شده"><small class="muted">هر ویرگول یک ثانیه مکث؛ عدد، * و # مجاز هستند.</small></div><div class="formgrid">{% for key,label,lo,hi in [('answer_wait','مکث پس از پاسخ',0,60),('ring_wait','حداکثر انتظار پاسخ',15,180),('post_wait','مکث پس از DTMF',0,60),('delay','زمان‌بندی (دقیقه)',0,10080),('retries','تلاش مجدد قبل از شماره‌گیری',0,3)] %}<div class="field"><label>{{label}}</label><input name="{{key}}" type="number" min="{{lo}}" max="{{hi}}" placeholder="{{defaults[key]}}"></div>{% endfor %}</div><label><input type="checkbox" name="remember" value="yes"> ذخیره مسیر IVR همین شماره برای ارسال بعدی</label><p class="muted">اگر نتیجه انتقال نامشخص باشد، سند خودکار دوباره ارسال نمی‌شود.</p></details></div><div class="modalactions"><a class="btn secondary" href="/">انصراف</a><button>ثبت و ارسال فکس ←</button></div></form></div></div>
{% if tab not in ['dashboard','inbox','sent','queue','failed','archive','trash','compose'] %}<div class="hero secondaryhero"><div><div class="eyebrow">SANE FAX / CONTROL CENTER</div><h2>{{{'settings':'مدیریت یکپارچه تنظیمات','account':'حساب کاربری من','notices':'مرکز اعلان‌ها','lines':'مدیریت خطوط فکس','integration':'اتصال به ایزابل','admin':'مدیریت دسترسی‌ها'}.get(tab,'مدیریت فکس')}}</h2><p>تنظیمات و امکانات سازمانی در یک محیط یکپارچه</p></div><div class="heroart" aria-hidden="true">◈</div></div>{% endif %}{% if tab=='notices' %}<section><h2>اعلان‌های خوانده نشده ({{notices|length}})</h2>{% for n in notices %}<p>فکس جدید <a href="/document/{{n.job}}">دانلود سند</a></p>{% else %}<p class="muted">اعلان جدید ندارید.</p>{% endfor %}<form action="/read-notices" method="post">{{token()}}<button>علامت‌گذاری خوانده شده</button></form></section>{% endif %}
{% if session.role=='admin' and tab=='settings' %}<nav class="settingsnav"><a href="#smart-engine">◈ موتور هوشمند</a><a href="#software-update">↑ به‌روزرسانی</a><a href="#send-defaults">◷ پیش‌فرض ارسال</a><a href="#fax-lines">↔ خطوط فکس</a><a href="#bale">♧ پیام‌رسان بله</a><a href="#fax-users">◎ کاربران</a><a href="#fax-api">⌘ API</a></nav><section id="smart-engine" class="smart-shell"><div class="smart-head"><div><small>SMART FAX ENGINE</small><h2>موتور هوشمند فکس</h2></div></div><div data-live-region="smart-health"><div class="smart-grid">{% for label,value in [('درخواست ذخیره‌شده','فعال' if settings.get('smart_live','0')=='1' else 'غیرفعال'),('وضعیت عملیاتی','Worker در دسترس نیست' if not smart_fresh else ('غیرفعال' if settings.get('smart_live','0')!='1' else ('آماده اجرا' if settings.get('smart_health')=='ready' else 'نیازمند آماده‌سازی'))),('گزارش انتقال','قابل خواندن' if smart_fresh and settings.get('smart_log_read')=='1' else 'تایید نشده')] %}<div class="smart-metric"><small>{{label}}</small><strong>{{value}}</strong></div>{% endfor %}</div>{% if settings.get('smart_live','0')=='1' and (not smart_fresh or settings.get('smart_health')!='ready') %}<p class="smart-warning">درخواست فعال‌سازی ذخیره شده است؛ مسیر اختصاصی مودم هنوز آماده نیست. ارسال جدید پیش از شماره‌گیری از مسیر عادی HylaFAX استفاده می‌کند؛ ارسال مجدد خودکار انجام نمی‌شود.</p>{% endif %}</div><form action="/smart/settings" method="post" class="smart-form">{{token()}}{% for k,label,desc,default in [('smart_live','تحلیل زنده صوت و IVR','تشخیص سیگنال، زمان‌بندی DTMF و انتظار تطبیقی تماس','0'),('smart_speed','سرعت تطبیقی فکس','تنظیم سقف سرعت بر اساس سابقه مقصد','1'),('smart_modem','انتخاب هوشمند مودم','ترجیح مودم مناسب بر اساس نتیجه ارسال','1')] %}<label class="smart-row"><span><strong>{{label}}</strong><small>{{desc}}</small></span><span class="smart-toggle"><input type="checkbox" role="switch" name="{{k}}" value="1" {{'checked' if settings.get(k,default)=='1' else ''}}><span class="smart-track" aria-hidden="true"></span><span class="smart-on">فعال</span><span class="smart-off">غیرفعال</span></span></label>{% endfor %}<div class="smart-footer"><small>فقط ارسال‌های جدید</small><button>ذخیره تنظیمات هوشمند</button></div></form><div class="smart-actions"><form method="post" action="/smart/action/diagnose">{{token()}}<button class="secondary">بررسی سلامت زیرساخت</button></form><form method="post" action="/smart/action/prepare">{{token()}}<button>آماده‌سازی زیرساخت</button></form><form method="post" action="/smart/action/disable">{{token()}}<button class="secondary">غیرفعال‌سازی مسیر زنده</button></form></div><div data-live-region="smart-diagnostic"><p><strong>{{ {'ready':'زیرساخت آماده است','blocked':'تماس یا فکس فعال؛ تغییر انجام نشد','failed':'آماده‌سازی ناموفق','disabled':'مجوز مسیر زنده غیرفعال شد','checking':'در حال بررسی'}.get(smart_diag.get('state'),'هنوز بررسی نشده') }}</strong></p>{% for check in smart_diag.get('checks',[]) %}<div class="smart-row"><span>{{check.label}}</span><strong>{{'آماده' if check.ok else 'نیازمند بررسی'}}</strong><small dir="ltr">{{'—' if check.detail in ['True','False'] else check.detail}}</small></div>{% endfor %}<p>{{smart_diag.get('message','')}}</p></div><details><summary>جزئیات فنی</summary><p>تایمر داخلی T.30 هنوز قابل تنظیم مستقل نیست؛ وضعیت مسیر زنده تابع زیرساخت سرور است.</p></details></section><section id="software-update" class="upgrade-shell"><div class="upgrade-hero"><div><small>SOFTWARE UPDATE</small><h2>مرکز به‌روزرسانی</h2><p>مدیریت نسخه و نصب امن نرم‌افزار</p></div><div class="upgrade-icon" aria-hidden="true">↻</div></div><div id="upgrade-connection" role="status" class="muted">در حال اتصال</div><div data-upgrade-poll>{{upgrade_html|safe}}</div><script src="/assets/upgrade.js" defer></script><p class="muted">فقط نسخه تاییدشده مخزن رسمی نصب می‌شود. در زمان ارسال فعال، نصب مجاز نیست.</p></section><section id="send-defaults"><h2>پیش‌فرض ارسال فکس</h2><form action="/defaults" method="post">{{token()}}<div class="formgrid">{% for key,label,lo,hi in [('answer_wait','مکث پس از پاسخ (ثانیه)',0,60),('ring_wait','انتظار پاسخ (ثانیه)',15,180),('post_wait','مکث پس از DTMF (ثانیه)',0,60),('delay','تاخیر ارسال (دقیقه)',0,10080),('retries','تلاش مجدد قبل از شماره‌گیری',0,3)] %}<div class="field"><label>{{label}}</label><input type="number" name="{{key}}" min="{{lo}}" max="{{hi}}" value="{{defaults[key]}}" required></div>{% endfor %}</div><div class="field"><label>مکث پیش‌فرض قبل از شماره داخلی (ثانیه)</label><input type="number" name="ivr_wait" min="0" max="60" value="{{defaults.ivr_wait}}" required></div><button>ذخیره پیش‌فرض‌ها</button></form></section>{% endif %}{% if tab in ['settings','account'] %}<section><h2>مسیرهای IVR ذخیره‌شده من</h2>{% for p in profiles %}<form action="/fax-profile/delete" method="post">{{token()}}<input type="hidden" name="number" value="{{p.number}}"><span dir="ltr">{{p.number}} · {{p.dtmf}}</span><button class="secondary">حذف مسیر</button></form>{% else %}<p class="muted">هنوز مسیری ذخیره نشده است.</p>{% endfor %}</section>{% endif %}{% if session.role=='admin' and tab in ['settings','lines'] %}<section id="fax-lines"><h2>خطوط و مودم‌های ایزابل</h2><p class="muted">اطلاعات از دیتابیس اصلی ایزابل خوانده می‌شود؛ وجود دستگاه معادل آنلاین بودن نیست.</p><div class="scroll"><table><tr><th>نام فکس</th><th>داخلی</th><th>Caller ID</th><th>مودم</th><th>وضعیت دستگاه</th></tr>{% for l in lines %}<tr><td>{{l.name}}</td><td>{{l.extension}}</td><td>{{l.clid_number}}</td><td>{{l.dev_id}}</td><td><span class="pill">{{'دستگاه موجود' if l.device_present else 'دستگاه یافت نشد'}}</span></td></tr>{% else %}<tr><td colspan="5" class="empty">Virtual Fax شناسایی نشده است. در صورت نیاز در بخش Fax ایزابل یک Virtual Fax تعریف کنید.</td></tr>{% endfor %}</table></div></section>{% endif %}
{% if session.role=='admin' and tab in ['settings','integration'] %}<section><h2>منابع فکس ایزابل</h2><p>{{legacy.get('legacy_status','در انتظار اجرای همگام‌سازی')}}</p><pre style="white-space:pre-wrap">{{legacy.get('legacy_inventory','')}}</pre><p class="muted">آرشیو قدیمی فقط برای مدیر وارد می‌شود. عدم وجود سند یا لاگ به معنای موفقیت ارسال نیست.</p></section><section><h2>سیاست ارسال اختصاصی Asterisk</h2><form action="/settings" method="post">{{token()}}<p class="muted">ارسال فعال است؛ شماره‌های معتبر از مسیر خروجی ایزابل شماره‌گیری می‌شوند.</p><div class="field"><label>پیشوند خروجی خودکار (اختیاری)</label><input name="dial_prefix" dir="ltr" maxlength="8" value="{{settings.get('dial_prefix','')}}" placeholder="مثلا 9"><small class="muted">فقط هنگام شماره‌گیری به مقصد اضافه می‌شود؛ در تاریخچه شماره اصلی ثبت می‌شود.</small></div><button>ذخیره</button></form></section>{% endif %}
{% if session.role=='admin' and tab in ['settings','admin'] %}<section id="organizational-boxes"><div class="eyebrow">ORGANIZATIONAL MAILBOXES</div><h2>صندوق‌های سازمانی و دسترسی</h2><p class="muted">صندوق‌های شناسایی‌شده از فکس مجازی ایزابل؛ شماره عمومی را مدیر تایید می‌کند. مسیرهای ناشناخته فقط برای مدیر قابل مشاهده‌اند.</p><form action="/mailbox" method="post">{{token()}}<div class="formgrid"><div><label>داخلی فکس ایزابل</label><input name="did" required placeholder="6100"></div><div><label>نام واحد</label><input name="label" required placeholder="فروش"></div><div><label>شماره عمومی (اختیاری)</label><input name="public_number" dir="ltr"></div><div><label>مالک صندوق</label><select name="owner">{% for u in users %}<option>{{u.name}}</option>{% endfor %}</select></div></div><button>ثبت / ویرایش صندوق</button></form><div class="protocol-grid">{% for b in boxes %}<div class="protocol-item"><b>{{b.label}}</b><p dir="ltr">{{b.did}} · {{b.public_number or '—'}}</p><small>مالک: {{b.owner}}</small><form action="/mailbox/members" method="post">{{token()}}<input type="hidden" name="did" value="{{b.did}}">{% for u in users if u.role=='operator' %}<label class="member-row"><input type="checkbox" name="members" value="{{u.name}}" {{'checked' if (b.did,u.name) in members else ''}}>{{u.name}}</label>{% else %}<small>کاربر عملیاتی تعریف نشده است.</small>{% endfor %}<button class="secondary">ذخیره دسترسی‌ها</button></form></div>{% endfor %}</div><details><summary>کشف خودکار مسیرهای IVR و ورودی ایزابل ({{route_candidates|length}})</summary><p class="muted">فهرست مقصدهای ثابت Dialplan، بدون تغییر تنظیمات. مسیرهای چندمرحله‌ای و شرط زمانی باید توسط مدیر بررسی شوند.</p><div class="scroll"><table><thead><tr><th>Context</th><th>شماره / گزینه</th><th>مقصد ثابت</th></tr></thead><tbody>{% for x in route_candidates %}<tr><td dir="ltr">{{x.context}}</td><td dir="ltr">{{x.extension}}</td><td dir="ltr">{{x.target}}</td></tr>{% else %}<tr><td colspan="3">هنوز مسیر قابل خواندن ثبت نشده است.</td></tr>{% endfor %}</tbody></table></div></details></section><section id="fax-users"><h2>کاربران</h2><form action="/user" method="post">{{token()}}<input name="name" placeholder="نام کاربری"><input name="password" type="password" minlength="1" placeholder="رمز"><button>ایجاد کاربر</button></form>{% for u in users %}<p>{{u.name}} — {{u.role}}</p>{% if u.role=='operator' %}<form action="/user-policy" method="post">{{token()}}<input type="hidden" name="owner" value="{{u.name}}"><label><input type="checkbox" name="can_send" value="yes" {{'checked' if u.can_send else ''}}> مجوز ارسال فکس</label><button class="secondary">ذخیره</button></form>{% endif %}{% endfor %}</section>{% endif %}
{% if session.role=='admin' and tab=='settings' %}<section id="bale"><h2>اتصال به پیام‌رسان بله</h2><p class="muted">فقط به گفت‌وگوی تعیین‌شده توسط مدیر. پیام یا سند جدید؛ فکس‌های قدیمی خودکار ارسال نمی‌شوند.</p><form method="post" action="/bale/settings">{{token()}}<div class="formgrid"><div class="field"><label>Bot Token</label><input type="password" name="bot_token" autocomplete="new-password" placeholder="خالی = حفظ توکن قبلی"></div><div class="field"><label>Chat ID</label><input name="chat_id" dir="ltr" value="{{settings.get('bale_chat','')}}"></div></div><div class="field"><label>نوع اعلان</label><select name="mode">{% for k,v in [('off','غیرفعال'),('text','فقط پیام'),('pdf','پیام همراه PDF')] %}<option value="{{k}}" {{'selected' if settings.get('bale_mode','off')==k else ''}}>{{v}}</option>{% endfor %}</select></div><button>ذخیره تنظیمات بله</button></form><form method="post" action="/bale/test">{{token()}}<button class="secondary">ارسال پیام آزمایشی</button></form></section><section id="fax-api"><h2>API توسعه‌دهندگان</h2><p class="muted">کلید فقط برای کاربر اپراتور؛ دسترسی محدود به فکس‌های همان کاربر.</p><form method="post" action="/api-key">{{token()}}<select name="owner">{% for u in users if u.role=='operator' %}<option>{{u.name}}</option>{% endfor %}</select><button>ایجاد کلید</button></form>{% for k in keys %}<form method="post" action="/api-key/{{k.id}}/revoke">{{token()}}{{k.owner}} · {{k.created|datefa}} <button class="secondary">ابطال کلید</button></form>{% endfor %}<p dir="ltr">GET /api/v1/faxes · POST /api/v1/faxes · GET /api/v1/faxes/&lt;id&gt;</p></section>{% endif %}{% if tab=='account' %}<section><h2>تغییر رمز عبور</h2><form action="/password" method="post">{{token()}}<input type="password" name="old" placeholder="رمز فعلی"><input type="password" name="password" minlength="1" placeholder="رمز جدید"><button>تغییر رمز</button></form></section>{% endif %}</main>"""

DETAIL="""{% set tab='dashboard' %}{{ sidebar(tab) }}<main>{% for category,message in ([] if request.args.get('_live')=='1' else get_flashed_messages(with_categories=true)) %}<div class="notice {{category}}">{{message}}</div>{% endfor %}<div class="top"><div><a href="{{list_return}}">صندوق فکس ←</a><h1>جزئیات سند</h1><span class="liveindicator" data-live-indicator role="status">به‌روزرسانی خودکار</span><script src="/assets/live.js" defer></script></div><a class="btn secondary" href="{{list_return}}">بازگشت</a></div><div class="hero documenthero"><div><div class="eyebrow">SANE FAX / DOCUMENT</div><h2>پرونده فکس</h2><p>مشاهده سند، وضعیت انتقال و پیگیری</p></div><div class="heroart" aria-hidden="true">▤</div></div><section data-live-region="document"><div class="row"><h2 dir="ltr">{{r.number or '—'}}</h2><span class="pill {{r.status}}">{{{'success':'ارسال موفق','received':'دریافت موفق','failed':'ناموفق','cancelled':'لغو شده','queued':'در صف','dispatching':'در حال ارسال','unknown':'نامشخص','imported':'دریافتی آرشیوی','legacy_sent':'ارسال تایید نشده'}.get(r.status,'نامشخص')}}</span></div><div class="formgrid documentmetrics"><div><small>تاریخ ثبت</small><p>{{r.created|datefa}}</p></div><div><small>جهت</small><p>{{'دریافتی' if r.direction=='in' else 'ارسالی'}}</p></div>{% if r.direction=='in' %}<div><small>صندوق سازمانی</small><p>{{mailbox_info.label if mailbox_info else 'تعیین‌تکلیف‌نشده'}}</p></div><div><small>شماره مقصد ثبت‌شده / داخلی</small><p dir="ltr">{{mailbox_info.public_number if mailbox_info and mailbox_info.public_number else '—'}} / {{r.did or '—'}}</p></div>{% endif %}<div><small>صفحات سند</small><p>{{r.document_pages or '—'}}</p></div><div><small>صفحات منتقل‌شده</small><p>{{r.pages if r.source=='SaneFax' else '—'}}</p></div></div>{% if diagnosis %}<div class="diagnosis-card {{'good' if diagnosis.code=='SUCCESS' else 'uncertain'}}"><div class="diagnosis-head"><span class="diagnosis-symbol">{{'✓' if diagnosis.code=='SUCCESS' else '!'}}</span><div><div class="eyebrow">SMART FAX / ROOT CAUSE</div><h3>{{diagnosis.title}}</h3><p>{{diagnosis.summary}}</p></div></div><div class="diagnosis-meta"><div><small>محل احتمالی مشکل</small><strong>{{diagnosis.location}}</strong></div><div><small>اطمینان تشخیص</small><strong>{{diagnosis.certainty}}</strong></div></div><div class="diagnosis-action"><strong>اقدام پیشنهادی</strong><p>{{diagnosis.action}}</p></div>{% if diagnosis.checks %}<details {{'open' if diagnosis.code!='SUCCESS' else ''}}><summary>شواهد تشخیص</summary>{% for x in diagnosis.checks %}<div class="diagnosis-row"><span class="diagnosis-dot {{x.state}}">{{'✓' if x.state=='done' else '×' if x.state=='failed' else '!' if x.state=='warn' else '○'}}</span><div><strong>{{x.label}}</strong><small>{{x.detail}}</small></div></div>{% endfor %}</details>{% endif %}{% if diagnosis.code=='PRE_DIS' %}<div class="diagnosis-history"><div><small>شکست T1 همین مسیر در ۷ روز</small><b>{{diagnosis.history.t1_count}}</b></div><div><small>مودم‌های درگیر</small><b>{{diagnosis.history.modem_count}}</b></div><div><small>ارسال موفق سایر مقصدها</small><b>{{diagnosis.history.other_success}}</b></div></div>{% endif %}{% if session.role=='admin' %}<details><summary>توضیحات فنی مدیر شبکه · {{diagnosis.code}}</summary><p>{{diagnosis.technical}}</p><p class="muted">{{reason}}</p></details>{% endif %}<small class="muted">نتیجه بر اساس شواهد ثبت‌شده همان ارسال و سابقه محدود قبلی است؛ آزمون زنده سلامت سرور یا مسیر مخابراتی محسوب نمی‌شود.</small></div>{% elif r.status not in ['success','received'] %}<div class="note">{{reason}}</div>{% endif %}{% if r.direction=='out' %}<div class="fax-timeline"><div class="timeline-heading"><div><small>FAX DELIVERY TIMELINE</small><h3>مراحل واقعی ارسال</h3></div><span class="pill {{r.status}}">{{'موفق' if r.status=='success' else 'ناموفق' if r.status=='failed' else 'در انتظار نتیجه'}}</span></div>{% for e in timeline %}<div class="tl-row {{e.state}}"><span class="tl-dot">{{'✓' if e.state=='done' else '!' if e.state=='warn' else '×' if e.state=='failed' else '○'}}</span><div><strong>{{e.label}}</strong><small>{{e.detail}}</small></div><time dir="ltr">{{e.time}}</time></div>{% else %}<p class="muted">شواهد نشست هنوز در دسترس نیست.</p>{% endfor %}<div class="tl-row {{'done' if r.status=='success' else 'failed' if r.status=='failed' else 'pending'}}"><span class="tl-dot">{{'✓' if r.status=='success' else '×' if r.status=='failed' else '○'}}</span><div><strong>نتیجه انتقال سند</strong><small>{{r.pages}} از {{r.document_pages or '—'}} صفحه</small></div></div></div><div class="routecard"><div class="eyebrow">FAX PROTOCOL ANALYZER</div><h3>تحلیل پروتکل و کیفیت ارتباط</h3><div class="protocol-grid">{% for p in protocol %}<div class="protocol-item {{p.state}}"><b>{{p.label}}</b><small>{{p.description}}</small><p>{{'✓' if p.state=='done' else '!' if p.state=='warn' else '×' if p.state=='failed' else '○'}} {{p.detail}}</p></div>{% endfor %}</div>{% set peer=session_report.get('remote',{}) %}{% set selected=session_report.get('negotiated',{}) %}{% if peer %}<h3>قابلیت‌های اعلام‌شده گیرنده</h3><div class="protocol-grid">{% for key,label in [('equipment','موتور مقصد'),('station','شناسه ایستگاه'),('max_speed','سقف سرعت گیرنده'),('formats','فرمت‌های پشتیبانی‌شده'),('resolution','وضوح گیرنده'),('capability','ابعاد سند'),('support','امکانات گیرنده')] %}{% if peer.get(key) %}<div class="protocol-item"><small>{{label}}</small><b dir="ltr">{{peer[key]|join(' / ') if peer[key] is not string and peer[key] is iterable else peer[key]}}</b></div>{% endif %}{% endfor %}</div>{% endif %}{% if selected.get('modulation') or selected.get('format') %}<p>مدولاسیون: <bdi>{{selected.get('modulation','—')}}</bdi> · فشرده‌سازی: <bdi>{{selected.get('format','—')}}</bdi></p>{% endif %}<small>رویدادهای صریح و فریم‌های HDLC تاییدشده با پاسخ OK مودم نمایش داده می‌شوند. نبود شاهد، اثبات نبود سیگنال نیست. پایش مستقل صوت دوطرفه و RTP هنوز اندازه‌گیری نشده است.</small></div>{% if r.status in ["queued","dispatching","unknown"] %}<form method="post" action="/cancel/{{r.id}}"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}"><button class="secondary">لغو ارسال</button></form>{% endif %}<div class="routecard"><h3>مسیر برنامه‌ریزی‌شده ارسال</h3><div class="routeflow"><span>مقصد <bdi>{{r.number}}</bdi></span><i>←</i><span>شماره‌گیری <bdi>{{r.dial_number or 'هنوز انجام نشده'}}</bdi></span>{% if r.dtmf %}<i>←</i><span>مکث {{r.answer_wait}} ثانیه</span><i>←</i><span>IVR / DTMF <bdi>{{r.dtmf}}</bdi></span><i>←</i><span>مکث {{r.post_wait}} ثانیه</span>{% endif %}<i>←</i><span>انتقال فکس</span></div><p class="muted">زمان انتظار درخواستی: {{r.ring_wait}} ثانیه{% if route %} · سقف واقعی شماره‌گیری مسیر آزمایشی: {{route.ring}} ثانیه{% else %} (مسیر معمول HylaFAX؛ این زمان اعمال نمی‌شود){% endif %} · تلاش پردازش: {{r.attempts}}{% if r.engine_id %} · شناسه HylaFAX: {{r.engine_id}} · شماره‌گیری واقعی: {{r.engine_dials}}{% endif %} · تلاش مجدد پیش از شماره‌گیری: {{r.max_retries}}</p><p class="muted">این مسیر تنظیم‌شده است؛ مکث IVR تابع مودم است و شمارش بوق از این گزارش قابل اثبات نیست.</p></div>{% if route %}<div class="routecard"><h3>مسیر هوشمند آزمایشی</h3><p>سقف انتظار پاسخ: {{route.ring}} ثانیه · مکث IVR تنظیم‌شده: {{r.answer_wait}} ثانیه</p><p>مسیر IVR صریح در نسخه جدید بر اساس مکث تنظیم‌شده اجرا می‌شود؛ تحلیل صوت مانع ارسال داخلی نیست. این زمان‌ها مربوط به T.30 مودم نیستند.</p><details><summary>گزارش خام رویدادهای مسیر</summary>{% for e in events %}<p>{{e.at|datefa}} · {{ {'dial':'مجوز مصرف شد؛ شماره‌گیری','answer':'پاسخ مسیر مقصد','scan':'نتیجه تحلیل صوت','silence':'نتیجه بررسی سکوت','dtmf':'اجرای ارسال داخلی','handoff':'تحویل مسیر به مودم','hangup':'پایان مسیر؛ شمارنده سیگنال احتمالی CED','dial_end':'نتیجه شماره‌گیری'}.get(e.event,e.event) }} · <bdi>{{e.detail}}</bdi></p>{% endfor %}</details><small>تشخیص فرکانس نشانه احتمالی است؛ تنها گزارش HylaFAX انتقال را تایید می‌کند.</small></div>{% endif %}{% if plan %}<div class="routecard"><h3>تنظیمات تطبیقی ارسال</h3><p>سقف سرعت: {{plan.speed}} بیت بر ثانیه · تعداد مکث مودم: {{plan.pause_count}} · مودم درخواستی: <bdi>{{plan.modem}}</bdi></p><p>{{ {'baseline':'پروفایل پایه','training':'کاهش سرعت بعد از شکست آموزش','known':'حفظ تنظیم موفق قبلی','remote_capability':'سقف سرعت بر اساس DIS و قابلیت اعلام‌شده در آخرین ارسال موفق','t1':'شکست مذاکره اولیه؛ ترجیح مودم جایگزین، بدون ادعای رفع مشکل با کاهش سرعت'}.get(plan.reason,plan.reason) }}</p><small>سقف سرعت درخواستی است، نه سرعت واقعی مذاکره‌شده. مکث‌ها زمان‌بندی صوتی زنده نیستند.</small></div>{% endif %}{% if observation %}<div class="routecard"><h3>تحلیل واقعی موتور فکس</h3><p>مودم: <bdi>{{observation.modem}}</bdi> · شناسه ارتباط: <bdi>{{observation.commid}}</bdi></p><p>زمان تا CONNECT مودم: {{observation.connect_seconds if observation.connect_seconds is not none else 'نامشخص'}} ثانیه · مدت جلسه: {{observation.duration_seconds if observation.duration_seconds is not none else 'نامشخص'}} ثانیه</p><p>{{ {'t1':'شکست مذاکره اولیه؛ آزمون بعدی می‌تواند روی مودم دیگر انجام شود','training':'شکست آموزش یا کیفیت انتقال','success':'انتقال تایید شده توسط موتور','failed':'ارسال ناموفق'}.get(observation.outcome,observation.outcome) }}</p><small>شواهد گزارش HylaFAX؛ CONNECT معادل پاسخ SIP یا تایید CED نیست. انتخاب تطبیقی فقط برای ارسال جدید کاربر اعمال می‌شود.</small></div>{% endif %}{% endif %}{% if r.direction=='out' and r.source=='SaneFax' and r.status in ['failed','cancelled','success'] and not (r.status=='failed' and r.pages) and has_pdf %}<div class="row"><a class="btn" href="/job/{{r.id}}/resend">↻ ارسال مجدد / ویرایش</a></div>{% endif %}{% if has_pdf %}<div class="row"><a class="btn" href="/document/{{r.id}}?view=1" target="_blank" rel="noopener">مشاهده و چاپ PDF</a><a class="btn secondary" href="/document/{{r.id}}">دانلود PDF</a></div>{% else %}<p class="muted">فایل سند موجود نیست.</p>{% endif %}{% if session.role=='admin' and bale_configured and r.direction=='in' and r.status=='received' and has_pdf %}<form method="post" action="/job/{{r.id}}/bale"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}"><button class="secondary">ارسال PDF به بله</button></form>{% endif %}</section><section><h2>یادداشت و پیگیری</h2><form method="post" action="/job/{{r.id}}/note"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}"><textarea name="note" maxlength="2000" rows="4">{{note}}</textarea><button>ذخیره یادداشت</button></form><div class="row"><form method="post" action="/job/{{r.id}}/review"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}"><button class="secondary">{{'بررسی شده' if r.reviewed else 'ثبت بررسی'}}</button></form>{% if r.status not in ['queued','dispatching','unknown'] %}<form method="post" action="/job/{{r.id}}/archive"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}"><button class="secondary">{{'بازگردانی از آرشیو' if r.archived else 'آرشیو'}}</button></form><form method="post" action="/job/{{r.id}}/hide"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="back" value="{{list_return}}"><button class="secondary">{{'بازگردانی' if r.hidden else 'حذف از پنل'}}</button></form>{% endif %}</div></section><section data-live-region="views"><h2>سابقه مشاهده سند</h2>{% for v in views %}<p>{{v.viewer}} · اولین مشاهده {{v.first_seen|datefa}} · آخرین مشاهده {{v.last_seen|datefa}}</p>{% else %}<p class="muted">هنوز مشاهده نشده است.</p>{% endfor %}</section><details><summary>جزئیات فنی</summary><div data-live-region="technical"><p dir="ltr">{{r.detail}}</p><p>شماره شماره‌گیری‌شده: {{r.dial_number or '—'}} · تلاش پردازش: {{r.attempts}}</p></div></details></main>"""
