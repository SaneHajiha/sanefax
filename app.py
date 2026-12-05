import os, re, time, uuid, secrets, hmac, sqlite3, ipaddress, csv, io, json, hashlib, subprocess
from pathlib import Path
from datetime import datetime
from flask import Flask, request, session, redirect, abort, send_file, render_template_string, Response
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
 CREATE TABLE IF NOT EXISTS notes(job TEXT PRIMARY KEY,note TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS user_policy(owner TEXT PRIMARY KEY,can_send INTEGER NOT NULL DEFAULT 1);
 CREATE TABLE IF NOT EXISTS api_keys(id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, owner TEXT NOT NULL, created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY,owner TEXT NOT NULL,job TEXT NOT NULL UNIQUE,created INTEGER NOT NULL,seen INTEGER DEFAULT 0);""")
 for col,definition in [('did',"TEXT DEFAULT ''"),('due','INTEGER DEFAULT 0'),('started','INTEGER DEFAULT 0'),('source',"TEXT DEFAULT 'SaneFax'"),('archived','INTEGER DEFAULT 0'),('reviewed','INTEGER DEFAULT 0'),('attempts','INTEGER DEFAULT 0'),('max_retries','INTEGER DEFAULT 0'),('dtmf',"TEXT DEFAULT ''"),('answer_wait','INTEGER DEFAULT 0'),('ring_wait','INTEGER DEFAULT 90'),('post_wait','INTEGER DEFAULT 0'),('document_pages','INTEGER DEFAULT 0'),('dial_number',"TEXT DEFAULT ''"),('stage',"TEXT DEFAULT ''")]:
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
 if extension and form.get('dtmf','').strip():abort(400)
 if mode=='direct':
  if extension or form.get('dtmf','').strip():abort(400)
  digits=''
 elif extension:digits=extension
 elif mode=='ivr' and not digits:abort(400)
 if not re.fullmatch(r'[0-9,*#]{0,40}',digits) or (digits and not any(x.isdigit() or x in '*#' for x in digits)):abort(400)
 try:before=int(val('answer_wait',0));ring=int(val('ring_wait',90));after=int(val('post_wait',0))
 except (ValueError,TypeError):abort(400)
 if extension and not form.get('answer_wait'):
  before=int(defaults.get('default_ivr_wait',7))
 if not 0<=before<=60 or not 15<=ring<=180 or not 0<=after<=60:abort(400)
 return digits,before,ring,after
def send_defaults():
 with db() as c:s=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'default_%'").fetchall())
 return {k:int(s.get('default_'+k,v)) for k,v in [('answer_wait',0),('ring_wait',90),('post_wait',0),('retries',2),('delay',0),('ivr_wait',7)]}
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
def valid_job(c,i):
 if not re.fullmatch('[a-f0-9]{32}',i):abort(404)
 r=c.execute("SELECT * FROM jobs WHERE id=? AND (?='admin' OR owner=?)",(i,session['role'],session['user'])).fetchone()
 if not r:abort(404)
 return r
@app.post('/job/<i>/note')
def job_note(i):
 with db() as c:
  valid_job(c,i)
  c.execute('INSERT OR REPLACE INTO notes VALUES(?,?)',(i,request.form.get('note','')[:2000]));audit(c,'note '+i)
 return redirect('/job/'+i)
@app.post('/job/<i>/archive')
def job_archive(i):
 with db() as c:
  r=valid_job(c,i)
  if r['status'] in ('queued','dispatching','unknown'):abort(409)
  c.execute('UPDATE jobs SET archived=? WHERE id=?',(0 if r['archived'] else 1,i));audit(c,'archive '+i)
 return redirect('/job/'+i)
@app.get('/job/<i>')
def job_detail(i):
 with db() as c:
  r=valid_job(c,i)
  n=c.execute('SELECT note FROM notes WHERE job=?',(i,)).fetchone()
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  blocked=bool(c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown') AND id<>?",(i,)).fetchone())
 return render_template_string(BASE+DETAIL,r=r,note=n[0] if n else '',has_pdf=(R/'docs'/(i+'.pdf')).is_file(),reason=queue_reason(r,settings,blocked))
def count_pages(p):
 # Metadata only; bounded subprocess under the service account.
 try:
  with p.open('rb') as f:magic=f.read(4)
  if magic==b'%PDF':
   r=subprocess.run(['pdfinfo',str(p)],capture_output=True,text=True,timeout=10,env={**os.environ,'LC_ALL':'C'},check=True)
   match=re.search(r'^Pages:\s+(\d+)\s* return bool(re.fullmatch('[0-9]{3,18}',n))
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
 return render_template_string(BASE+'<div class="login"><h1>ورود به SaneFax</h1><p class="muted">مرکز مدیریت فکس سازمانی</p><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="name" value="admin" required><input type="password" name="password" required><button>ورود</button></form></div>')
@app.post('/logout')
def logout():session.clear();return redirect('/login')
@app.post('/job/<i>/review')
def review(i):
 with db() as c:
  valid_job(c,i)
  c.execute('UPDATE jobs SET reviewed=1 WHERE id=?',(i,));audit(c,'review '+i)
 return redirect('/job/'+i)
def date_bound(key,end):
 value=request.args.get(key,'')
 if not value:return 253402300799 if end else 0
 try:return int(datetime.strptime(value,'%Y-%m-%d').timestamp())+(86399 if end else 0)
 except ValueError:abort(400)
def visible(c):
 return c.execute("SELECT * FROM jobs WHERE (?='admin' OR owner=?) AND archived=? AND number LIKE ?  AND (?='' OR CAST(reviewed AS TEXT)=?) AND created>=? AND created<=? AND (?='' OR status=?) AND (?='' OR direction=?) ORDER BY created DESC LIMIT 1000",(session['role'],session['user'],1 if request.args.get('tab')=='archive' else 0,'%'+request.args.get('q','')[:50]+'%',request.args.get('reviewed',''),request.args.get('reviewed',''),date_bound('from',False),date_bound('to',True),request.args.get('status',''),request.args.get('status',''),request.args.get('direction',''),request.args.get('direction',''))).fetchall()
@app.get('/')
def index():
 with db() as c:
  rows=visible(c); contacts=[]
  blocked=bool(c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('dispatching','unknown')").fetchone())
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  boxes=c.execute('SELECT * FROM mailboxes').fetchall() if session['role']=='admin' else []
  users=c.execute('SELECT name,role,COALESCE((SELECT can_send FROM user_policy WHERE owner=users.name),1) AS can_send FROM users').fetchall() if session['role']=='admin' else []
  notices=c.execute("SELECT * FROM notifications WHERE (?='admin' OR owner=?) AND seen=0 ORDER BY created DESC LIMIT 50",(session['role'],session['user'])).fetchall()
  totals=dict(c.execute("SELECT status,count(*) FROM jobs WHERE (?='admin' OR owner=?) GROUP BY status",(session['role'],session['user'])).fetchall())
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
   x=dict(c.execute("SELECT direction,count(*) FROM jobs WHERE (?='admin' OR owner=?) AND created>=? AND created<? GROUP BY direction",(session['role'],session['user'],start,end)).fetchall())
   chart.append(dict(label=datetime.fromtimestamp(start).strftime('%m/%d'),incoming=x.get('in',0),outgoing=x.get('out',0)))
 return render_template_string(BASE+PAGE,rows=rows,legacy=legacy,totals=totals,contacts=contacts,settings=settings,boxes=boxes,users=users,notices=notices,lines=lines,keys=keys,profiles=profiles,defaults=send_defaults(),reasons={r['id']:queue_reason(r,settings,blocked) for r in rows},chart=chart,peak=max([1]+[max(x['incoming'],x['outgoing']) for x in chart]))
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
@app.post('/send')
def send():
 check_send_permission(session['user'])
 n=request.form.get('number','').translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'));f=request.files.get('file')
 if not number(n) or not f:abort(400)
 try:delay=int(request.form.get('delay') or send_defaults()['delay']); retries=int(request.form.get('retries') or send_defaults()['retries'])
 except ValueError:abort(400)
 if not 0<=delay<=10080 or not 0<=retries<=3:abort(400)
 opts=fax_options(request.form,session['user'],n)
 i=uuid.uuid4().hex;p=R/'docs'/i
 with p.open('xb') as out:f.save(out)
 with p.open('rb') as src:magic=src.read(4)
 if magic not in (b'%PDF',b'II*\0',b'MM\0*'):p.unlink();abort(400)
 with db() as c:
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),session['user'],int(time.time())+delay*60,retries,*opts,count_pages(p)));audit(c,'queue '+i)
  if request.form.get('remember')=='yes':
   c.execute('INSERT OR REPLACE INTO fax_profiles VALUES(?,?,?,?,?,?)',(session['user'],n,*opts))
 return redirect('/')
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
 with db() as c:rows=c.execute('SELECT id,direction,number,status,created,pages,attempts,reviewed FROM jobs WHERE owner=? ORDER BY created DESC LIMIT 100',(g.api_user,)).fetchall()
 return jsonify([dict(r) for r in rows])
@app.get('/api/v1/faxes/<i>')
def api_status(i):
 from flask import g,jsonify
 with db() as c:r=c.execute('SELECT id,direction,number,status,created,pages,attempts,reviewed FROM jobs WHERE id=? AND owner=?',(i,g.api_user)).fetchone()
 if not r:abort(404)
 return jsonify(dict(r))
@app.post('/api/v1/faxes')
def api_send():
 from flask import g,jsonify
 check_send_permission(g.api_user)
 n=request.form.get('number','');f=request.files.get('file')
 if not number(n) or not f:abort(400)
 try:delay=int(request.form.get('delay') or send_defaults()['delay']); retries=int(request.form.get('retries') or send_defaults()['retries'])
 except ValueError:abort(400)
 if not 0<=delay<=10080 or not 0<=retries<=3:abort(400)
 opts=fax_options(request.form,g.api_user,n)
 i=uuid.uuid4().hex;p=R/'docs'/i
 with db() as c:
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  if settings.get('enabled')!='yes' or n not in settings.get('destinations','').split():abort(403)
  with p.open('xb') as out:f.save(out)
  with p.open('rb') as src:magic=src.read(4)
  if magic not in (b'%PDF',b'II*\0',b'MM\0*'):p.unlink();abort(400)
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),g.api_user,int(time.time())+delay*60,retries,*opts,count_pages(p)))
 return jsonify(id=i,status='queued'),202
@app.post('/settings')
def settings():
 if session['role']!='admin':abort(403)
 prefix=request.form.get('dial_prefix','').strip()
 if not re.fullmatch(r'[0-9]{0,8}',prefix):abort(400)
 nums=request.form.get('destinations','').split()
 if len(nums)>100 or any(not number(n) for n in nums):abort(400)
 enabled=request.form.get('enabled')=='yes'
 if enabled and not nums:abort(400)
 with db() as c:
  for k,v in [('destinations',' '.join(nums)),('enabled','yes' if enabled else 'no'),('dial_prefix',prefix)]:
   c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
  audit(c,'outbound settings changed')
 return redirect('/')
@app.post('/cancel/<i>')
def cancel(i):
 with db() as c:
  c.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status='queued' AND (?='admin' OR owner=?)",(i,session['role'],session['user']))
  audit(c,'cancel '+i[:32])
 return redirect('/')
@app.after_request
def secure_headers(response):
 response.headers['Cache-Control']='no-store'
 response.headers['X-Content-Type-Options']='nosniff'
 response.headers['X-Frame-Options']='DENY'
 response.headers['Referrer-Policy']='no-referrer'
 response.headers['Content-Security-Policy']="default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
 return response
@app.post('/mailbox')
def mailbox():
 if session['role']!='admin':abort(403)
 did=request.form.get('did','');label=request.form.get('label','').strip()[:100];owner=request.form.get('owner','')
 if not number(did) or not label:abort(400)
 with db() as c:
  if not c.execute('SELECT 1 FROM users WHERE name=?',(owner,)).fetchone():abort(400)
  c.execute('INSERT OR REPLACE INTO mailboxes VALUES(?,?,?)',(did,label,owner));audit(c,'mailbox '+did)
 return redirect('/')
@app.post('/read-notices')
def read_notices():
 with db() as c:c.execute("UPDATE notifications SET seen=1 WHERE (?='admin' OR owner=?)",(session['role'],session['user']))
 return redirect('/')
@app.post('/retry/<i>')
def retry(i):
 with db() as c:
  r=c.execute("SELECT * FROM jobs WHERE id=? AND direction='out' AND status='failed' AND (?='admin' OR owner=?)",(i,session['role'],session['user'])).fetchone()
  if not r or not r['detail'].startswith(('Destination denied','Conversion or policy error')):abort(409)
  c.execute("UPDATE jobs SET status='queued',due=?,started=0,detail='' WHERE id=?",(int(time.time()),i));audit(c,'retry '+i)
 return redirect('/')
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
 if len(p)<16:abort(400)
 with db() as c:
  r=c.execute('SELECT password FROM users WHERE name=?',(session['user'],)).fetchone()
  if not check_password_hash(r[0],old):abort(403)
  c.execute('UPDATE users SET password=? WHERE name=?',(generate_password_hash(p),session['user']));audit(c,'password change')
 session.clear();return redirect('/login')

@app.post('/user')
def user():
 if session['role']!='admin':abort(403)
 n=request.form.get('name','');p=request.form.get('password','')
 if not re.fullmatch('[a-zA-Z0-9_-]{3,40}',n) or len(p)<16:abort(400)
 with db() as c:
  try:c.execute("INSERT INTO users VALUES(?,?,'operator')",(n,generate_password_hash(p)));audit(c,'create user '+n)
  except sqlite3.IntegrityError:abort(409)
 return redirect('/')
@app.get('/document/<i>')
def document(i):
 if not re.fullmatch('[a-f0-9]{32}',i):abort(404)
 with db() as c:r=c.execute("SELECT * FROM jobs WHERE id=? AND (?='admin' OR owner=?)",(i,session['role'],session['user'])).fetchone()
 if not r:abort(404)
 p=R/'docs'/(i+'.pdf')
 if not p.is_file():abort(404)
 return send_file(p,mimetype='application/pdf',as_attachment=request.args.get('view')!='1',download_name=i+'.pdf')
@app.get('/report')
def report():
 with db() as c:rows=visible(c)
 buf=io.StringIO();w=csv.writer(buf);w.writerow(['id','direction','number','status','created','document_pages','pages','stage','dial_number'])
 for r in rows:w.writerow([r[k] for k in ('id','direction','number','status','created','document_pages','pages','stage','dial_number')])
 return Response('\ufeff'+buf.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=fax.csv'})
BASE="""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SaneFax | مدیریت فکس</title><style>
:root{color-scheme:light;--bg:#f4f6fa;--panel:#fff;--ink:#17243a;--muted:#66758a;--line:#e4e9f1;--accent:#146bce;--soft:#eaf3ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.8 Tahoma,Arial,sans-serif}a{color:var(--accent);text-decoration:none}aside{width:242px;position:fixed;inset:0 0 0 auto;background:#10243e;color:#b9c9de;padding:26px 18px;overflow:auto}aside a{display:block;color:inherit;padding:11px 14px;border-radius:9px;margin:4px 0}aside a:hover,aside a.on{background:#21466d;color:#fff}.brand{font-size:25px;font-weight:bold;color:white;letter-spacing:1px;direction:ltr;text-align:right}.sub{font-size:11px;color:#a6bad2}.navlabel{font-size:11px;color:#8298b4;margin:25px 10px 8px}main{margin-right:242px;padding:28px 34px;max-width:1700px}.top{display:flex;justify-content:space-between;align-items:center;gap:14px;margin-bottom:24px}.top h1{font-size:24px;margin:0}.muted{color:var(--muted);font-size:12px}.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-bottom:24px}.metric,section{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;box-shadow:0 2px 6px #0f244008}.metric strong{display:block;font-size:30px;margin:6px 0}.metric small{color:var(--muted)}section{margin-bottom:20px}h2{font-size:17px;margin:0 0 18px}form.inline{display:inline}input,select,button,.btn{font:inherit;border:1px solid var(--line);border-radius:8px;padding:9px 13px;background:var(--panel);color:var(--ink);margin:3px}button,.btn{background:var(--accent);color:white;cursor:pointer;display:inline-block;border:0}button.secondary,.btn.secondary{background:var(--soft);color:var(--accent)}input[type=file]{max-width:100%}.filters{display:flex;flex-wrap:wrap;align-items:center;gap:5px;margin-bottom:18px}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}th{font-size:12px;background:var(--bg);color:var(--muted);font-weight:normal}td,th{padding:13px 10px;text-align:right;border-bottom:1px solid var(--line)}.pill{display:inline-block;border-radius:7px;background:var(--soft);color:var(--accent);padding:3px 9px;font-size:12px}.received,.success{background:#e2f5e9;color:#157344}.failed{background:#fee8e8;color:#ad3636}.unknown,.queued{background:#fff0d6;color:#875b0b}.empty{text-align:center;padding:45px;color:var(--muted)}.field{display:grid;gap:5px;margin:12px 0}.field label{font-weight:bold}.login{margin:9vh auto;max-width:440px;padding:34px;background:var(--panel);border:1px solid var(--line);border-radius:18px}.login input{width:100%;margin:7px 0}.login button{width:100%;margin:10px 0}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center}.note{border-right:3px solid var(--accent);padding:10px 15px;background:var(--soft);margin:12px 0}.navfoot{margin-top:24px} @media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#101827;--panel:#192537;--ink:#edf2fa;--muted:#a4b2c7;--line:#30405a;--accent:#64aaff;--soft:#243c59}button,.btn{background:#226ac2;color:white}}@media(max-width:850px){aside{position:static;width:auto;padding:15px}aside a{display:inline-block}aside .navlabel{display:none}main{margin:0;padding:16px}.cards{grid-template-columns:repeat(2,1fr)}.top{flex-wrap:wrap}}
.hero{display:flex;justify-content:space-between;align-items:center;gap:12px;background:linear-gradient(115deg,#102c50,#235db2);color:white;padding:25px;border-radius:18px;margin-bottom:22px}.hero h2{font-size:23px;margin:0}.hero p{margin:6px 0;color:#d4e5ff}.hero .btn{background:white;color:#174e94}.bars{display:flex;gap:18px;height:160px;align-items:stretch;direction:ltr}.day{flex:1;display:flex;flex-direction:column;text-align:center;min-width:0}.barpair{display:flex;gap:5px;align-items:flex-end;justify-content:center;flex:1;border-bottom:1px solid var(--line);background:repeating-linear-gradient(to top,transparent 0,transparent 29px,var(--line) 30px)}.barpair i{width:24%;background:#397ce2;border-radius:4px 4px 0 0}.barpair i+i{background:#18a582}.metric:hover{border-color:var(--accent);transform:translateY(-2px)}.metric{transition:.15s}.metric strong{color:var(--ink)}textarea{width:100%;padding:12px;border:1px solid var(--line);border-radius:8px;font:inherit;background:var(--panel);color:var(--ink)}@media(max-width:600px){.hero{align-items:flex-start;flex-direction:column}.hero h2{font-size:18px}.bars{gap:4px}}.version{font-size:10px;color:#8ab9ff}.sidefoot{position:absolute;bottom:22px;color:#8aa2bf;font-size:12px}.summary{margin-bottom:20px}.summary>summary,.advanced>summary,details>summary{cursor:pointer;color:var(--muted);padding:10px}.tabs{display:flex;gap:14px;overflow:auto;border-bottom:1px solid var(--line);margin:-8px 0 20px;white-space:nowrap}.tabs a{padding:10px 12px;color:var(--muted);border-bottom:2px solid transparent}.tabs a.selected{border-color:var(--accent);color:var(--accent);font-weight:bold}.modal{display:none;position:fixed;inset:0;z-index:10;background:#07152bb3;align-items:center;justify-content:center;padding:20px}.modal:target,.modal.opened{display:flex}.modalpanel{max-width:620px;width:100%;max-height:92vh;overflow:auto;background:var(--panel);border-radius:18px;padding:24px;box-shadow:0 20px 70px #0005}.modalhead,.modalactions{display:flex;align-items:center;justify-content:space-between}.modalhead a{font-size:26px}.modalpanel h3{font-size:14px;color:var(--muted);border-bottom:1px solid var(--line);padding-bottom:8px}.modalactions{justify-content:flex-end;margin-top:20px}.advanced{max-width:100%}.advanced[open]{flex-basis:100%}td,th{padding:10px 12px}.scroll tbody tr:hover{background:var(--bg)}aside{width:205px}main{margin-right:205px}.top{margin-bottom:20px} @media(max-width:850px){aside{width:auto}main{margin:0}.sidefoot{display:none}}.composer{padding:0;max-width:680px}.composebanner{background:linear-gradient(120deg,#102b50,#2468c8);color:#fff;padding:22px 26px;display:flex;justify-content:space-between}.composebanner h2{font-size:23px;margin:6px 0}.composebanner p,.composebanner small{color:#dbe9ff;margin:0}.composebanner a{font-size:27px;color:#fff}.composebody{padding:22px 26px}.step{display:grid;grid-template-columns:34px 1fr;gap:12px;margin-bottom:20px}.step>span{width:32px;height:32px;border-radius:10px;background:var(--soft);color:var(--accent);display:grid;place-items:center;font-weight:bold}.step h3{margin:0 0 8px;border:0;color:var(--ink)}.dest{width:100%;font-size:19px;letter-spacing:1px}.upload{border:2px dashed var(--line);border-radius:12px;display:grid;gap:6px;text-align:center;padding:20px;cursor:pointer;background:var(--bg)}.upload small{color:var(--muted)}.upload input{max-width:100%;margin:auto}.defaultsline{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}.defaultsline span{background:var(--soft);color:var(--accent);padding:5px 10px;border-radius:20px;font-size:12px}.composeadvanced{border:1px solid var(--line);border-radius:10px;padding:8px 12px}.formgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.formgrid input{width:100%;min-width:0}.composer .modalactions{padding:16px 26px;border-top:1px solid var(--line);margin:0}.composer .modalactions button{min-width:160px}@media(max-width:500px){.formgrid{grid-template-columns:1fr}.composebody{padding:14px}}.extensionbox{border:1px solid var(--line);border-radius:10px;margin-top:12px;padding:4px 12px}.extensionbox summary{color:var(--accent);font-weight:bold}.extensionbox input{width:100%}.stagehint{display:block;color:var(--muted);font-size:11px;max-width:230px;white-space:normal;margin-top:5px}.scroll tbody tr:nth-child(even){background:var(--bg)}.tabs a.selected{background:var(--soft);border-radius:8px 8px 0 0}.metric strong{font-variant-numeric:tabular-nums}.composer .upload:hover{border-color:var(--accent)}.dispatching{background:#e8efff;color:#2856b0}</style>"""
PAGE="""{% set tab=request.args.get('tab','dashboard') %}{% set labels={'received':'دریافت شده','success':'ارسال موفق','queued':'در صف','dispatching':'در حال ارسال','unknown':'نامشخص','failed':'ناموفق','cancelled':'لغو شده','imported':'آرشیو دریافتی','legacy_sent':'ثبت ارسال قدیمی'} %}{% macro token() %}<input type="hidden" name="csrf" value="{{session.csrf}}">{% endmacro %}
<aside><div class="brand">SaneFax<span class="version"> PRO</span></div><div class="sub">مدیریت فکس سازمانی · 0.11</div><div class="navlabel">فضای کاری</div><a class="{{'on' if tab in ['dashboard','inbox','sent','queue','failed','archive','compose'] else ''}}" href="/">▤ &nbsp; فکس‌ها</a>{% if session.role=='admin' %}<a class="{{'on' if tab in ['settings','admin','lines','integration'] else ''}}" href="/?tab=settings">⚙ &nbsp; تنظیمات</a>{% endif %}<div class="sidefoot">SaneFax Enterprise<br><small>نسخه آزمایشی ۰٫۱۱</small></div></aside>
<main><div class="top"><div><div class="muted">مرکز ارتباطات / فکس</div><h1>{{{'dashboard':'فکس‌ها','compose':'ارسال فکس جدید','inbox':'صندوق دریافتی','sent':'صندوق ارسالی','queue':'صف ارسال','failed':'فکس‌های ناموفق','contacts':'دفترچه مخاطبان','notices':'اعلان‌ها','admin':'مدیریت کاربران و صندوق‌ها','integration':'اتصال به ایزابل','account':'حساب کاربری','archive':'آرشیو','lines':'خطوط فکس و سلامت','settings':'تنظیمات'}.get(tab,'صندوق فکس')}}</h1></div><div class="row"><a class="btn secondary" href="/?tab=notices">اعلان‌ها ({{notices|length}})</a><a href="/?tab=account">{{session.user}}</a><form method="post" action="/logout" class="inline">{{token()}}<button class="secondary">خروج</button></form><a class="btn" href="#compose-dialog">＋ فکس جدید</a></div></div>
{% if tab=='dashboard' %}<details class="summary"><summary>آمار و سلامت سیستم</summary><div class="hero"><div><h2>مدیریت یکپارچه ارتباطات</h2><p>صندوق فکس، خطوط و وضعیت پردازش در یک نما</p></div><a class="btn" href="/?tab=compose">ارسال سند جدید</a></div><div class="cards">{% for name,count,link in [('دریافتی',totals.get('received',0)+totals.get('imported',0),'/?tab=inbox&direction=in'),('ارسال موفق',totals.get('success',0),'/?tab=sent&direction=out'),('در انتظار ارسال',totals.get('queued',0),'/?tab=queue&status=queued'),('ناموفق',totals.get('failed',0),'/?tab=failed&status=failed')] %}<a class="metric" href="{{link}}"><small>{{name}}</small><strong>{{count}}</strong><small>مشاهده صندوق ←</small></a>{% endfor %}</div><section><div class="row"><h2>فعالیت هفت روز اخیر</h2><span class="muted">آبی: دریافتی · سبز: ارسالی</span></div><div class="bars">{% for day in chart %}<div class="day"><div class="barpair"><i style="height:{{day.incoming/peak*100}}%" title="دریافتی: {{day.incoming}}"></i><i style="height:{{day.outgoing/peak*100}}%" title="ارسالی: {{day.outgoing}}"></i></div><small>{{day.label}}</small></div>{% endfor %}</div></section>{% if session.role=='admin' %}<section><h2>همگام‌سازی ایزابل</h2><p>{{legacy.get('legacy_status','هنوز گزارشی از همگام‌سازی دریافت نشده است.')}}</p><a href="/?tab=integration">جزئیات اتصال</a></section>{% endif %}</details>{% endif %}
{% if tab in ['dashboard','inbox','sent','queue','failed','archive'] %}<section><nav class="tabs">{% for key,label,url in [('dashboard','همه فکس‌ها','/'),('inbox','دریافتی','/?tab=inbox&direction=in'),('sent','ارسالی','/?tab=sent&direction=out'),('queue','صف ارسال','/?tab=queue&status=queued'),('failed','ناموفق','/?tab=failed&status=failed'),('archive','آرشیو','/?tab=archive')] %}<a class="{{'selected' if tab==key else ''}}" href="{{url}}">{{label}}</a>{% endfor %}</nav><div class="row"><h2>{{'آخرین فکس‌ها' if tab=='dashboard' else 'فهرست فکس‌ها'}}</h2><a class="btn secondary" href="{{request.full_path}}">↻ تازه‌سازی</a><a class="btn secondary" href="/report?{{request.query_string.decode('utf-8','replace')}}">خروجی CSV</a></div><form class="filters"><input type="hidden" name="tab" value="{{tab}}"><input name="q" value="{{request.args.get('q','')}}" placeholder="جستجوی شماره فکس"><select name="direction">{% for key,name in [('','همه مسیرها'),('in','دریافتی'),('out','ارسالی')] %}<option value="{{key}}" {{'selected' if request.args.get('direction','')==key else ''}}>{{name}}</option>{% endfor %}</select><select name="status"><option value="">همه وضعیت‌ها</option>{% for key,name in labels.items() %}<option value="{{key}}" {{'selected' if request.args.get('status')==key else ''}}>{{name}}</option>{% endfor %}</select><details class="advanced"><summary>جستجوی پیشرفته</summary><label>از تاریخ <input type="date" name="from" value="{{request.args.get('from','')}}"></label><label>تا تاریخ <input type="date" name="to" value="{{request.args.get('to','')}}"></label><select name="reviewed"><option value="">همه وضعیت‌های بررسی</option><option value="0" {{'selected' if request.args.get('reviewed')=='0' else ''}}>بدون بررسی</option><option value="1" {{'selected' if request.args.get('reviewed')=='1' else ''}}>بررسی شده</option></select></details><button>جستجو</button></form><div class="scroll"><table><thead><tr><th>تاریخ</th><th>کاربر</th><th>جهت</th><th>شماره طرف مقابل</th><th>صفحات (منتقل / سند)</th><th>تلاش</th><th>وضعیت فکس</th><th>بررسی</th><th>عملیات</th></tr></thead><tbody>{% for r in rows %}<tr><td>{{r.created|datefa}}</td><td>{{r.owner}}</td><td>{{'↓ دریافتی' if r.direction=='in' else '↑ ارسالی'}}</td><td dir="ltr">{{r.number or '—'}}</td><td dir="ltr">{{r.pages or 0}} / {{r.document_pages or '—'}}</td><td>{{r.attempts if r.source=='SaneFax' else '—'}}</td><td><span class="pill {{r.status}}">{{labels.get(r.status,r.status)}}</span><small class="stagehint">{{reasons[r.id]}}</small></td><td><span class="pill">{{'بررسی شده' if r.reviewed else 'بدون بررسی'}}</span></td><td><a class="btn secondary" href="/job/{{r.id}}">جزئیات</a>{% if r.status=='queued' %}<form class="inline" method="post" action="/cancel/{{r.id}}">{{token()}}<button class="secondary">لغو</button></form>{% elif r.status=='failed' and (r.detail.startswith('Destination denied') or r.detail.startswith('Conversion or policy error')) %}<form class="inline" method="post" action="/retry/{{r.id}}">{{token()}}<button>تلاش مجدد</button></form>{% endif %}</td></tr>{% else %}<tr><td colspan="9" class="empty">فکسی مطابق این فیلتر وجود ندارد.</td></tr>{% endfor %}</tbody></table></div></section>{% endif %}
<div id="compose-dialog" class="modal {{'opened' if tab=='compose' else ''}}"><div class="modalpanel composer"><div class="composebanner"><div><small> SANE FAX / NEW DOCUMENT </small><h2>ارسال فکس جدید</h2><p>سند را انتخاب کنید؛ باقی مراحل طبق تنظیمات ارسال انجام می‌شود.</p></div><a href="/" aria-label="بستن">×</a></div><form method="post" action="/send" enctype="multipart/form-data">{{token()}}<div class="composebody"><div class="step"><span>۱</span><div><h3>شماره مقصد</h3><input class="dest" name="number" dir="ltr" inputmode="tel" required placeholder="02100000000"><small class="muted">مسیر پیش‌فرض خروجی ایزابل</small><details class="extensionbox"><summary>＋ شماره داخلی فکس مقصد (اختیاری)</summary><div class="field"><label>شماره داخلی مقصد</label><input name="destination_extension" inputmode="tel" dir="ltr" maxlength="20" placeholder="123"></div><small class="muted">پس از پاسخ، به مدت پیش‌فرض {{defaults.ivr_wait}} ثانیه مکث می‌کند و داخلی را شماره‌گیری می‌کند.</small></details></div></div><div class="step"><span>۲</span><div><h3>انتخاب سند</h3><label class="upload"><strong>افزودن فایل فکس</strong><small>PDF / TIFF · حداکثر ۱۵ مگابایت</small><input type="file" name="file" accept=".pdf,.tif,.tiff" required></label></div></div><div class="defaultsline"><span>انتظار پاسخ: {{defaults.ring_wait}} ثانیه</span><span>تلاش پردازش: {{defaults.retries}}</span><span>تاخیر: {{defaults.delay}} دقیقه</span></div><details class="composeadvanced"><summary>۳ · تنظیمات پیشرفته و IVR</summary><div class="field"><label>نوع مسیر</label><select name="route_mode"><option value="auto">خودکار / مسیر ذخیره‌شده</option><option value="direct">مستقیم، بدون DTMF</option><option value="ivr">IVR با داخلی یا رشته DTMF</option></select></div><div class="field"><label>مسیر IVR (مثال: ,,,,,,,123)</label><input name="dtmf" dir="ltr" maxlength="40" placeholder="خالی: مستقیم یا مسیر ذخیره‌شده"><small class="muted">هر ویرگول یک ثانیه مکث؛ عدد، * و # مجاز هستند.</small></div><div class="formgrid">{% for key,label,lo,hi in [('answer_wait','مکث پس از پاسخ',0,60),('ring_wait','حداکثر انتظار پاسخ',15,180),('post_wait','مکث پس از DTMF',0,60),('delay','زمان‌بندی (دقیقه)',0,10080),('retries','تلاش مجدد قبل از شماره‌گیری',0,3)] %}<div class="field"><label>{{label}}</label><input name="{{key}}" type="number" min="{{lo}}" max="{{hi}}" placeholder="{{defaults[key]}}"></div>{% endfor %}</div><label><input type="checkbox" name="remember" value="yes"> ذخیره مسیر IVR همین شماره برای ارسال بعدی</label><p class="muted">اگر نتیجه انتقال نامشخص باشد، سند خودکار دوباره ارسال نمی‌شود.</p></details></div><div class="modalactions"><a class="btn secondary" href="/">انصراف</a><button>ثبت و ارسال فکس ←</button></div></form></div></div>
{% if tab=='notices' %}<section><h2>اعلان‌های خوانده نشده ({{notices|length}})</h2>{% for n in notices %}<p>فکس جدید <a href="/document/{{n.job}}">دانلود سند</a></p>{% else %}<p class="muted">اعلان جدید ندارید.</p>{% endfor %}<form action="/read-notices" method="post">{{token()}}<button>علامت‌گذاری خوانده شده</button></form></section>{% endif %}
{% if session.role=='admin' and tab=='settings' %}<section><h2>پیش‌فرض ارسال فکس</h2><form action="/defaults" method="post">{{token()}}<div class="formgrid">{% for key,label,lo,hi in [('answer_wait','مکث پس از پاسخ (ثانیه)',0,60),('ring_wait','انتظار پاسخ (ثانیه)',15,180),('post_wait','مکث پس از DTMF (ثانیه)',0,60),('delay','تاخیر ارسال (دقیقه)',0,10080),('retries','تلاش مجدد قبل از شماره‌گیری',0,3)] %}<div class="field"><label>{{label}}</label><input type="number" name="{{key}}" min="{{lo}}" max="{{hi}}" value="{{defaults[key]}}" required></div>{% endfor %}</div><div class="field"><label>مکث پیش‌فرض قبل از شماره داخلی (ثانیه)</label><input type="number" name="ivr_wait" min="0" max="60" value="{{defaults.ivr_wait}}" required></div><button>ذخیره پیش‌فرض‌ها</button></form></section>{% endif %}{% if tab in ['settings','account'] %}<section><h2>مسیرهای IVR ذخیره‌شده من</h2>{% for p in profiles %}<form action="/fax-profile/delete" method="post">{{token()}}<input type="hidden" name="number" value="{{p.number}}"><span dir="ltr">{{p.number}} · {{p.dtmf}}</span><button class="secondary">حذف مسیر</button></form>{% else %}<p class="muted">هنوز مسیری ذخیره نشده است.</p>{% endfor %}</section>{% endif %}{% if session.role=='admin' and tab in ['settings','lines'] %}<section><h2>خطوط و مودم‌های ایزابل</h2><p class="muted">اطلاعات از دیتابیس اصلی ایزابل خوانده می‌شود؛ وجود دستگاه معادل آنلاین بودن نیست.</p><div class="scroll"><table><tr><th>نام فکس</th><th>داخلی</th><th>Caller ID</th><th>مودم</th><th>وضعیت دستگاه</th></tr>{% for l in lines %}<tr><td>{{l.name}}</td><td>{{l.extension}}</td><td>{{l.clid_number}}</td><td>{{l.dev_id}}</td><td><span class="pill">{{'دستگاه موجود' if l.device_present else 'دستگاه یافت نشد'}}</span></td></tr>{% else %}<tr><td colspan="5" class="empty">Virtual Fax شناسایی نشده است. در صورت نیاز در بخش Fax ایزابل یک Virtual Fax تعریف کنید.</td></tr>{% endfor %}</table></div></section><section><h2>موتور فکس بومی</h2><p>مسیر دریافت: <code dir="ltr">sanefax-rx,s,1</code></p><p>ارسال از مسیر خروجی Asterisk و طبق سیاست شماره‌های مجاز انجام می‌شود.</p><a class="btn secondary" href="/?tab=integration">تنظیم سیاست ارسال</a></section>{% endif %}
{% if session.role=='admin' and tab in ['settings','integration'] %}<section><h2>منابع فکس ایزابل</h2><p>{{legacy.get('legacy_status','در انتظار اجرای همگام‌سازی')}}</p><pre style="white-space:pre-wrap">{{legacy.get('legacy_inventory','')}}</pre><p class="muted">آرشیو قدیمی فقط برای مدیر وارد می‌شود. عدم وجود سند یا لاگ به معنای موفقیت ارسال نیست.</p></section><section><h2>سیاست ارسال اختصاصی Asterisk</h2><form action="/settings" method="post">{{token()}}<div class="field"><label>شماره‌های مجاز با فاصله (بدون پیشوند)</label><input name="destinations" value="{{settings.get('destinations','')}}"></div><div class="field"><label>پیشوند خروجی خودکار (اختیاری)</label><input name="dial_prefix" dir="ltr" maxlength="8" value="{{settings.get('dial_prefix','')}}" placeholder="مثلا 9"><small class="muted">فقط هنگام شماره‌گیری به مقصد اضافه می‌شود؛ در تاریخچه شماره اصلی ثبت می‌شود.</small></div><label><input type="checkbox" name="enabled" value="yes" {{'checked' if settings.get('enabled')=='yes' else ''}}>فعال‌سازی ارسال</label><button>ذخیره</button></form></section>{% endif %}
{% if session.role=='admin' and tab in ['settings','admin'] %}<section><h2>صندوق‌های فکس</h2><form action="/mailbox" method="post">{{token()}}<input name="did" placeholder="DID"><input name="label" placeholder="نام واحد"><select name="owner">{% for u in users %}<option>{{u.name}}</option>{% endfor %}</select><button>ذخیره</button></form>{% for b in boxes %}<p>{{b.did}} — {{b.label}} — {{b.owner}}</p>{% endfor %}</section><section><h2>کاربران</h2><form action="/user" method="post">{{token()}}<input name="name" placeholder="نام کاربری"><input name="password" type="password" minlength="16" placeholder="رمز"><button>ایجاد کاربر</button></form>{% for u in users %}<p>{{u.name}} — {{u.role}}</p>{% if u.role=='operator' %}<form action="/user-policy" method="post">{{token()}}<input type="hidden" name="owner" value="{{u.name}}"><label><input type="checkbox" name="can_send" value="yes" {{'checked' if u.can_send else ''}}> مجوز ارسال فکس</label><button class="secondary">ذخیره</button></form>{% endif %}{% endfor %}</section>{% endif %}
{% if session.role=='admin' and tab=='settings' %}<section><h2>API توسعه‌دهندگان</h2><p class="muted">کلید فقط برای کاربر اپراتور؛ دسترسی محدود به فکس‌های همان کاربر.</p><form method="post" action="/api-key">{{token()}}<select name="owner">{% for u in users if u.role=='operator' %}<option>{{u.name}}</option>{% endfor %}</select><button>ایجاد کلید</button></form>{% for k in keys %}<form method="post" action="/api-key/{{k.id}}/revoke">{{token()}}{{k.owner}} · {{k.created|datefa}} <button class="secondary">ابطال کلید</button></form>{% endfor %}<p dir="ltr">GET /api/v1/faxes · POST /api/v1/faxes · GET /api/v1/faxes/&lt;id&gt;</p></section>{% endif %}{% if tab=='account' %}<section><h2>تغییر رمز عبور</h2><form action="/password" method="post">{{token()}}<input type="password" name="old" placeholder="رمز فعلی"><input type="password" name="password" minlength="16" placeholder="رمز جدید"><button>تغییر رمز</button></form></section>{% endif %}</main>"""

DETAIL="""<div class="login" style="max-width:850px;margin:30px auto"><a href="/">بازگشت به داشبورد</a><h1>جزئیات فکس</h1><p>شماره: {{r.number or '—'}} · وضعیت: {{r.status}} </p><p>{{r.created|datefa}} · صفحات منتقل‌شده: {{r.pages}} / سند: {{r.document_pages or '—'}}</p><div class="note">{{reason}}</div><p>شماره شماره‌گیری‌شده: <b dir="ltr">{{r.dial_number or '—'}}</b></p><p>تلاش پردازش: {{r.attempts}} · زمان ثبت: {{r.created|datefa}}</p><p>{{r.detail}}</p>{% if has_pdf %}<a class="btn" href="/document/{{r.id}}?view=1" target="_blank" rel="noopener">مشاهده و چاپ PDF</a><a class="btn secondary" href="/document/{{r.id}}">دانلود</a>{% else %}<p class="muted">فایل سند موجود نیست.</p>{% endif %}<form method="post" action="/job/{{r.id}}/note"><input type="hidden" name="csrf" value="{{session.csrf}}"><h2>یادداشت</h2><textarea name="note" maxlength="2000" rows="5">{{note}}</textarea><button>ذخیره یادداشت</button></form><form method="post" action="/job/{{r.id}}/review"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>{{'بررسی شده' if r.reviewed else 'ثبت بررسی'}}</button></form>{% if r.status not in ['queued','dispatching','unknown'] %}<form method="post" action="/job/{{r.id}}/archive"><input type="hidden" name="csrf" value="{{session.csrf}}"><button class="secondary">{{'بازگردانی از آرشیو' if r.archived else 'انتقال به آرشیو'}}</button></form>{% endif %}</div>"""
,r.stdout,re.M)
   return int(match.group(1)) if match else 0
  r=subprocess.run(['tiffinfo',str(p)],capture_output=True,text=True,timeout=10,env={**os.environ,'LC_ALL':'C'},check=True)
  return len(re.findall(r'^TIFF Directory at offset',r.stdout,re.M))
 except (OSError,ValueError,subprocess.SubprocessError):return 0
def queue_reason(r,settings,blocked):
 if r['status']=='queued':
  if settings.get('enabled')!='yes':return 'ارسال خروجی غیرفعال است'
  if r['number'] not in settings.get('destinations','').split():return 'شماره در فهرست مجاز نیست'
  if blocked:return 'در انتظار تعیین تکلیف ارسال قبلی'
  if r['due']>time.time():return 'زمان‌بندی / انتظار تلاش مجدد'
  if time.time()-int(settings.get('worker_heartbeat','0'))>20:return 'Worker پاسخ نمی‌دهد یا مشغول پردازش است'
  return 'در انتظار پردازش'
 if r['status']=='dispatching':return {'converting':'در حال تبدیل سند','dialing':'تحویل به موتور تماس؛ انتظار پاسخ یا نتیجه'}.get(r['stage'],'در حال پردازش')
 if r['status']=='unknown':return 'نتیجه قطعی دریافت نشده؛ ارسال مجدد متوقف است'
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
 return render_template_string(BASE+'<div class="login"><h1>ورود به SaneFax</h1><p class="muted">مرکز مدیریت فکس سازمانی</p><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="name" value="admin" required><input type="password" name="password" required><button>ورود</button></form></div>')
@app.post('/logout')
def logout():session.clear();return redirect('/login')
@app.post('/job/<i>/review')
def review(i):
 with db() as c:
  valid_job(c,i)
  c.execute('UPDATE jobs SET reviewed=1 WHERE id=?',(i,));audit(c,'review '+i)
 return redirect('/job/'+i)
def date_bound(key,end):
 value=request.args.get(key,'')
 if not value:return 253402300799 if end else 0
 try:return int(datetime.strptime(value,'%Y-%m-%d').timestamp())+(86399 if end else 0)
 except ValueError:abort(400)
def visible(c):
 return c.execute("SELECT * FROM jobs WHERE (?='admin' OR owner=?) AND archived=? AND number LIKE ? AND (?='' OR source=?) AND (?='' OR CAST(reviewed AS TEXT)=?) AND created>=? AND created<=? AND (?='' OR status=?) AND (?='' OR direction=?) ORDER BY created DESC LIMIT 1000",(session['role'],session['user'],1 if request.args.get('tab')=='archive' else 0,'%'+request.args.get('q','')[:50]+'%',request.args.get('source',''),request.args.get('source',''),request.args.get('reviewed',''),request.args.get('reviewed',''),date_bound('from',False),date_bound('to',True),request.args.get('status',''),request.args.get('status',''),request.args.get('direction',''),request.args.get('direction',''))).fetchall()
@app.get('/')
def index():
 with db() as c:
  rows=visible(c); contacts=[]
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  boxes=c.execute('SELECT * FROM mailboxes').fetchall() if session['role']=='admin' else []
  users=c.execute('SELECT name,role,COALESCE((SELECT can_send FROM user_policy WHERE owner=users.name),1) AS can_send FROM users').fetchall() if session['role']=='admin' else []
  notices=c.execute("SELECT * FROM notifications WHERE (?='admin' OR owner=?) AND seen=0 ORDER BY created DESC LIMIT 50",(session['role'],session['user'])).fetchall()
  totals=dict(c.execute("SELECT status,count(*) FROM jobs WHERE (?='admin' OR owner=?) GROUP BY status",(session['role'],session['user'])).fetchall())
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
   x=dict(c.execute("SELECT direction,count(*) FROM jobs WHERE (?='admin' OR owner=?) AND created>=? AND created<? GROUP BY direction",(session['role'],session['user'],start,end)).fetchall())
   chart.append(dict(label=datetime.fromtimestamp(start).strftime('%m/%d'),incoming=x.get('in',0),outgoing=x.get('out',0)))
 return render_template_string(BASE+PAGE,rows=rows,legacy=legacy,totals=totals,contacts=contacts,settings=settings,boxes=boxes,users=users,notices=notices,lines=lines,keys=keys,profiles=profiles,defaults=send_defaults(),chart=chart,peak=max([1]+[max(x['incoming'],x['outgoing']) for x in chart]))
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
@app.post('/send')
def send():
 check_send_permission(session['user'])
 n=request.form.get('number','').translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'));f=request.files.get('file')
 if not number(n) or not f:abort(400)
 try:delay=int(request.form.get('delay') or send_defaults()['delay']); retries=int(request.form.get('retries') or send_defaults()['retries'])
 except ValueError:abort(400)
 if not 0<=delay<=10080 or not 0<=retries<=3:abort(400)
 opts=fax_options(request.form,session['user'],n)
 i=uuid.uuid4().hex;p=R/'docs'/i
 with p.open('xb') as out:f.save(out)
 with p.open('rb') as src:magic=src.read(4)
 if magic not in (b'%PDF',b'II*\0',b'MM\0*'):p.unlink();abort(400)
 with db() as c:
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),session['user'],int(time.time())+delay*60,retries,*opts,count_pages(p)));audit(c,'queue '+i)
  if request.form.get('remember')=='yes':
   c.execute('INSERT OR REPLACE INTO fax_profiles VALUES(?,?,?,?,?,?)',(session['user'],n,*opts))
 return redirect('/')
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
 with db() as c:rows=c.execute('SELECT id,direction,number,status,created,pages,attempts,reviewed FROM jobs WHERE owner=? ORDER BY created DESC LIMIT 100',(g.api_user,)).fetchall()
 return jsonify([dict(r) for r in rows])
