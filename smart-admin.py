#!/usr/bin/python3.11
# Fixed operations only. Never accept peer IDs, shell commands or paths from web.
import os,re,json,tempfile,subprocess,sqlite3,stat,time,fcntl
from pathlib import Path
BASE=Path('/var/lib/sanefax-upgrade')
FLAG=Path('/etc/sanefax-smart.enabled')
CONF=Path('/etc/asterisk/iax_custom_post.conf')
DB='/var/lib/sanefax/shared/fax.db'
BLOCK='\n; BEGIN SANEFAX SMART\n[6100](+)\ncontext=sanefax-modems\n\n[6102](+)\ncontext=sanefax-modems\n; END SANEFAX SMART\n'
def cmd(*args):
 return subprocess.run(args,capture_output=True,text=True,timeout=12,check=True).stdout
def ast(s):return cmd('/usr/sbin/asterisk','-rx',s)
def atomic(path,data,mode=0o644,uid=0,gid=0):
 fd,p=tempfile.mkstemp(dir=path.parent)
 try:
  with os.fdopen(fd,'w') as f:f.write(data);f.flush();os.fsync(f.fileno())
  os.chown(p,uid,gid);os.chmod(p,mode);os.replace(p,path)
 finally:
  if os.path.exists(p):os.unlink(p)
def report(state,checks,message=''):
 atomic(BASE/'smart.json',json.dumps(dict(state=state,checks=checks,message=message),ensure_ascii=False))
def peer(n):
 out=ast('iax2 show peer '+n)
 m=re.search(r'^\s*Context\s*:\s*(\S+)',out,re.M)
 return m[1] if m else 'unknown'
def check():
 checks=[]
 def add(label,fn,expect):
  try:
   value=fn();ok=bool(expect(value));detail=str(value)[:100]
  except Exception as e:ok=False;detail=type(e).__name__
  checks.append(dict(label=label,ok=ok,detail=detail))
 add('مودم 6100',lambda:peer('6100'),lambda x:x=='sanefax-modems')
 add('مودم 6102',lambda:peer('6102'),lambda x:x=='sanefax-modems')
 add('مسیر اختصاصی',lambda:'sanefax-smart-entry' in ast('dialplan show sanefax-modems'),bool)
 add('پایش سیگنال',lambda:'Asynchronously detects a tone' in ast('core show function TONE_DETECT'),bool)
 add('تحلیل صوت',lambda:'Info about Application' in ast('core show application ToneScan'),bool)
 add('تشخیص سکوت',lambda:'Info about Application' in ast('core show application WaitForSilence'),bool)
 add('گزارش انتقال',lambda:subprocess.run(['/usr/sbin/runuser','-u','asterisk','--','test','-r','/var/spool/hylafax/etc/xferfaxlog'],timeout=5).returncode==0,bool)
 add('مجوز سیستمی',lambda:FLAG.is_file() and FLAG.stat().st_uid==0 and not FLAG.stat().st_mode&0o022,bool)
 return checks
def idle():
 with sqlite3.connect('file:'+DB+'?mode=ro',uri=True,timeout=5) as c:
  if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('queued','dispatching','unknown')").fetchone():return False
 out=cmd('/usr/bin/faxstat','-s')
 if not all(re.search(r'^Modem '+m+r' .*Running and idle',out,re.M) for m in ('ttyIAX1','ttyIAX2')):return False
 return bool(re.search(r'^0 active channels\s*$',ast('core show channels count'),re.M))
def prepare():
 # Pause only SaneFax dispatch, never Asterisk/HylaFAX; refuse existing active work.
 with open('/run/lock/sanefax-update.lock','a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  if not idle():report('blocked',check(),'ابتدا پایان تماس‌ها و فکس‌ها را بررسی کنید.');return
  cmd('/usr/bin/systemctl','stop','sanefax-worker')
  changed=False;old=None;st=None
  try:
   if not idle():report('blocked',check(),'تماس یا فکس جدید مشاهده شد.');return
   if CONF.is_symlink() or not CONF.is_file():raise ValueError('unexpected custom config')
   st=CONF.stat();old=CONF.read_text()
   contexts=[peer(n) for n in ('6100','6102')]
   if any(x not in ('from-internal','sanefax-modems') for x in contexts):raise ValueError('unexpected existing peer context')
   if contexts!=['sanefax-modems']*2:
    if 'BEGIN SANEFAX SMART' in old or re.search(r'^\s*\[(6100|6102)\]',old,re.M):raise ValueError('existing peer override requires review')
    backup=BASE/('iax-custom-'+str(time.time_ns())+'.bak')
    atomic(backup,old,0o600)
    atomic(CONF,old+BLOCK,stat.S_IMODE(st.st_mode),st.st_uid,st.st_gid);changed=True
    if Path('/usr/sbin/restorecon').exists():cmd('/usr/sbin/restorecon',str(CONF))
    ast('iax2 reload')
   # Grant only read on transfer log. No broad access to other fax session files.
   cmd('/usr/bin/setfacl','-m','u:asterisk:r--','/var/spool/hylafax/etc/xferfaxlog')
   checks=check()
   if not all(x['ok'] for x in checks if x['label']!='مجوز سیستمی'):raise ValueError('prerequisite verification failed')
   atomic(FLAG,'SaneFax smart route enabled\n')
   report('ready',check(),'مسیر اختصاصی آماده شد؛ کلید فعال‌سازی پنل برای ارسال‌های جدید اعمال می‌شود.')
  except Exception as e:
   FLAG.unlink(missing_ok=True)
   if changed and old is not None:
    atomic(CONF,old,stat.S_IMODE(st.st_mode),st.st_uid,st.st_gid)
    if Path('/usr/sbin/restorecon').exists():cmd('/usr/sbin/restorecon',str(CONF))
    ast('iax2 reload')
   report('failed',check(),str(e)[:150])
  finally:cmd('/usr/bin/systemctl','start','sanefax-worker')
def main(action):
 report('checking',[])
 if action=='diagnose':
  c=check();report('ready' if all(x['ok'] for x in c) else 'failed',c);return
 if action=='prepare':prepare();return
 if action=='disable':
  # Stop admitting new smart jobs, but keep the peer context and existing token route intact.
  # Never rewrite configuration while active. Worker sees disabled setting next tick.
  with sqlite3.connect(DB,timeout=10) as c:
   c.execute("INSERT OR REPLACE INTO settings VALUES('smart_live','0')")
  FLAG.unlink(missing_ok=True)
  report('disabled',check(),'ارسال‌های جدید از مسیر عادی استفاده می‌کنند؛ Context مودم بدون تغییر باقی مانده است.')
if __name__=='__main__':
 import sys
 try:main(sys.argv[1])
 except Exception as e:report('failed',check(),type(e).__name__+': '+str(e)[:120])
