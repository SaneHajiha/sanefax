import os,sqlite3,time,hashlib,subprocess,re,json,stat,shutil
from datetime import datetime
from pathlib import Path
R=Path('/var/lib/sanefax/shared')
S=Path('/var/spool/hylafax')
def issabel(c,source=Path('/var/www/db/fax.db'),storage=Path('/var/www/faxes')):
 lines=[];count=0;errors=0
 try:
  with sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True,timeout=10) as src:
   src.row_factory=sqlite3.Row
   for r in src.execute('SELECT id,name,extension,clid_number,dev_id FROM fax'):
    item=dict(r);dev=Path(str(item['dev_id'] or '')).name
    if dev.isdigit():dev='ttyIAX'+dev
    item['device_present']=bool(re.fullmatch(r'ttyIAX[0-9]+',dev) and (Path('/dev')/dev).exists())
    lines.append(item)
   by_id={str(x['id']):str(x['extension']) for x in lines if re.fullmatch(r'[0-9]{3,18}',str(x['extension']))}
   # Automatically discover actual virtual fax boxes, without granting operator access.
   for x in lines:
    did=by_id.get(str(x['id']))
    if did:c.execute("INSERT OR IGNORE INTO mailboxes(did,label,owner) VALUES(?,?,'admin')",(did,str(x['name'] or did)[:100]))
   for r in src.execute('SELECT id,pdf_file,modemdev,status,commID,errormsg,company_name,company_fax,fax_destiny_id,date,type,faxpath FROM info_fax_recvq'):
    i=hashlib.sha256(('issabel-record:'+str(r['id'])).encode()).hexdigest()[:32]
    d='out' if str(r['type']).lower()=='out' else 'in'
    n=str(r['company_fax'] or '')[:60]
    try:created=int(datetime.fromisoformat(str(r['date'])).timestamp())
    except (ValueError,TypeError):created=0
    detail='Issabel: '+str(r['status'] or '')[:80]+' '+str(r['errormsg'] or '')[:100]
    status={'done': 'success' if d=='out' else 'received','failed':'failed','killed':'cancelled'}.get(str(r['status']).lower(),'legacy_sent' if d=='out' else 'imported')
    # Resolve actual Issabel archive directory; reject traversal and symlinks.
    rel=Path(str(r['faxpath'] or ''))
    name=Path(str(r['pdf_file'] or '')).name
    pages=0
    base=storage.resolve()
    folder=base/rel
    if not rel.is_absolute() and '..' not in rel.parts and rel.parts and rel.parts[0]==('sent' if d=='out' else 'recvd'):
     for p in (folder/'fax.pdf',folder/name):
      try:
       if not p.resolve().is_relative_to(base) or p.is_symlink() or not p.is_file() or p.stat().st_size>30*1024*1024:continue
       target=R/'docs'/(i+'.pdf')
       with p.open('rb') as f:
        if f.read(4)!=b'%PDF':continue
        if not target.exists():
         f.seek(0)
         temp=target.with_suffix('.partial')
         with temp.open('wb') as out:shutil.copyfileobj(f,out)
         os.replace(temp,target)
       try:
        prior=c.execute('SELECT document_pages FROM jobs WHERE id=?',(i,)).fetchone()
        if prior and prior[0]>0:pages=prior[0]
        else:
         from pypdf import PdfReader
         pages=len(PdfReader(target).pages)
       except Exception:pass
       break
      except OSError:errors+=1
    did=by_id.get(str(r['fax_destiny_id']),'') if d=='in' else ''
    cur=c.execute("INSERT INTO jobs(id,direction,number,status,created,detail,owner,source,document_pages,did) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,detail=excluded.detail,did=excluded.did,document_pages=CASE WHEN excluded.document_pages>0 THEN excluded.document_pages ELSE jobs.document_pages END WHERE jobs.source='Issabel'",(i,d,n,status,created,detail,'admin','Issabel',pages,did))
    count+=cur.rowcount
    c.commit()
 except (OSError,sqlite3.Error,ValueError) as e:
  errors+=1;c.rollback();print('Issabel sync:',type(e).__name__,flush=True)
 c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('legacy_lines',json.dumps(lines,ensure_ascii=False)))
 c.commit()
 return count,errors,len(lines)
def discover_routes(c):
 candidates=[]
 try:
  out=subprocess.run(['asterisk','-rx','dialplan show'],capture_output=True,text=True,timeout=12,check=True).stdout
  if len(out)>8000000:return
  context='';extension=''
  for line in out.splitlines():
   match=re.search(r"\[ Context '([^']+)'",line)
   if match:context=match[1];extension=''
   match=re.match(r"\s*'([^']+)'\s*=>",line)
   if match:extension=match[1]
   if not (context.startswith('ivr-') or context.startswith('ext-did')):continue
   if re.search(r'\b(?:Goto|Gosub)\(',line):
    target=re.search(r'\b(?:Goto|Gosub)\(([^)]+)\)',line)
    if target and '$' not in target[1] and re.fullmatch(r'[A-Za-z0-9_#,.*-]{1,120}',target[1]):
     candidates.append(dict(context=context,extension=extension,target=target[1]))
     if len(candidates)>=500:break
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('legacy_route_candidates',json.dumps(candidates,ensure_ascii=False)))
  c.commit()
 except (OSError,ValueError,subprocess.SubprocessError,sqlite3.Error):pass
def sync():
 c=sqlite3.connect(R/'fax.db',timeout=20)
 inventory=[]
 for root in (Path('/etc/iaxmodem'),S/'etc'):
  if root.is_dir():
   try:inventory.extend(p.name for p in root.iterdir() if p.is_file() and (root.name=='iaxmodem' or p.name.startswith('config.')))
   except OSError:pass
 count,errors,line_count=issabel(c)
 discover_routes(c)
 if line_count or c.execute("SELECT 1 FROM jobs WHERE source='Issabel'").fetchone():
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('legacy_status',f'Issabel: {line_count} virtual fax; {count} synchronized records; {errors} errors'))
  c.commit();c.close();return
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
 for k,v in [('legacy_status',f'Issabel / HylaFAX: {line_count} virtual fax; {count} new records; {errors} errors; {time.strftime("%Y-%m-%d %H:%M")}'),('legacy_inventory', '\n'.join(sorted(set(inventory))) or 'No readable modem configuration found')]:
  c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
 c.commit();c.close()
if __name__=='__main__':sync()