@app.get('/api/v1/faxes/<i>')
def api_status(i):
 from flask import g,jsonify
 with db() as c:r=c.execute('SELECT id,direction,number,status,created,pages,attempts,reviewed FROM jobs WHERE id=? AND owner=?',(i,g.api_user)).fetchone()
 if not r:abort(404)
 return jsonify(dict(r))
@app.post('/api/v1/faxes')
def api_send():
 from flask import g,jsonify
 check_send_permission(g.api_user)
 n=request.form.get('number','');f=request.files.get('file')
 if not number(n) or not f:abort(400)
 try:delay=int(request.form.get('delay') or send_defaults()['delay']); retries=int(request.form.get('retries') or send_defaults()['retries'])
 except ValueError:abort(400)
 if not 0<=delay<=10080 or not 0<=retries<=3:abort(400)
 opts=fax_options(request.form,g.api_user,n)
 i=uuid.uuid4().hex;p=R/'docs'/i
 with db() as c:
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  if settings.get('enabled')!='yes' or n not in settings.get('destinations','').split():abort(403)
  with p.open('xb') as out:f.save(out)
  with p.open('rb') as src:magic=src.read(4)
  if magic not in (b'%PDF',b'II*\0',b'MM\0*'):p.unlink();abort(400)
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner,due,max_retries,dtmf,answer_wait,ring_wait,post_wait,document_pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),g.api_user,int(time.time())+delay*60,retries,*opts,count_pages(p)))
 return jsonify(id=i,status='queued'),202
