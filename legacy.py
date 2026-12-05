import os,sqlite3,time,hashlib,subprocess,re,json,stat
from pathlib import Path
R=Path('/var/lib/sanefax/shared')
S=Path('/var/spool/hylafax')
def sync():
 c=sqlite3.connect(R/'fax.db',timeout=20)
 inventory=[]
 for root in (Path('/etc/iaxmodem'),S/'etc'):
  if root.is_dir():
   inventory.extend(p.name for p in root.iterdir() if p.is_file() and (root.name=='iaxmodem' or p.name.startswith('config.')))
 count=0; errors=0
 # Legacy receipts: stable file identity; do not infer caller or success from filename.
 for root in (S/'recvq',S/'recv'):
  if not root.is_dir():continue
  for p in sorted(root.glob('fax*')):
   try:
    st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or p.suffix.lower() not in ('.tif','.tiff','.pdf') or st.st_size>30*1024*1024 or time.time()-st.st_mtime<120:continue
    i=hashlib.sha256(('legacy-recv:'+str(p)+':'+str(st.st_ino)+':'+str(st.st_mtime_ns)).encode()).hexdigest()[:32]
    if c.execute('SELECT 1 FROM jobs WHERE id=?',(i,)).fetchone():continue
    out=R/'docs'/(i+'.pdf')
    tmp=R/'docs'/(i+'.partial')
    if p.suffix.lower()=='.pdf':
     # Existing PDF is not rendered by the service.
     tmp.write_bytes(p.read_bytes())
    else:subprocess.run(['tiff2pdf','-o',str(tmp),str(p)],check=True,timeout=30,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    os.replace(tmp,out)
    c.execute("INSERT OR IGNORE INTO jobs(id,direction,number,status,created,detail,owner,source) VALUES(?,?,?,?,?,?,?,?)",(i,'in','','imported',int(st.st_mtime),'Legacy archive: '+p.name,'admin','HylaFAX'))
    c.commit();count+=1
   except (OSError,ValueError,subprocess.SubprocessError,sqlite3.Error):errors+=1;c.rollback()
 # Completed queue files are metadata only; never mark success from existence.
 root=S/'doneq'
 if root.is_dir():
  for p in root.glob('q*'):
   try:
    if not re.fullmatch(r'q[0-9]+',p.name) or p.is_symlink() or p.stat().st_size>262144:continue
    fields={}
    for line in p.read_text(errors='replace').splitlines():
     k,sep,v=line.partition(':')
     if sep:fields[k.lower()]=v.strip()
    n=fields.get('external',fields.get('number',''))
    if not re.fullmatch(r'[+0-9]{3,30}',n):n=''
    i=hashlib.sha256(('legacy-done:'+p.name+':'+str(p.stat().st_mtime_ns)).encode()).hexdigest()[:32]
    cur=c.execute("INSERT OR IGNORE INTO jobs(id,direction,number,status,created,detail,owner,source) VALUES(?,?,?,?,?,?,?,?)",(i,'out',n,'legacy_sent',int(p.stat().st_mtime),'Completed queue record; result unverified: '+p.name,'admin','HylaFAX'))
    count+=cur.rowcount;c.commit()
   except (OSError,sqlite3.Error):errors+=1;c.rollback()
 for k,v in [('legacy_status',f'HylaFAX scan: {count} new records; {errors} errors; {time.strftime("%Y-%m-%d %H:%M")}'),('legacy_inventory', '\n'.join(sorted(set(inventory))) or 'No readable modem configuration found')]:
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
 c.commit();c.close()
if __name__=='__main__':sync()
