import os, re, time, uuid, secrets, hmac, sqlite3, ipaddress, csv, io
from pathlib import Path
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
 CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY,owner TEXT NOT NULL,job TEXT NOT NULL UNIQUE,created INTEGER NOT NULL,seen INTEGER DEFAULT 0);""")
 for col,definition in [('did',"TEXT DEFAULT ''"),('due','INTEGER DEFAULT 0'),('started','INTEGER DEFAULT 0')]:
  if col not in [r[1] for r in c.execute('PRAGMA table_info(jobs)')]: c.execute('ALTER TABLE jobs ADD COLUMN '+col+' '+definition)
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
 return render_template_string(BASE+'<main><h1>ورود به SaneFax</h1><form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="name" value="admin" required><input type="password" name="password" required><button>ورود</button></form></main>')
@app.post('/logout')
def logout():session.clear();return redirect('/login')
def visible(c):
 return c.execute("SELECT * FROM jobs WHERE (?='admin' OR owner=?) AND number LIKE ? AND (?='' OR status=?) AND (?='' OR direction=?) ORDER BY created DESC LIMIT 1000",(session['role'],session['user'],'%'+request.args.get('q','')[:50]+'%',request.args.get('status',''),request.args.get('status',''),request.args.get('direction',''),request.args.get('direction',''))).fetchall()
@app.get('/')
def index():
 with db() as c:
  rows=visible(c); contacts=c.execute('SELECT * FROM contacts WHERE owner=?',(session['user'],)).fetchall()
  settings=dict(c.execute('SELECT key,value FROM settings').fetchall())
  boxes=c.execute('SELECT * FROM mailboxes').fetchall() if session['role']=='admin' else []
  users=c.execute('SELECT name,role FROM users').fetchall() if session['role']=='admin' else []
  notices=c.execute("SELECT * FROM notifications WHERE (?='admin' OR owner=?) AND seen=0 ORDER BY created DESC LIMIT 50",(session['role'],session['user'])).fetchall()
 return render_template_string(BASE+PAGE,rows=rows,contacts=contacts,settings=settings,boxes=boxes,users=users,notices=notices,counts={s:sum(r['status']==s for r in rows) for s in ('received','success','queued','failed','unknown')})
@app.post('/send')
def send():
 n=request.form.get('number','').translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'));f=request.files.get('file')
 if not number(n) or not f:abort(400)
 try:delay=int(request.form.get('delay','0'))
 except ValueError:abort(400)
 if not 0<=delay<=10080:abort(400)
 i=uuid.uuid4().hex;p=R/'docs'/i
 with p.open('xb') as out:f.save(out)
 with p.open('rb') as src:magic=src.read(4)
 if magic not in (b'%PDF',b'II*\0',b'MM\0*'):p.unlink();abort(400)
 with db() as c:
  c.execute('INSERT INTO jobs(id,direction,number,status,created,owner) VALUES(?,?,?,?,?,?)',(i,'out',n,'queued',int(time.time()),session['user']));audit(c,'queue '+i)
 return redirect('/')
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
@app.post('/contact/delete/<int:i>')
def contact_delete(i):
 with db() as c:c.execute('DELETE FROM contacts WHERE id=? AND owner=?',(i,session['user']))
 return redirect('/')
@app.post('/password')
def password():
 p=request.form.get('password','');old=request.form.get('old','')
 if len(p)<16:abort(400)
 with db() as c:
  r=c.execute('SELECT password FROM users WHERE name=?',(session['user'],)).fetchone()
  if not check_password_hash(r[0],old):abort(403)
  c.execute('UPDATE users SET password=? WHERE name=?',(generate_password_hash(p),session['user']));audit(c,'password change')
 session.clear();return redirect('/login')
@app.post('/contact')
def contact():
 n=request.form.get('number','');name=request.form.get('name','').strip()[:100]
 if not number(n) or not name:abort(400)
 with db() as c:c.execute('INSERT INTO contacts(name,number,owner) VALUES(?,?,?)',(name,n,session['user']))
 return redirect('/')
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
 return send_file(p,as_attachment=True,download_name=i+'.pdf')
@app.get('/report')
def report():
 with db() as c:rows=visible(c)
 buf=io.StringIO();w=csv.writer(buf);w.writerow(['id','direction','number','status','created','pages'])
 for r in rows:w.writerow([r[k] for k in ('id','direction','number','status','created','pages')])
 return Response('\ufeff'+buf.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=fax.csv'})
BASE="""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SaneFax</title><style>body{margin:0;background:#f2f5fa;color:#17233b;font:15px Tahoma,sans-serif}header{background:#123047;color:white;padding:22px}main{max-width:1100px;margin:auto;padding:20px}section{background:white;border:1px solid #dfe5ee;border-radius:14px;padding:20px;margin:16px 0;overflow:auto}input,button,select{font:inherit;padding:10px;margin:4px;border:1px solid #bbc5d2;border-radius:8px}button{background:#087e83;color:white}table{width:100%;border-collapse:collapse;white-space:nowrap}td,th{padding:12px;border-bottom:1px solid #dfe5ee;text-align:right}a{color:#087e83}@media(prefers-color-scheme:dark){body{background:#101827;color:#eee}section{background:#1b273a;border-color:#34435a}a{color:#72dfd7}}</style><header> SaneFax | مرکز فکس سازمانی</header>"""
PAGE="""<main><h1>داشبورد فکس</h1><section><h2>اعلان‌ها ({{notices|length}})</h2>{% for n in notices %}<p>فکس جدید <a href="/document/{{n.job}}">دانلود</a></p>{% endfor %}<form action="/read-notices" method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>خوانده شد</button></form></section><section>{% for s,n in counts.items() %}<span style="display:inline-block;padding:12px">{{s}}: {{n}}</span>{% endfor %}</section><form method="post" action="/logout"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>خروج</button></form><section><h2>ارسال فکس</h2><form method="post" action="/send" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="number" placeholder="شماره مقصد" required dir="ltr"><input type="file" name="file" accept=".pdf,.tif,.tiff" required><label>تاخیر ارسال (دقیقه)</label><input type="number" min="0" max="10080" name="delay" value="0"><button>ثبت در صف</button></form></section><section><h2>صندوق فکس</h2><form><input name="q" placeholder="جستجوی شماره"><select name="direction"><option value="">همه</option><option value="in">دریافتی</option><option value="out">ارسالی</option></select><select name="status"><option value="">همه وضعیت‌ها</option>{% for s in ["received","success","queued","failed","unknown","cancelled"] %}<option>{{s}}</option>{% endfor %}</select><button>جستجو</button></form><a href="/report">خروجی CSV</a><table><tr><th>مسیر</th><th>شماره</th><th>وضعیت</th><th>صفحه</th><th>جزئیات</th><th>فایل</th></tr>{% for r in rows %}<tr><td>{{'دریافتی' if r.direction=='in' else 'ارسالی'}}</td><td>{{r.number}}</td><td>{{ {'received':'دریافت شده','success':'موفق','failed':'ناموفق','queued':'در صف','dispatching':'در حال ارسال','unknown':'نامعلوم'}.get(r.status,r.status) }}</td><td>{{r.pages}}</td><td>{{r.detail}}</td><td><a href="/document/{{r.id}}">PDF</a>{% if r.status=="queued" %}<form method="post" action="/cancel/{{r.id}}"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>لغو</button></form>{% endif %}</td></tr>{% else %}<tr><td colspan="6">صندوق خالی است</td></tr>{% endfor %}</table></section><section><h2>مخاطبان</h2><form method="post" action="/contact"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="name" placeholder="نام" required><input name="number" placeholder="شماره" required><button>افزودن</button></form>{% for c in contacts %}<form method="post" action="/contact/delete/{{c.id}}"><input type="hidden" name="csrf" value="{{session.csrf}}">{{c.name}} — {{c.number}} <button>حذف</button></form>{% endfor %}</section>{% if session.role=='admin' %}<section><h2>تنظیم ارسال فکس</h2><form method="post" action="/settings"><input type="hidden" name="csrf" value="{{session.csrf}}"><label>شماره‌های مجاز (با فاصله)</label><input name="destinations" value="{{settings.get('destinations','')}}"><label><input type="checkbox" name="enabled" value="yes" {% if settings.get('enabled')=='yes' %}checked{% endif %}>فعال‌سازی ارسال</label><button>ذخیره</button></form></section><section><h2>صندوق‌های فکس</h2><form action="/mailbox" method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="did" placeholder="DID"><input name="label" placeholder="نام واحد"><select name="owner">{% for u in users %}<option>{{u.name}}</option>{% endfor %}</select><button>ذخیره</button></form>{% for b in boxes %}<p>{{b.did}} — {{b.label}} — {{b.owner}}</p>{% endfor %}<h2>ایجاد کاربر</h2><form method="post" action="/user"><input type="hidden" name="csrf" value="{{session.csrf}}"><input name="name" placeholder="نام کاربری" required><input type="password" name="password" minlength="16" required><button>ایجاد کاربر</button></form></section>{% endif %}<section><h2>تغییر رمز</h2><form action="/password" method="post"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="password" name="old" placeholder="رمز فعلی"><input type="password" name="password" placeholder="رمز جدید" minlength="16"><button>تغییر</button></form></section></main>"""