@app.post('/settings')
def settings():
 if session['role']!='admin':abort(403)
 nums=request.form.get('destinations','').split()
 if len(nums)>100 or any(not number(n) for n in nums):abort(400)
 enabled=request.form.get('enabled')=='yes'
 if enabled and not nums:abort(400)
 with db() as c:
  for k,v in [('destinations',' '.join(nums)),('enabled','yes' if enabled else 'no')]:
   c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
  audit(c,'outbound settings changed')
 return redirect('/')
@app.post('/cancel/<i>')
def cancel(i):
 with db() as c:
  c.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status='queued' AND (?='admin' OR owner=?)",(i,session['role'],session['user']))
  audit(c,'cancel '+i[:32])
 return redirect('/')
@app.after_request
def secure_headers(response):
 response.headers['Cache-Control']='no-store'
 response.headers['X-Content-Type-Options']='nosniff'
 response.headers['X-Frame-Options']='DENY'
 response.headers['Referrer-Policy']='no-referrer'
 response.headers['Content-Security-Policy']="default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
 return response
@app.post('/mailbox')
def mailbox():
 if session['role']!='admin':abort(403)
 did=request.form.get('did','');label=request.form.get('label','').strip()[:100];owner=request.form.get('owner','')
 if not number(did) or not label:abort(400)
 with db() as c:
  if not c.execute('SELECT 1 FROM users WHERE name=?',(owner,)).fetchone():abort(400)
  c.execute('INSERT OR REPLACE INTO mailboxes VALUES(?,?,?)',(did,label,owner));audit(c,'mailbox '+did)
 return redirect('/')
