import json,re,time,sqlite3,ssl,http.client,uuid
from pathlib import Path
from urllib.parse import urlencode

def deliver(settings,text,path=None):
 token=settings.get('bale_token','');chat=settings.get('bale_chat','')
 if not re.fullmatch(r'[0-9]{3,30}:[A-Za-z0-9_-]{10,160}',token) or not re.fullmatch(r'-?[0-9]{1,25}',chat):return False
 conn=None
 try:
  if path is None:
   method='sendMessage';body=urlencode({'chat_id':chat,'text':text}).encode();content='application/x-www-form-urlencoded'
  else:
   path=Path(path)
   if path.stat().st_size>15*1024*1024:return False
   data=path.read_bytes()
   if not data.startswith(b'%PDF'):return False
   boundary=uuid.uuid4().hex;chunks=[]
   for key,value in [('chat_id',chat),('caption',text)]:
    chunks.append(('--'+boundary+'\r\nContent-Disposition: form-data; name="'+key+'"\r\n\r\n'+value+'\r\n').encode())
   chunks.append(('--'+boundary+'\r\nContent-Disposition: form-data; name="document"; filename="fax.pdf"\r\nContent-Type: application/pdf\r\n\r\n').encode()+data+b'\r\n')
   chunks.append(('--'+boundary+'--\r\n').encode());body=b''.join(chunks);content='multipart/form-data; boundary='+boundary;method='sendDocument'
  conn=http.client.HTTPSConnection('tapi.bale.ai',timeout=10,context=ssl.create_default_context())
  conn.request('POST','/bot'+token+'/'+method,body=body,headers={'Content-Type':content})
  response=conn.getresponse()
  return response.status==200 and json.loads(response.read(65536)).get('ok') is True
 except Exception:return False
 finally:
  if conn:conn.close()

def tick(root):
 root=Path(root)
 with sqlite3.connect(root/'fax.db',timeout=15) as c:
  c.execute('BEGIN IMMEDIATE')
  s=dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'bale_%'").fetchall())
  if s.get('bale_mode') not in ('text','pdf'):return
  r=c.execute("SELECT id,number FROM jobs WHERE direction='in' AND status='received' AND hidden=0 AND NOT EXISTS(SELECT 1 FROM bale_delivery WHERE job=jobs.id) ORDER BY created LIMIT 1").fetchone()
  if not r:return
  i,n=r
  if not re.fullmatch('[a-f0-9]{32}',i):return
  p=root/'docs'/(i+'.pdf') if s['bale_mode']=='pdf' else None
  if p is not None and not p.is_file():return
  c.execute("INSERT INTO bale_delivery VALUES(?, 'sending', ?)",(i,int(time.time())))
 ok=deliver(s,'فکس جدید دریافت شد — '+str(n)[:40],p)
 with sqlite3.connect(root/'fax.db',timeout=15) as c:c.execute("UPDATE bale_delivery SET status=? WHERE job=?",('sent' if ok else 'unconfirmed',i))

if __name__=='__main__':tick('/var/lib/sanefax/shared')
