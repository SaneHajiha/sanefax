#!/usr/bin/python3.11
# Root-only service. Never execute commands or refs supplied by the web process.
import os,json,re,subprocess,urllib.request,tempfile,sqlite3
from pathlib import Path
BASE=Path('/var/lib/sanefax-upgrade')
API='https://api.github.com/repos/SaneHajiha/sanefax'
def api(path):
 req=urllib.request.Request(API+path,headers={'User-Agent':'SaneFax-Updater','Accept':'application/vnd.github+json'})
 with urllib.request.urlopen(req,timeout=15) as f:return json.loads(f.read(2000000))
def write(state,message='',latest='',latest_version='',stage=0):
 installed=(BASE/'installed').read_text().strip() if (BASE/'installed').exists() else ''
 data=dict(state=state,message=message,latest=latest,installed=installed,latest_version=latest_version,stage=stage)
 fd,p=tempfile.mkstemp(dir=BASE)
 with os.fdopen(fd,'w') as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
 os.chmod(p,0o644);os.replace(p,BASE/'status.json')
def take(name):
 try:(BASE/'request'/name).unlink();return True
 except FileNotFoundError:return False
def main():
 for action in ('disable','prepare','diagnose'):
  if take('smart-'+action):
   subprocess.run(['/usr/bin/python3.11','/usr/local/lib/sanefax/smart-admin.py',action],check=False,timeout=120)
   return
 install=take('install');check=take('check')
 if not (install or check):return
 write('checking','در حال بررسی مخزن رسمی و نتیجه آزمون‌ها',stage=1)
 try:
  sha=api('/commits/main')['sha']
  if not re.fullmatch('[a-f0-9]{40}',sha):raise ValueError('bad ref')
  installed=(BASE/'installed').read_text().strip()
  version=''
  try:
   with urllib.request.urlopen('https://raw.githubusercontent.com/SaneHajiha/sanefax/'+sha+'/VERSION',timeout=10) as f:version=f.read(32).decode().strip()
   if not re.fullmatch(r'\d+\.\d+(?:\.\d+)?',version):version=''
  except (OSError,ValueError):pass
  if sha==installed:write('current','آخرین نسخه نصب شده است',sha,version,1);return
  runs=api('/actions/workflows/check.yml/runs?head_sha='+sha+'&event=push&per_page=10')['workflow_runs']
  if not any(r.get('head_sha')==sha and r.get('conclusion')=='success' and r.get('status')=='completed' for r in runs):
   write('unverified','آزمون نسخه جدید هنوز تایید نشده است',sha,version,1);return
  if not install:write('available','نسخه جدید آزمون خودکار را گذرانده است',sha,version,1);return
  # Read-only preflight; actual updater rechecks after stopping worker.
  with sqlite3.connect('file:/var/lib/sanefax/shared/fax.db?mode=ro',uri=True,timeout=5) as c:
   if c.execute("SELECT 1 FROM jobs WHERE direction='out' AND status IN ('queued','dispatching','unknown')").fetchone():write('blocked',latest=sha);return
  write('running','دریافت اسکریپت نسخه تاییدشده',sha,version,2)
  with tempfile.TemporaryDirectory(prefix='sanefax-upgrade-') as d:
   script=Path(d)/'update.sh'
   url='https://raw.githubusercontent.com/SaneHajiha/sanefax/'+sha+'/update.sh'
   with urllib.request.urlopen(url,timeout=30) as f:script.write_bytes(f.read(1000000))
   subprocess.run(['/bin/bash','-n',str(script)],check=True)
   env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','HOME':'/root','SANEFAX_REF':sha,'SANEFAX_NONINTERACTIVE':'1'}
   write('running','آزمون محلی و آماده‌سازی نسخه',sha,version,3)
   with subprocess.Popen(['/bin/bash',str(script)],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1) as proc:
    for line in proc.stdout:
     print(line.rstrip(),flush=True)
     if line.startswith('[Migration]'):write('running','نصب فایل‌ها و مهاجرت دیتابیس',sha,version,4)
     elif line.startswith('[Web]'):write('running','بررسی وب و سرویس‌ها',sha,version,5)
    if proc.wait()!=0:raise RuntimeError('updater failed')
  write('success','نصب و بررسی سرویس‌ها موفق بود',sha,version,5)
 except Exception as e:
  print(type(e).__name__,str(e),flush=True);write('failed','نصب یا بررسی ناموفق بود؛ نسخه نصب‌شده و سرویس‌ها را بررسی کنید. گزارش: journalctl -u sanefax-upgrade.service')
if __name__=='__main__':main()