@app.post('/read-notices')
def read_notices():
 with db() as c:c.execute("UPDATE notifications SET seen=1 WHERE (?='admin' OR owner=?)",(session['role'],session['user']))
 return redirect('/')
@app.post('/retry/<i>')
def retry(i):
 with db() as c:
  r=c.execute("SELECT * FROM jobs WHERE id=? AND direction='out' AND status='failed' AND (?='admin' OR owner=?)",(i,session['role'],session['user'])).fetchone()
  if not r or not r['detail'].startswith(('Destination denied','Conversion or policy error')):abort(409)
  c.execute("UPDATE jobs SET status='queued',due=?,started=0,detail='' WHERE id=?",(int(time.time()),i));audit(c,'retry '+i)
 return redirect('/')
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
 if len(p)<16:abort(400)
 with db() as c:
  r=c.execute('SELECT password FROM users WHERE name=?',(session['user'],)).fetchone()
  if not check_password_hash(r[0],old):abort(403)
  c.execute('UPDATE users SET password=? WHERE name=?',(generate_password_hash(p),session['user']));audit(c,'password change')
 session.clear();return redirect('/login')

@app.post('/user')
def user():
 if session['role']!='admin':abort(403)
 n=request.form.get('name','');p=request.form.get('password','')
 if not re.fullmatch('[a-zA-Z0-9_-]{3,40}',n) or len(p)<16:abort(400)
 with db() as c:
  try:c.execute("INSERT INTO users VALUES(?,?,'operator')",(n,generate_password_hash(p)));audit(c,'create user '+n)
  except sqlite3.IntegrityError:abort(409)
 return redirect('/')
@app.get('/document/<i>')
def document(i):
 if not re.fullmatch('[a-f0-9]{32}',i):abort(404)
 with db() as c:r=c.execute("SELECT * FROM jobs WHERE id=? AND (?='admin' OR owner=?)",(i,session['role'],session['user'])).fetchone()
 if not r:abort(404)
 p=R/'docs'/(i+'.pdf')
 if not p.is_file():abort(404)
 return send_file(p,mimetype='application/pdf',as_attachment=request.args.get('view')!='1',download_name=i+'.pdf')
@app.get('/report')
def report():
 with db() as c:rows=visible(c)
 buf=io.StringIO();w=csv.writer(buf);w.writerow(['id','direction','number','status','created','pages'])
 for r in rows:w.writerow([r[k] for k in ('id','direction','number','status','created','pages')])
 return Response('\ufeff'+buf.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=fax.csv'})
BASE="""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SaneFax | مدیریت فکس</title><style>
:root{color-scheme:light;--bg:#f4f6fa;--panel:#fff;--ink:#17243a;--muted:#66758a;--line:#e4e9f1;--accent:#146bce;--soft:#eaf3ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.8 Tahoma,Arial,sans-serif}a{color:var(--accent);text-decoration:none}aside{width:242px;position:fixed;inset:0 0 0 auto;background:#10243e;color:#b9c9de;padding:26px 18px;overflow:auto}aside a{display:block;color:inherit;padding:11px 14px;border-radius:9px;margin:4px 0}aside a:hover,aside a.on{background:#21466d;color:#fff}.brand{font-size:25px;font-weight:bold;color:white;letter-spacing:1px;direction:ltr;text-align:right}.sub{font-size:11px;color:#a6bad2}.navlabel{font-size:11px;color:#8298b4;margin:25px 10px 8px}main{margin-right:242px;padding:28px 34px;max-width:1700px}.top{display:flex;justify-content:space-between;align-items:center;gap:14px;margin-bottom:24px}.top h1{font-size:24px;margin:0}.muted{color:var(--muted);font-size:12px}.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-bottom:24px}.metric,section{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;box-shadow:0 2px 6px #0f244008}.metric strong{display:block;font-size:30px;margin:6px 0}.metric small{color:var(--muted)}section{margin-bottom:20px}h2{font-size:17px;margin:0 0 18px}form.inline{display:inline}input,select,button,.btn{font:inherit;border:1px solid var(--line);border-radius:8px;padding:9px 13px;background:var(--panel);color:var(--ink);margin:3px}button,.btn{background:var(--accent);color:white;cursor:pointer;display:inline-block;border:0}button.secondary,.btn.secondary{background:var(--soft);color:var(--accent)}input[type=file]{max-width:100%}.filters{display:flex;flex-wrap:wrap;align-items:center;gap:5px;margin-bottom:18px}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}th{font-size:12px;background:var(--bg);color:var(--muted);font-weight:normal}td,th{padding:13px 10px;text-align:right;border-bottom:1px solid var(--line)}.pill{display:inline-block;border-radius:7px;background:var(--soft);color:var(--accent);padding:3px 9px;font-size:12px}.received,.success{background:#e2f5e9;color:#157344}.failed{background:#fee8e8;color:#ad3636}.unknown,.queued{background:#fff0d6;color:#875b0b}.empty{text-align:center;padding:45px;color:var(--muted)}.field{display:grid;gap:5px;margin:12px 0}.field label{font-weight:bold}.login{margin:9vh auto;max-width:440px;padding:34px;background:var(--panel);border:1px solid var(--line);border-radius:18px}.login input{width:100%;margin:7px 0}.login button{width:100%;margin:10px 0}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center}.note{border-right:3px solid var(--accent);padding:10px 15px;background:var(--soft);margin:12px 0}.navfoot{margin-top:24px} @media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#101827;--panel:#192537;--ink:#edf2fa;--muted:#a4b2c7;--line:#30405a;--accent:#64aaff;--soft:#243c59}button,.btn{background:#226ac2;color:white}}@media(max-width:850px){aside{position:static;width:auto;padding:15px}aside a{display:inline-block}aside .navlabel{display:none}main{margin:0;padding:16px}.cards{grid-template-columns:repeat(2,1fr)}.top{flex-wrap:wrap}}
.hero{display:flex;justify-content:space-between;align-items:center;gap:12px;background:linear-gradient(115deg,#102c50,#235db2);color:white;padding:25px;border-radius:18px;margin-bottom:22px}.hero h2{font-size:23px;margin:0}.hero p{margin:6px 0;color:#d4e5ff}.hero .btn{background:white;color:#174e94}.bars{display:flex;gap:18px;height:160px;align-items:stretch;direction:ltr}.day{flex:1;display:flex;flex-direction:column;text-align:center;min-width:0}.barpair{display:flex;gap:5px;align-items:flex-end;justify-content:center;flex:1;border-bottom:1px solid var(--line);background:repeating-linear-gradient(to top,transparent 0,transparent 29px,var(--line) 30px)}.barpair i{width:24%;background:#397ce2;border-radius:4px 4px 0 0}.barpair i+i{background:#18a582}.metric:hover{border-color:var(--accent);transform:translateY(-2px)}.metric{transition:.15s}.metric strong{color:var(--ink)}textarea{width:100%;padding:12px;border:1px solid var(--line);border-radius:8px;font:inherit;background:var(--panel);color:var(--ink)}@media(max-width:600px){.hero{align-items:flex-start;flex-direction:column}.hero h2{font-size:18px}.bars{gap:4px}}.version{font-size:10px;color:#8ab9ff}.sidefoot{position:absolute;bottom:22px;color:#8aa2bf;font-size:12px}.summary{margin-bottom:20px}.summary>summary,.advanced>summary,details>summary{cursor:pointer;color:var(--muted);padding:10px}.tabs{display:flex;gap:14px;overflow:auto;border-bottom:1px solid var(--line);margin:-8px 0 20px;white-space:nowrap}.tabs a{padding:10px 12px;color:var(--muted);border-bottom:2px solid transparent}.tabs a.selected{border-color:var(--accent);color:var(--accent);font-weight:bold}.modal{display:none;position:fixed;inset:0;z-index:10;background:#07152bb3;align-items:center;justify-content:center;padding:20px}.modal:target,.modal.opened{display:flex}.modalpanel{max-width:620px;width:100%;max-height:92vh;overflow:auto;background:var(--panel);border-radius:18px;padding:24px;box-shadow:0 20px 70px #0005}.modalhead,.modalactions{display:flex;align-items:center;justify-content:space-between}.modalhead a{font-size:26px}.modalpanel h3{font-size:14px;color:var(--muted);border-bottom:1px solid var(--line);padding-bottom:8px}.modalactions{justify-content:flex-end;margin-top:20px}.advanced{max-width:100%}.advanced[open]{flex-basis:100%}td,th{padding:10px 12px}.scroll tbody tr:hover{background:var(--bg)}aside{width:205px}main{margin-right:205px}.top{margin-bottom:20px} @media(max-width:850px){aside{width:auto}main{margin:0}.sidefoot{display:none}}.composer{padding:0;max-width:680px}.composebanner{background:linear-gradient(120deg,#102b50,#2468c8);color:#fff;padding:22px 26px;display:flex;justify-content:space-between}.composebanner h2{font-size:23px;margin:6px 0}.composebanner p,.composebanner small{color:#dbe9ff;margin:0}.composebanner a{font-size:27px;color:#fff}.composebody{padding:22px 26px}.step{display:grid;grid-template-columns:34px 1fr;gap:12px;margin-bottom:20px}.step>span{width:32px;height:32px;border-radius:10px;background:var(--soft);color:var(--accent);display:grid;place-items:center;font-weight:bold}.step h3{margin:0 0 8px;border:0;color:var(--ink)}.dest{width:100%;font-size:19px;letter-spacing:1px}.upload{border:2px dashed var(--line);border-radius:12px;display:grid;gap:6px;text-align:center;padding:20px;cursor:pointer;background:var(--bg)}.upload small{color:var(--muted)}.upload input{max-width:100%;margin:auto}.defaultsline{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}.defaultsline span{background:var(--soft);color:var(--accent);padding:5px 10px;border-radius:20px;font-size:12px}.composeadvanced{border:1px solid var(--line);border-radius:10px;padding:8px 12px}.formgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.formgrid input{width:100%;min-width:0}.composer .modalactions{padding:16px 26px;border-top:1px solid var(--line);margin:0}.composer .modalactions button{min-width:160px}@media(max-width:500px){.formgrid{grid-template-columns:1fr}.composebody{padding:14px}}.extensionbox{border:1px solid var(--line);border-radius:10px;margin-top:12px;padding:4px 12px}.extensionbox summary{color:var(--accent);font-weight:bold}.extensionbox input{width:100%}</style>"""
PAGE="""{% set tab=request.args.get('tab','dashboard') %}{% set labels={'received':'دریافت شده','success':'ارسال موفق','queued':'در صف','dispatching':'در حال ارسال','unknown':'نامشخص','failed':'ناموفق','cancelled':'لغو شده','imported':'آرشیو دریافتی','legacy_sent':'ثبت ارسال قدیمی'} %}{% macro token() %}<input type="hidden" name="csrf" value="{{session.csrf}}">{% endmacro %}
<aside><div class="brand">SaneFax<span class="version"> PRO</span></div><div class="sub">مدیریت فکس سازمانی · 0.10</div><div class="navlabel">فضای کاری</div><a class="{{'on' if tab in ['dashboard','inbox','sent','queue','failed','archive','compose'] else ''}}" href="/">▤ &nbsp; فکس‌ها</a>{% if session.role=='admin' %}<a class="{{'on' if tab in ['settings','admin','lines','integration'] else ''}}" href="/?tab=settings">⚙ &nbsp; تنظیمات</a>{% endif %}<div class="sidefoot">SaneFax Enterprise<br><small>نسخه آزمایشی ۰٫۱۰</small></div></aside>
<main><div class="top"><div><div class="muted">مرکز ارتباطات / فکس</div><h1>{{{'dashboard':'فکس‌ها','compose':'ارسال فکس جدید','inbox':'صندوق دریافتی','sent':'صندوق ارسالی','queue':'صف ارسال','failed':'فکس‌های ناموفق','contacts':'دفترچه مخاطبان','notices':'اعلان‌ها','admin':'مدیریت کاربران و صندوق‌ها','integration':'اتصال به ایزابل','account':'حساب کاربری','archive':'آرشیو','lines':'خطوط فکس و سلامت','settings':'تنظیمات'}.get(tab,'صندوق فکس')}}</h1></div><div class="row"><a class="btn secondary" href="/?tab=notices">اعلان‌ها ({{notices|length}})</a><a href="/?tab=account">{{session.user}}</a><form method="post" action="/logout" class="inline">{{token()}}<button class="secondary">خروج</button></form><a class="btn" href="#compose-dialog">＋ فکس جدید</a></div></div>
{% if tab=='dashboard' %}<details class="summary"><summary>آمار و سلامت سیستم</summary><div class="hero"><div><h2>مدیریت یکپارچه ارتباطات</h2><p>صندوق فکس، خطوط و وضعیت پردازش در یک نما</p></div><a class="btn" href="/?tab=compose">ارسال سند جدید</a></div><div class="cards">{% for name,count,link in [('دریافتی',totals.get('received',0)+totals.get('imported',0),'/?tab=inbox&direction=in'),('ارسال موفق',totals.get('success',0),'/?tab=sent&direction=out'),('در انتظار ارسال',totals.get('queued',0),'/?tab=queue&status=queued'),('ناموفق',totals.get('failed',0),'/?tab=failed&status=failed')] %}<a class="metric" href="{{link}}"><small>{{name}}</small><strong>{{count}}</strong><small>مشاهده صندوق ←</small></a>{% endfor %}</div><section><div class="row"><h2>فعالیت هفت روز اخیر</h2><span class="muted">آبی: دریافتی · سبز: ارسالی</span></div><div class="bars">{% for day in chart %}<div class="day"><div class="barpair"><i style="height:{{day.incoming/peak*100}}%" title="دریافتی: {{day.incoming}}"></i><i style="height:{{day.outgoing/peak*100}}%" title="ارسالی: {{day.outgoing}}"></i></div><small>{{day.label}}</small></div>{% endfor %}</div></section>{% if session.role=='admin' %}<section><h2>همگام‌سازی ایزابل</h2><p>{{legacy.get('legacy_status','هنوز گزارشی از همگام‌سازی دریافت نشده است.')}}</p><a href="/?tab=integration">جزئیات اتصال</a></section>{% endif %}</details>{% endif %}
{% if tab in ['dashboard','inbox','sent','queue','failed','archive'] %}<section><nav class="tabs">{% for key,label,url in [('dashboard','همه فکس‌ها','/'),('inbox','دریافتی','/?tab=inbox&direction=in'),('sent','ارسالی','/?tab=sent&direction=out'),('queue','صف ارسال','/?tab=queue&status=queued'),('failed','ناموفق','/?tab=failed&status=failed'),('archive','آرشیو','/?tab=archive')] %}<a class="{{'selected' if tab==key else ''}}" href="{{url}}">{{label}}</a>{% endfor %}</nav><div class="row"><h2>{{'آخرین فکس‌ها' if tab=='dashboard' else 'فهرست فکس‌ها'}}</h2><a class="btn secondary" href="/report?{{request.query_string.decode('utf-8','replace')}}">خروجی CSV</a></div><form class="filters"><input type="hidden" name="tab" value="{{tab}}"><input name="q" value="{{request.args.get('q','')}}" placeholder="جستجوی شماره فکس"><select name="direction">{% for key,name in [('','همه مسیرها'),('in','دریافتی'),('out','ارسالی')] %}<option value="{{key}}" {{'selected' if request.args.get('direction','')==key else ''}}>{{name}}</option>{% endfor %}</select><select name="status"><option value="">همه وضعیت‌ها</option>{% for key,name in labels.items() %}<option value="{{key}}" {{'selected' if request.args.get('status')==key else ''}}>{{name}}</option>{% endfor %}</select><details class="advanced"><summary>جستجوی پیشرفته</summary><label>از تاریخ <input type="date" name="from" value="{{request.args.get('from','')}}"></label><label>تا تاریخ <input type="date" name="to" value="{{request.args.get('to','')}}"></label><select name="source"><option value="">همه منابع</option>{% for s in ['SaneFax','Issabel','HylaFAX'] %}<option {{'selected' if request.args.get('source')==s else ''}}>{{s}}</option>{% endfor %}</select><select name="reviewed"><option value="">همه وضعیت‌های بررسی</option><option value="0" {{'selected' if request.args.get('reviewed')=='0' else ''}}>بدون بررسی</option><option value="1" {{'selected' if request.args.get('reviewed')=='1' else ''}}>بررسی شده</option></select></details><button>جستجو</button></form><div class="scroll"><table><thead><tr><th>تاریخ</th><th>کاربر</th><th>جهت</th><th>شماره طرف مقابل</th><th>صفحات</th><th>تلاش</th><th>وضعیت فکس</th><th>بررسی</th><th>عملیات</th></tr></thead><tbody>{% for r in rows %}<tr><td>{{r.created|datefa}}</td><td>{{r.owner}}</td><td>{{'↓ دریافتی' if r.direction=='in' else '↑ ارسالی'}}</td><td dir="ltr">{{r.number or '—'}}</td><td>{{r.pages or '—'}}</td><td>{{r.attempts if r.source=='SaneFax' else '—'}}</td><td><span class="pill {{r.status}}">{{labels.get(r.status,r.status)}}</span></td><td><span class="pill">{{'بررسی شده' if r.reviewed else 'بدون بررسی'}}</span></td><td><a class="btn secondary" href="/job/{{r.id}}">جزئیات</a>{% if r.status=='queued' %}<form class="inline" method="post" action="/cancel/{{r.id}}">{{token()}}<button class="secondary">لغو</button></form>{% elif r.status=='failed' and (r.detail.startswith('Destination denied') or r.detail.startswith('Conversion or policy error')) %}<form class="inline" method="post" action="/retry/{{r.id}}">{{token()}}<button>تلاش مجدد</button></form>{% endif %}</td></tr>{% else %}<tr><td colspan="9" class="empty">فکسی مطابق این فیلتر وجود ندارد.</td></tr>{% endfor %}</tbody></table></div></section>{% endif %}
<div id="compose-dialog" class="modal {{'opened' if tab=='compose' else ''}}"><div class="modalpanel composer"><div class="composebanner"><div><small> SANE FAX / NEW DOCUMENT </small><h2>ارسال فکس جدید</h2><p>سند را انتخاب کنید؛ باقی مراحل طبق تنظیمات ارسال انجام می‌شود.</p></div><a href="/" aria-label="بستن">×</a></div><form method="post" action="/send" enctype="multipart/form-data">{{token()}}<div class="composebody"><div class="step"><span>۱</span><div><h3>شماره مقصد</h3><input class="dest" name="number" dir="ltr" inputmode="tel" required placeholder="02100000000"><small class="muted">مسیر پیش‌فرض خروجی ایزابل</small><details class="extensionbox"><summary>＋ شماره داخلی فکس مقصد (اختیاری)</summary><div class="field"><label>شماره داخلی مقصد</label><input name="destination_extension" inputmode="tel" dir="ltr" maxlength="20" placeholder="123"></div><small class="muted">پس از پاسخ، به مدت پیش‌فرض {{defaults.ivr_wait}} ثانیه مکث می‌کند و داخلی را شماره‌گیری می‌کند.</small></details></div></div><div class="step"><span>۲</span><div><h3>انتخاب سند</h3><label class="upload"><strong>افزودن فایل فکس</strong><small>PDF / TIFF · حداکثر ۱۵ مگابایت</small><input type="file" name="file" accept=".pdf,.tif,.tiff" required></label></div></div><div class="defaultsline"><span>انتظار پاسخ: {{defaults.ring_wait}} ثانیه</span><span>تلاش پردازش: {{defaults.retries}}</span><span>تاخیر: {{defaults.delay}} دقیقه</span></div><details class="composeadvanced"><summary>۳ · تنظیمات پیشرفته و IVR</summary><div class="field"><label>نوع مسیر</label><select name="route_mode"><option value="auto">خودکار / مسیر ذخیره‌شده</option><option value="direct">مستقیم، بدون DTMF</option><option value="ivr">IVR با داخلی یا رشته DTMF</option></select></div><div class="field"><label>مسیر IVR (مثال: ,,,,,,,123)</label><input name="dtmf" dir="ltr" maxlength="40" placeholder="خالی: مستقیم یا مسیر ذخیره‌شده"><small class="muted">هر ویرگول یک ثانیه مکث؛ عدد، * و # مجاز هستند.</small></div><div class="formgrid">{% for key,label,lo,hi in [('answer_wait','مکث پس از پاسخ',0,60),('ring_wait','حداکثر انتظار پاسخ',15,180),('post_wait','مکث پس از DTMF',0,60),('delay','زمان‌بندی (دقیقه)',0,10080),('retries','تلاش مجدد قبل از شماره‌گیری',0,3)] %}<div class="field"><label>{{label}}</label><input name="{{key}}" type="number" min="{{lo}}" max="{{hi}}" placeholder="{{defaults[key]}}"></div>{% endfor %}</div><label><input type="checkbox" name="remember" value="yes"> ذخیره مسیر IVR همین شماره برای ارسال بعدی</label><p class="muted">اگر نتیجه انتقال نامشخص باشد، سند خودکار دوباره ارسال نمی‌شود.</p></details></div><div class="modalactions"><a class="btn secondary" href="/">انصراف</a><button>ثبت و ارسال فکس ←</button></div></form></div></div>
{% if tab=='notices' %}<section><h2>اعلان‌های خوانده نشده ({{notices|length}})</h2>{% for n in notices %}<p>فکس جدید <a href="/document/{{n.job}}">دانلود سند</a></p>{% else %}<p class="muted">اعلان جدید ندارید.</p>{% endfor %}<form action="/read-notices" method="post">{{token()}}<button>علامت‌گذاری خوانده شده</button></form></section>{% endif %}
{% if session.role=='admin' and tab=='settings' %}<section><h2>پیش‌فرض ارسال فکس</h2><form action="/defaults" method="post">{{token()}}<div class="formgrid">{% for key,label,lo,hi in [('answer_wait','مکث پس از پاسخ (ثانیه)',0,60),('ring_wait','انتظار پاسخ (ثانیه)',15,180),('post_wait','مکث پس از DTMF (ثانیه)',0,60),('delay','تاخیر ارسال (دقیقه)',0,10080),('retries','تلاش مجدد قبل از شماره‌گیری',0,3)] %}<div class="field"><label>{{label}}</label><input type="number" name="{{key}}" min="{{lo}}" max="{{hi}}" value="{{defaults[key]}}" required></div>{% endfor %}</div><div class="field"><label>مکث پیش‌فرض قبل از شماره داخلی (ثانیه)</label><input type="number" name="ivr_wait" min="0" max="60" value="{{defaults.ivr_wait}}" required></div><button>ذخیره پیش‌فرض‌ها</button></form></section>{% endif %}{% if tab in ['settings','account'] %}<section><h2>مسیرهای IVR ذخیره‌شده من</h2>{% for p in profiles %}<form action="/fax-profile/delete" method="post">{{token()}}<input type="hidden" name="number" value="{{p.number}}"><span dir="ltr">{{p.number}} · {{p.dtmf}}</span><button class="secondary">حذف مسیر</button></form>{% else %}<p class="muted">هنوز مسیری ذخیره نشده است.</p>{% endfor %}</section>{% endif %}{% if session.role=='admin' and tab in ['settings','lines'] %}<section><h2>خطوط و مودم‌های ایزابل</h2><p class="muted">اطلاعات از دیتابیس اصلی ایزابل خوانده می‌شود؛ وجود دستگاه معادل آنلاین بودن نیست.</p><div class="scroll"><table><tr><th>نام فکس</th><th>داخلی</th><th>Caller ID</th><th>مودم</th><th>وضعیت دستگاه</th></tr>{% for l in lines %}<tr><td>{{l.name}}</td><td>{{l.extension}}</td><td>{{l.clid_number}}</td><td>{{l.dev_id}}</td><td><span class="pill">{{'دستگاه موجود' if l.device_present else 'دستگاه یافت نشد'}}</span></td></tr>{% else %}<tr><td colspan="5" class="empty">Virtual Fax شناسایی نشده است. در صورت نیاز در بخش Fax ایزابل یک Virtual Fax تعریف کنید.</td></tr>{% endfor %}</table></div></section><section><h2>موتور فکس بومی</h2><p>مسیر دریافت: <code dir="ltr">sanefax-rx,s,1</code></p><p>ارسال از مسیر خروجی Asterisk و طبق سیاست شماره‌های مجاز انجام می‌شود.</p><a class="btn secondary" href="/?tab=integration">تنظیم سیاست ارسال</a></section>{% endif %}
{% if session.role=='admin' and tab in ['settings','integration'] %}<section><h2>منابع فکس ایزابل</h2><p>{{legacy.get('legacy_status','در انتظار اجرای همگام‌سازی')}}</p><pre style="white-space:pre-wrap">{{legacy.get('legacy_inventory','')}}</pre><p class="muted">آرشیو قدیمی فقط برای مدیر وارد می‌شود. عدم وجود سند یا لاگ به معنای موفقیت ارسال نیست.</p></section><section><h2>سیاست ارسال اختصاصی Asterisk</h2><form action="/settings" method="post">{{token()}}<div class="field"><label>شماره‌های مجاز با فاصله</label><input name="destinations" value="{{settings.get('destinations','')}}"></div><label><input type="checkbox" name="enabled" value="yes" {{'checked' if settings.get('enabled')=='yes' else ''}}>فعال‌سازی ارسال</label><button>ذخیره</button></form></section>{% endif %}
{% if session.role=='admin' and tab in ['settings','admin'] %}<section><h2>صندوق‌های فکس</h2><form action="/mailbox" method="post">{{token()}}<input name="did" placeholder="DID"><input name="label" placeholder="نام واحد"><select name="owner">{% for u in users %}<option>{{u.name}}</option>{% endfor %}</select><button>ذخیره</button></form>{% for b in boxes %}<p>{{b.did}} — {{b.label}} — {{b.owner}}</p>{% endfor %}</section><section><h2>کاربران</h2><form action="/user" method="post">{{token()}}<input name="name" placeholder="نام کاربری"><input name="password" type="password" minlength="16" placeholder="رمز"><button>ایجاد کاربر</button></form>{% for u in users %}<p>{{u.name}} — {{u.role}}</p>{% if u.role=='operator' %}<form action="/user-policy" method="post">{{token()}}<input type="hidden" name="owner" value="{{u.name}}"><label><input type="checkbox" name="can_send" value="yes" {{'checked' if u.can_send else ''}}> مجوز ارسال فکس</label><button class="secondary">ذخیره</button></form>{% endif %}{% endfor %}</section>{% endif %}
{% if session.role=='admin' and tab=='settings' %}<section><h2>API توسعه‌دهندگان</h2><p class="muted">کلید فقط برای کاربر اپراتور؛ دسترسی محدود به فکس‌های همان کاربر.</p><form method="post" action="/api-key">{{token()}}<select name="owner">{% for u in users if u.role=='operator' %}<option>{{u.name}}</option>{% endfor %}</select><button>ایجاد کلید</button></form>{% for k in keys %}<form method="post" action="/api-key/{{k.id}}/revoke">{{token()}}{{k.owner}} · {{k.created|datefa}} <button class="secondary">ابطال کلید</button></form>{% endfor %}<p dir="ltr">GET /api/v1/faxes · POST /api/v1/faxes · GET /api/v1/faxes/&lt;id&gt;</p></section>{% endif %}{% if tab=='account' %}<section><h2>تغییر رمز عبور</h2><form action="/password" method="post">{{token()}}<input type="password" name="old" placeholder="رمز فعلی"><input type="password" name="password" minlength="16" placeholder="رمز جدید"><button>تغییر رمز</button></form></section>{% endif %}</main>"""

DETAIL="""<div class="login" style="max-width:850px;margin:30px auto"><a href="/">بازگشت به داشبورد</a><h1>جزئیات فکس</h1><p>شماره: {{r.number or '—'}} · وضعیت: {{r.status}} · منبع: {{r.source}}</p><p>{{r.created|datefa}} · {{r.pages}} صفحه</p><p>{{r.detail}}</p>{% if has_pdf %}<a class="btn" href="/document/{{r.id}}?view=1" target="_blank" rel="noopener">مشاهده و چاپ PDF</a><a class="btn secondary" href="/document/{{r.id}}">دانلود</a>{% else %}<p class="muted">فایل سند موجود نیست.</p>{% endif %}<form method="post" action="/job/{{r.id}}/note"><input type="hidden" name="csrf" value="{{session.csrf}}"><h2>یادداشت</h2><textarea name="note" maxlength="2000" rows="5">{{note}}</textarea><button>ذخیره یادداشت</button></form><form method="post" action="/job/{{r.id}}/review"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>{{'بررسی شده' if r.reviewed else 'ثبت بررسی'}}</button></form>{% if r.status not in ['queued','dispatching','unknown'] %}<form method="post" action="/job/{{r.id}}/archive"><input type="hidden" name="csrf" value="{{session.csrf}}"><button class="secondary">{{'بازگردانی از آرشیو' if r.archived else 'انتقال به آرشیو'}}</button></form>{% endif %}</div>"""
