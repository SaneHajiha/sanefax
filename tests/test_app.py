import sqlite3
import tempfile, os, io, unittest
from pathlib import Path
from werkzeug.security import generate_password_hash
tmp=tempfile.TemporaryDirectory()
os.environ.update(FAX_DATA_DIR=tmp.name,FAX_SECRET='test-secret-not-for-production',FAX_PASSWORD_HASH=generate_password_hash('test-password-12345'),FAX_CIDR='127.0.0.0/8')
Path(tmp.name,'docs').mkdir()
import app
class PanelTests(unittest.TestCase):
 def setUp(self):
  self.client=app.app.test_client()
 def login(self):
  self.client.get('/login',base_url='https://localhost')
  with self.client.session_transaction() as s: token=s['csrf']
  r=self.client.post('/login',data=dict(name='admin',password='test-password-12345',csrf=token),base_url='https://localhost')
  self.assertEqual(r.status_code,302)
  with self.client.session_transaction() as s:return s['csrf']
 def test_unauthenticated(self):
  self.assertEqual(self.client.get('/').status_code,302)
 def test_csrf(self):
  self.assertEqual(self.client.post('/login').status_code,403)
 def test_dashboard(self):
  self.login()
  self.assertEqual(self.client.get('/',base_url='https://localhost').status_code,200)
 def test_invalid_upload(self):
  t=self.login()
  r=self.client.post('/send',data=dict(csrf=t,number='02112345678',file=(io.BytesIO(b'invalid'),'bad.pdf')),base_url='https://localhost')
  self.assertEqual(r.status_code,303)
  self.assertIn('tab=compose',r.headers['Location'])
 def test_outbound_without_allowlist(self):
  t=self.login()
  self.assertEqual(self.client.post('/settings',data=dict(csrf=t,dial_prefix='9'),base_url='https://localhost').status_code,302)
  self.assertNotIn(b'name="destinations"',self.client.get('/?tab=settings',base_url='https://localhost').data)
  self.assertNotIn(b'name="enabled"',self.client.get('/?tab=settings',base_url='https://localhost').data)

class FaxOptionsTests(unittest.TestCase):
 def test_valid(self):
  with app.app.test_request_context('/'):
   self.assertEqual(app.fax_options({'dtmf':',,,,,,,123','ring_wait':'120'},'admin','02112345678'),(',,,,,,,123',0,120,0))
 def test_injection(self):
  from werkzeug.exceptions import BadRequest
  with app.app.test_request_context('/'):
   with self.assertRaises(BadRequest):app.fax_options({'dtmf':'1\\nChannel: SIP/test'},'admin','02112345678')

class DefaultsTests(PanelTests):
 def test_defaults_saved(self):
  t=self.login()
  try:
   r=self.client.post('/defaults',data=dict(csrf=t,answer_wait=4,ring_wait=120,post_wait=2,retries=1,delay=5),base_url='https://localhost')
   self.assertEqual(r.status_code,302)
   self.assertEqual(app.send_defaults()['ring_wait'],120)
   with app.app.test_request_context('/'):
    self.assertEqual(app.fax_options({},'admin','02199999999'),('',4,120,2))
   self.assertEqual(self.client.get('/?tab=settings',base_url='https://localhost').status_code,200)
  finally:
   with app.db() as c:c.execute("DELETE FROM settings WHERE key LIKE 'default_%'")
 def test_no_contact_menu(self):
  self.login()
  r=self.client.get('/',base_url='https://localhost')
  self.assertNotIn(b'href="/?tab=contacts"',r.data)

class ExtensionTests(unittest.TestCase):
 def test_extension(self):
  with app.app.test_request_context('/'):
   self.assertEqual(app.fax_options({'destination_extension':'۱۲۳'},'admin','02187654321'),('123',2,90,0))
 def test_direct(self):
  with app.app.test_request_context('/'):
   self.assertEqual(app.fax_options({'route_mode':'direct'},'admin','02187654321')[0],'')
 def test_conflict(self):
  from werkzeug.exceptions import BadRequest
  with app.app.test_request_context('/'):
   with self.assertRaises(BadRequest):app.fax_options({'destination_extension':'123','dtmf':'4'},'admin','02187654321')

class QueueDisplayTests(unittest.TestCase):
 def test_queue_ignores_old_allowlist(self):
  self.assertEqual(app.queue_reason({'status':'queued','number':'22709000','due':0}, {'enabled':'no','destinations':''}, True),'در انتظار تعیین تکلیف ارسال قبلی')

class ExportTests(PanelTests):
 def test_excel(self):
  from openpyxl import load_workbook
  self.login()
  i='a'*32
  with app.db() as c:
   c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,detail,owner,document_pages,pages) VALUES(?,?,?,?,?,?,?,?,?)",(i,'out','02112345678','success',123,'=1+1','admin',3,3))
  try:
   r=self.client.get('/report',base_url='https://localhost')
   self.assertEqual(r.status_code,200)
   wb=load_workbook(io.BytesIO(r.data))
   self.assertEqual(wb.sheetnames,['خلاصه','تاریخچه فکس'])
   ws=wb['تاریخچه فکس'];self.assertTrue(ws.sheet_view.rightToLeft)
   row=next(row for row in ws.iter_rows(min_row=2) if row[10].value==i)
   self.assertEqual(row[3].value,'02112345678');self.assertEqual(row[9].data_type,'s');self.assertEqual(row[9].value,'=1+1')
   self.assertEqual(row[5].value,3)
   self.assertEqual(self.client.get('/job/'+i,base_url='https://localhost').status_code,200)
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class WorkerResultTests(unittest.TestCase):
 def test_update_sql(self):
  import worker
  from unittest.mock import patch
  i='b'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created) VALUES(?,?,?,?,?)",(i,'out','123','dispatching',0))
  try:
   with patch.object(worker,'db',app.db):worker.update(i,'success','',2)
   with app.db() as c:self.assertEqual(tuple(c.execute('SELECT status,pages,stage FROM jobs WHERE id=?',(i,)).fetchone()),('success',2,''))
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class LegacyRepairTests(unittest.TestCase):
 def test_nested_archive(self):
  import legacy, sqlite3
  from unittest.mock import patch
  from pypdf import PdfWriter
  with tempfile.TemporaryDirectory() as t:
   root=Path(t); store=root/'archive'; p=store/'sent/2026/12/5/123/0001';p.mkdir(parents=True)
   writer=PdfWriter();writer.add_blank_page(width=595,height=842)
   with (p/'fax.pdf').open('wb') as f:writer.write(f)
   source=root/'fax.db'
   with sqlite3.connect(source) as c:
    c.executescript('CREATE TABLE fax(id,name,extension,clid_number,dev_id);CREATE TABLE info_fax_recvq(id,pdf_file,modemdev,status,commID,errormsg,company_name,company_fax,fax_destiny_id,date,type,faxpath);')
    c.execute("INSERT INTO fax VALUES(1,'FAX','6100','','1')")
    c.execute("INSERT INTO info_fax_recvq VALUES(998,'doc9.pdf','ttyIAX1','done','0001','','','123',1,'2026-12-05 05:00:00','out','sent/2026/12/5/123/0001')")
   import hashlib
   i=hashlib.sha256(b'issabel-record:998').hexdigest()[:32]
   try:
    with app.db() as c:
     c.execute("INSERT INTO jobs(id,direction,number,status,created,source,reviewed) VALUES(?,?,?,?,?,?,?)",(i,'out','123','legacy_sent',0,'Issabel',1))
     with patch.object(legacy,'R',Path(tmp.name)):legacy.issabel(c,source,store)
     self.assertEqual(tuple(c.execute('SELECT status,document_pages,reviewed FROM jobs WHERE id=?',(i,)).fetchone()),('success',1,1))
    self.assertTrue((Path(tmp.name)/'docs'/(i+'.pdf')).exists())
   finally:
    with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class InboxTests(PanelTests):
 def test_tabs_and_hide(self):
  t=self.login();i='d'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created) VALUES(?,?,?,?,?)",(i,'out','888123456','failed',123))
  try:
   self.assertNotIn(b'888123456',self.client.get('/?tab=sent',base_url='https://localhost').data)
   self.assertIn(b'888123456',self.client.get('/?tab=failed',base_url='https://localhost').data)
   self.assertEqual(self.client.post('/job/'+i+'/hide',data={'csrf':t},base_url='https://localhost').status_code,302)
   self.assertNotIn(b'888123456',self.client.get('/?tab=failed',base_url='https://localhost').data)
   self.assertIn(b'888123456',self.client.get('/?tab=trash',base_url='https://localhost').data)
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class OpenDestinationTests(unittest.TestCase):
 def test_worker_ignores_old_settings(self):
  import worker,sqlite3
  from unittest.mock import patch
  with tempfile.TemporaryDirectory() as td:
   root=Path(td); (root/'docs').mkdir();(root/'results').mkdir();(root/'sanefax-stage').mkdir();(root/'outgoing').mkdir()
   with sqlite3.connect(root/'fax.db') as c:
    with app.db() as src:src.backup(c)
    c.execute('DELETE FROM jobs')
    c.execute("INSERT OR REPLACE INTO settings VALUES('enabled','no')")
    c.execute("INSERT OR REPLACE INTO settings VALUES('destinations','')")
    c.execute("INSERT OR REPLACE INTO settings VALUES('dial_prefix','9')")
    c.execute("INSERT INTO jobs(id,direction,number,status,created,owner) VALUES(?,?,?,?,?,?)",('e'*32,'out','22709000','queued',0,'admin'))
   (root/'docs'/('e'*32)).write_bytes(b'%PDF-1.4\n')
   with patch.object(worker,'R',root),patch.object(worker,'S',root),patch.object(worker,'D',root),patch.object(worker,'snapshot',return_value=[]),patch.object(worker,'client',return_value='request id is 42 (group id 42)'):
    worker.tick()
   self.assertFalse((root/'outgoing'/('e'*32+'.call')).exists())
   with sqlite3.connect(root/'fax.db') as c:self.assertEqual(c.execute('SELECT engine_id,dial_number FROM jobs').fetchone(),('42','922709000'))
   with sqlite3.connect(root/'fax.db') as c:self.assertEqual(c.execute('SELECT status FROM jobs').fetchone()[0],'dispatching')

class NavigationBaleTests(PanelTests):
 def test_return_path(self):
  self.assertEqual(app.list_url('/?tab=failed&q=123'),'/?tab=failed&q=123')
  self.assertEqual(app.list_url('//example.org/'),'/')
  self.assertEqual(app.list_url('https://example.org/'),'/')
 def test_hide_preserves_filter(self):
  t=self.login();i='f'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created) VALUES(?,?,?,?,?)",(i,'out','123','failed',123))
  try:
   r=self.client.post('/job/'+i+'/hide',data={'csrf':t,'back':'/?tab=failed&q=123'},base_url='https://localhost')
   self.assertEqual(r.headers['Location'],'/?tab=failed&q=123')
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))
 def test_bale_config(self):
  t=self.login()
  try:
   r=self.client.post('/bale/settings',data={'csrf':t,'mode':'text','bot_token':'123456:abcdefghijklmnop','chat_id':'123'},base_url='https://localhost')
   self.assertEqual(r.status_code,302)
   self.assertNotIn(b'123456:abcdefghijklmnop',self.client.get('/?tab=settings',base_url='https://localhost').data)
  finally:
   with app.db() as c:c.execute("DELETE FROM settings WHERE key LIKE 'bale_%'");c.execute('DELETE FROM bale_delivery')
 def test_bale_mock(self):
  import bale
  from unittest.mock import patch,MagicMock
  response=MagicMock(status=200);response.read.return_value=b'{"ok":true}'
  with patch.object(bale.http.client,'HTTPSConnection') as conn:
   conn.return_value.getresponse.return_value=response
   self.assertTrue(bale.deliver({'bale_token':'123456:abcdefghijklmnop','bale_chat':'123'},'test'))
   self.assertIn('/sendMessage',conn.return_value.request.call_args.args[1])

class UploadCompatibilityTests(PanelTests):
 def test_real_pdf_upload(self):
  from pypdf import PdfWriter
  b=io.BytesIO();w=PdfWriter();w.add_blank_page(width=595,height=842);w.write(b)
  t=self.login()
  for data in (b.getvalue(),b'\n'+b.getvalue()):
   r=self.client.post('/send',data={'csrf':t,'number':'555123456','file':(io.BytesIO(data),'document.pdf')},base_url='https://localhost')
   with self.client.session_transaction() as s: messages=s.get('_flashes',[])
   self.assertEqual(r.headers.get('Location'),'/?tab=queue',str(messages))
  with app.db() as c:
   rows=c.execute("SELECT id,document_pages FROM jobs WHERE number='555123456'").fetchall()
   self.assertEqual(len(rows),2)
   for i,pages in rows:
    self.assertEqual(pages,1)
    (Path(tmp.name)/'docs'/i).unlink(missing_ok=True)
   c.execute("DELETE FROM jobs WHERE number='555123456'")
 def test_workspace_cards(self):
  self.login()
  for tab in ('dashboard','inbox','sent','queue','failed','archive','trash','settings','account','notices'):
   r=self.client.get('/?tab='+tab,base_url='https://localhost')
   self.assertEqual(r.status_code,200)
   self.assertIn(b'class="hero',r.data)

 def test_signature_detection(self):
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'document'
   for data,kind in [(b'%PDF-1.7','pdf'),(b'\n%PDF-1.4','pdf'),(b'II*\x00','tiff'),(b'MM\x00*','tiff'),(b'II+\x00','tiff'),(b'not pdf','')]:
    p.write_bytes(data)
    self.assertEqual(app.upload_kind(p),kind)

class MultiFormatTests(PanelTests):
 def test_images(self):
  from PIL import Image
  t=self.login()
  for fmt in ('PNG','JPEG','BMP','WEBP','TIFF','GIF'):
   b=io.BytesIO();Image.new('RGB',(100,80),'white').save(b,format=fmt)
   r=self.client.post('/send',data={'csrf':t,'number':'555987654','file':(io.BytesIO(b.getvalue()),'photo.'+fmt.lower())},base_url='https://localhost')
   with self.client.session_transaction() as s: messages=s.get('_flashes',[])
   self.assertEqual(r.headers.get('Location'),'/?tab=queue',str(messages))
  with app.db() as c:
   rows=c.execute("SELECT id,document_pages FROM jobs WHERE number='555987654'").fetchall()
   self.assertEqual(len(rows),6)
   for i,pages in rows:
    p=Path(tmp.name)/'docs'/i
    self.assertEqual(app.upload_kind(p),'pdf')
    self.assertEqual(pages,1)
    p.unlink()
   c.execute("DELETE FROM jobs WHERE number='555987654'")
 def test_text(self):
  from PIL import features
  self.assertTrue(features.check_feature('raqm'))
  t=self.login()
  r=self.client.post('/send',data={'csrf':t,'number':'555987655','input_mode':'text','fax_text':'سلام و احترام — English 123'},base_url='https://localhost')
  with self.client.session_transaction() as s: messages=s.get('_flashes',[])
  self.assertEqual(r.headers.get('Location'),'/?tab=queue',str((r.status_code,messages,r.data[:500])))
  with app.db() as c:
   i,pages=c.execute("SELECT id,document_pages FROM jobs WHERE number='555987655'").fetchone()
   p=Path(tmp.name)/'docs'/i
   self.assertEqual(app.upload_kind(p),'pdf');self.assertEqual(pages,1);p.unlink()
   c.execute("DELETE FROM jobs WHERE number='555987655'")

class QueueRouteTests(PanelTests):
 def test_active_count_and_route(self):
  self.login();i='d'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,dtmf,answer_wait,dial_number,stage,owner) VALUES(?,?,?,?,?,?,?,?,?,?)",(i,'out','22709000','dispatching',123,'8',7,'922709000','dialing','admin'))
  try:
   r=self.client.get('/?tab=queue',base_url='https://localhost')
   self.assertIn('صف و در حال ارسال'.encode(),r.data)
   self.assertIn(b'IVR:',r.data)
   r=self.client.get('/job/'+i,base_url='https://localhost')
   self.assertIn(b'<bdi>8</bdi>',r.data)
   self.assertIn(b'922709000',r.data)
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))
 def test_failure_help(self):
  self.assertIn('پاسخ نداده',app.failure_help('No answer'))
  self.assertIn('سیگنال فکس',app.failure_help('No carrier'))
  self.assertIn('تایید نشده',app.failure_help('No confirmed result'))

class CancellationTests(PanelTests):
 def test_cancel_active_is_request(self):
  t=self.login();i='b'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,stage,owner) VALUES(?,?,?,?,?,?,?)",(i,'out','123','dispatching',123,'dialing','admin'))
  try:
   r=self.client.post('/cancel/'+i,data={'csrf':t},base_url='https://localhost')
   self.assertEqual(r.status_code,302)
   with app.db() as c:self.assertEqual(tuple(c.execute('SELECT status,stage FROM jobs WHERE id=?',(i,)).fetchone()),('dispatching','cancel_requested'))
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class LiveStatusTests(PanelTests):
 def test_live_asset_auth_and_csp(self):
  r=self.client.get('/assets/live.js',base_url='https://localhost')
  self.assertEqual(r.status_code,302)
  self.login()
  r=self.client.get('/assets/live.js',base_url='https://localhost')
  self.assertEqual(r.status_code,200)
  self.assertIn(b'fetch(url',r.data)
  self.assertIn("script-src 'self'",r.headers['Content-Security-Policy'])
 def test_queue_live_regions(self):
  self.login()
  for url in ('/?tab=queue','/?tab=queue&_live=1&q=123'):
   r=self.client.get(url,base_url='https://localhost')
   self.assertEqual(r.status_code,200)
   self.assertIn(b'data-live-region="metrics"',r.data)
   self.assertIn(b'data-live-region="table"',r.data)
   self.assertIn(b'/assets/live.js',r.data)
 def test_detail_live_keeps_note_outside_region(self):
  self.login();i='a'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,owner) VALUES(?,?,?,?,?,?)",(i,'out','123','queued',123,'admin'))
  try:
   r=self.client.get('/job/'+i+'?_live=1',base_url='https://localhost')
   self.assertEqual(r.status_code,200)
   self.assertIn(b'data-live-region="document"',r.data)
   self.assertIn(b'data-live-region="technical"',r.data)
   self.assertIn(b'name="note"',r.data)
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class HylaTests(unittest.TestCase):
 def test_format(self):
  import worker
  self.assertEqual(worker.parse_status('5|SFabc|D| 1:1 | 1:1|'),[('5','SFabc','D',1,1,1,'')])
 def test_dial(self):
  import worker
  self.assertEqual(worker.dial_string('9','22709000','8',2),'922709000,,,8')
 def test_uncertain_never_resubmits(self):
  import worker
  from unittest.mock import patch
  i='d'*32
  with app.db() as c:c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,engine_tag) VALUES(?,?,?,?,?,?)",(i,'out','123','unknown',0,'SF'+i))
  try:
   with patch.object(worker,'db',app.db),patch.object(worker,'snapshot',return_value=[]),patch.object(worker,'client') as cl:
    worker.tick();cl.assert_not_called()
   with patch.object(worker,'db',app.db):worker.sync([('42','SF'+i,'D',1,1,1,'')])
   with app.db() as c:self.assertEqual(c.execute('SELECT status FROM jobs WHERE id=?',(i,)).fetchone()[0],'success')
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id=?',(i,))

class SmartObservationTests(unittest.TestCase):
 def test_session_metrics(self):
  import worker
  self.assertEqual(worker.session_metrics(['Dec 05 21:40:22.20: [1]: DIAL 123','Dec 05 21:40:33.81: [1]: --> [7:CONNECT]','Dec 05 21:41:21.43: [1]: SESSION END']),(11.61,59.23))
 def test_modem_choice(self):
  import worker
  c=sqlite3.connect(':memory:')
  c.execute('CREATE TABLE fax_observations(dial,modem,outcome)')
  self.assertEqual(worker.choose_modem(c,'123',['ttyIAX1','ttyIAX2']),'localhost')
  c.execute("INSERT INTO fax_observations VALUES('123','ttyIAX1','t1')")
  self.assertEqual(worker.choose_modem(c,'123',['ttyIAX1','ttyIAX2']),'ttyIAX2@localhost')
  self.assertEqual(worker.choose_modem(c,'124',['ttyIAX1','ttyIAX2']),'localhost')
 def test_t1_message(self):
  self.assertIn('شکست مذاکره',app.failure_help('No answer (T.30 T1 timeout)'))

class AdaptiveSpeedTests(unittest.TestCase):
 def test_speed(self):
  import worker,sqlite3
  c=sqlite3.connect(':memory:')
  c.execute('CREATE TABLE fax_observations(job,dial,outcome)')
  c.execute('CREATE TABLE fax_plans(job,speed)')
  self.assertEqual(worker.adaptive_plan(c,'123'),(14400,'baseline'))
  c.execute("INSERT INTO fax_observations VALUES('a','123','t1')")
  self.assertEqual(worker.adaptive_plan(c,'123'),(14400,'t1'))
  c.execute("INSERT INTO fax_observations VALUES('b','123','training')")
  self.assertEqual(worker.adaptive_plan(c,'123'),(9600,'training'))
  c.execute("INSERT INTO fax_plans VALUES('b',9600)")
  self.assertEqual(worker.adaptive_plan(c,'123'),(7200,'training'))
  c.execute("INSERT INTO fax_observations VALUES('c','123','success')")
  c.execute("INSERT INTO fax_plans VALUES('c',7200)")
  self.assertEqual(worker.adaptive_plan(c,'123'),(7200,'known'))

class SmartRouteTests(unittest.TestCase):
 def test_budget(self):
  import worker,sqlite3
  c=sqlite3.connect(':memory:')
  c.executescript("CREATE TABLE fax_observations(dial,outcome,connect_seconds); CREATE TABLE fax_route_events(job,event,at); CREATE TABLE jobs(id,status,dial_number); CREATE TABLE fax_route_tokens(job,digits);")
  self.assertEqual(worker.route_budget(c,'123',90,2),(90,6))
  c.execute("INSERT INTO fax_observations VALUES('123','success',11.61)")
  self.assertEqual(worker.route_budget(c,'123',90,2),(27,6))
  c.execute("INSERT INTO fax_observations VALUES('123','t1',11.61)")
  self.assertEqual(worker.route_budget(c,'123',90,2),(90,6))
 def test_token(self):
  import worker,sqlite3
  c=sqlite3.connect(':memory:')
  c.execute("CREATE TABLE fax_route_tokens(token PRIMARY KEY,job UNIQUE,target,digits,ring,scan,expires)")
  token=worker.make_route(c,'a'*32,'944194934','8',90,6)
  self.assertRegex(token,r'^88997[0-9]{12}$')
  self.assertEqual(c.execute('SELECT target,digits FROM fax_route_tokens').fetchone(),('944194934','8'))
  with self.assertRaises(ValueError):worker.make_route(c,'b'*32,'944194934','8,9',90,6)
 def test_smart_flag_default(self):
  import worker,tempfile
  from unittest.mock import patch
  with tempfile.TemporaryDirectory() as d:
   with patch.object(worker,'SMART_FLAG',Path(d)/'missing'):
    self.assertFalse(worker.smart_ready())

class SmartPanelTests(PanelTests):
 def test_smart_settings(self):
  t=self.login()
  try:
   r=self.client.post('/smart/settings',data={'csrf':t,'smart_live':'0','smart_speed':'0','smart_modem':'1'},base_url='https://localhost')
   self.assertEqual(r.status_code,302)
   with app.db() as c:self.assertEqual(c.execute("SELECT value FROM settings WHERE key='smart_speed'").fetchone()[0],'0')
   self.assertIn(b'id="smart-engine"',self.client.get('/?tab=settings',base_url='https://localhost').data)
  finally:
   with app.db() as c:c.execute("DELETE FROM settings WHERE key IN ('smart_live','smart_speed','smart_modem')")

class SmartDiagnosticsTests(PanelTests):
 def test_specific_errors(self):
  self.assertIn('شماره‌گیری انجام نشده',app.failure_help('Conversion or policy error: smart modem context not verified'))
  self.assertIn('مسیر هوشمند آماده نیست',app.failure_help('Smart prerequisites: system permission or modem context not verified'))
 def test_actions_render(self):
  self.login()
  r=self.client.get('/?tab=settings',base_url='https://localhost')
  self.assertEqual(r.status_code,200)
  self.assertIn(b'/smart/action/prepare',r.data)
  self.assertIn(b'/smart/action/diagnose',r.data)

class UpgradePanelTests(PanelTests):
 def test_stale_install_redirect(self):
  from unittest.mock import patch
  t=self.login()
  with patch.object(app,'upgrade_status',return_value={'state':'checking'}):
   r=self.client.post('/upgrade/install',data={'csrf':t},base_url='https://localhost')
   self.assertEqual(r.status_code,303)
 def test_update_panel(self):
  self.login()
  r=self.client.get('/?tab=settings',base_url='https://localhost')
  self.assertEqual(r.status_code,200)
  self.assertIn(b'upgrade-steps',r.data)

class ActualIaxRouteTests(unittest.TestCase):
 def test_actual_user_not_peer(self):
  import worker
  def run(command):
   if command=='iax2 show users':return '6100 secret auth from-internal Yes Host\n6102 secret auth from-internal Yes Host'
   return "[ Included context 'bad-number' ]\n '_X.' => Congestion"
  self.assertFalse(worker.smart_path_ok(run))
 def test_actual_user_custom_route(self):
  import worker
  def run(command):
   if command=='iax2 show users':return '6100 secret auth from-internal Yes Host\n6102 secret auth from-internal Yes Host'
   return "[ Included context 'from-internal-custom' ]\n '_88997XXXXXXXXXXXX' => Goto(sanefax-smart-entry,token,1)\n '_X.' => Congestion"
  self.assertTrue(worker.smart_path_ok(run))
 def test_unclaimed_error(self):
  self.assertIn('اشغال واقعی مقصد تایید نشده',app.failure_help('Smart route unclaimed: Busy'))

class FaxTimelineTests(unittest.TestCase):
 def test_session_events(self):
  import worker
  report=worker.parse_session_report(['Dec 05 23:14:13.66: [1]: DIAL 123','Dec 05 23:14:26.29: [1]: --> [7:CONNECT]','Dec 05 23:14:36.29: [1]: MODEM TIMEOUT: receiving HDLC frame data','Dec 05 23:14:43.50: [1]: MODEM TIMEOUT: waiting for v.21 carrier','Dec 05 23:15:12.55: [1]: No answer (T.30 T1 timeout)','Dec 05 23:15:13.93: [1]: SESSION END'])
  self.assertEqual(report['counts'],{'v21':1,'hdlc':1})
  self.assertEqual(len(report['events']),6)
class UpgradeFragmentTests(PanelTests):
 def test_fragment(self):
  self.login()
  r=self.client.get('/upgrade/status-fragment',base_url='https://localhost')
  self.assertEqual(r.status_code,200)
  self.assertIn(b'upgrade-steps',r.data)

class ExplicitIvrRouteTests(unittest.TestCase):
 def test_dialplan_uses_configured_wait_and_no_tonescan_gate(self):
  conf=(Path(__file__).resolve().parents[1]/'sanefax.conf').read_text()
  section=conf.split('[sanefax-smart-answered]',1)[1].split('[sanefax-smart-end]',1)[0]
  self.assertNotIn('ToneScan(',section)
  self.assertNotIn('GOSUB_RESULT=ABORT',section)
  self.assertIn('CONFIGURED_IVR',section)
  self.assertLess(section.index('Wait(${ARG3})'),section.index('SendDTMF(${ARG2}'))
  self.assertLess(section.index('SendDTMF(${ARG2}'),section.index('Wait(${ARG4})'))
  self.assertIn('U(sanefax-smart-answered^${SF_JOB}^${SF_DIGITS}^${SF_BEFORE}^${SF_AFTER})',conf)
 def test_ivr_failure_not_busy(self):
  self.assertIn('اشغال واقعی مقصد تایید نشده',app.failure_help('Smart IVR stopped before DTMF: Busy'))

class ProtocolEvidenceTests(unittest.TestCase):
 def test_explicit_protocol_only(self):
  import worker
  report=worker.parse_session_report(['Dec 05 23:14:13.66: [1]: DIAL 123','Dec 05 23:14:26.29: [1]: --> [7:CONNECT]','Dec 05 23:14:27.00: [1]: RECV DIS','Dec 05 23:14:28.00: [1]: SEND DCS','Dec 05 23:14:29.00: [1]: USE 14400 bit/s','Dec 05 23:14:30.00: [1]: RECV MCF','Dec 05 23:14:31.00: [1]: SESSION END'])
  self.assertEqual(report['protocol']['rx_DIS']['count'],1)
  self.assertEqual(report['negotiated']['speed'],14400)
  self.assertNotIn('tone_CED',report['protocol'])
  self.assertNotIn('ecm',report['negotiated'])
class BulkJobsTests(PanelTests):
 def test_bulk_trash_restore_and_active_guard(self):
  t=self.login();i='f'*32;j='e'*32
  with app.db() as c:
   c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,owner) VALUES(?,?,?,?,?,?)",(i,'out','123','failed',123,'admin'))
   c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,owner) VALUES(?,?,?,?,?,?)",(j,'out','123','dispatching',123,'admin'))
  try:
   r=self.client.post('/jobs/bulk',data={'csrf':t,'job':[i,j],'action':'trash','confirm':'yes'},base_url='https://localhost')
   self.assertEqual(r.status_code,409)
   with app.db() as c:self.assertEqual(c.execute('SELECT hidden FROM jobs WHERE id=?',(i,)).fetchone()[0],0)
   for action,hidden in [('trash',1),('restore',0)]:
    r=self.client.post('/jobs/bulk',data={'csrf':t,'job':i,'action':action,'confirm':'yes'},base_url='https://localhost')
    self.assertEqual(r.status_code,302)
    with app.db() as c:self.assertEqual(c.execute('SELECT hidden FROM jobs WHERE id=?',(i,)).fetchone()[0],hidden)
  finally:
   with app.db() as c:c.execute('DELETE FROM jobs WHERE id IN (?,?)',(i,j))

class SharedMailboxTests(PanelTests):
 def test_box_membership_and_revocation(self):
  from werkzeug.security import generate_password_hash
  i='d'*32
  with app.db() as c:
   c.execute("INSERT OR REPLACE INTO users VALUES('boxoperator',?,'operator')",(generate_password_hash('box-test'),))
   c.execute("INSERT OR REPLACE INTO mailboxes VALUES('6199','test','admin')")
   c.execute("INSERT OR REPLACE INTO jobs(id,direction,number,status,created,owner,did) VALUES(?,?,?,?,?,?,?)",(i,'in','123','received',123,'admin','6199'))
  try:
   with self.client.session_transaction(base_url='https://localhost') as sess:sess.update(user='boxoperator',role='operator',csrf='token')
   self.assertEqual(self.client.get('/job/'+i,base_url='https://localhost').status_code,404)
   with app.db() as c:c.execute("INSERT INTO mailbox_members VALUES('6199','boxoperator')")
   self.assertEqual(self.client.get('/job/'+i,base_url='https://localhost').status_code,200)
   with app.db() as c:c.execute("DELETE FROM mailbox_members WHERE did='6199'")
   self.assertEqual(self.client.get('/job/'+i,base_url='https://localhost').status_code,404)
  finally:
   with app.db() as c:
    c.execute("DELETE FROM mailbox_members WHERE did='6199'")
    c.execute("DELETE FROM mailboxes WHERE did='6199'")
    c.execute("DELETE FROM jobs WHERE id=?",(i,))
    c.execute("DELETE FROM users WHERE name='boxoperator'")

class ImmediateUpdaterTests(PanelTests):
 def test_immediate_path_unit(self):
  s=(Path(__file__).resolve().parents[1]/'upgrade-setup.sh').read_text()
  self.assertIn('PathExists=/var/lib/sanefax-upgrade/request/check',s)
  self.assertIn('PathExists=/var/lib/sanefax-upgrade/request/install',s)
  self.assertIn('enable --now sanefax-upgrade.timer sanefax-upgrade.path',s)
 def test_busy_request_rejected(self):
  from unittest.mock import patch
  t=self.login()
  with patch.object(app,'upgrade_status',return_value={'state':'running'}):
   self.assertEqual(self.client.post('/upgrade/check',data={'csrf':t},headers={'X-SaneFax-Async':'1'},base_url='https://localhost').status_code,409)

class ClassOneTraceTests(unittest.TestCase):
 def test_supplied_class1_trace(self):
  import worker
  traces=['--> HDLC<15:FF C8 01 00 73 5F 23 01 FB C1 01 01 18 90 61>','--> [2:OK]','REMOTE best rate 9600 bit/s','REMOTE format support: MH, MR, MMR','REMOTE supports T.30 Annex A, 256-byte ECM','USE 9600 bit/s','USE error correction mode','SEND training at v.29 9600 bit/s','<-- HDLC<7:FF C8 C1 00 62 1F 22>','--> [2:OK]','--> HDLC<5:FF C8 21 57 BE>','--> [2:OK]','TRAINING succeeded','SEND begin page','--> HDLC<5:FF C8 31 45 8F>','--> [2:OK]','SEND recv MCF (message confirmation)','SEND end page','SESSION END']
  report=worker.parse_session_report(['Dec 05 23:45:%02d.00: [1]: %s'%(i,x) for i,x in enumerate(traces)])
  for key in ('rx_DIS','tx_DCS','tx_TCF','rx_CFR','rx_MCF'):self.assertIn(key,report['protocol'])
  self.assertEqual(report['protocol']['rx_MCF']['count'],1)
  self.assertNotIn('tx_MCF',report['protocol'])
  self.assertEqual(report['remote']['max_speed'],9600)
  self.assertEqual(report['negotiated']['modulation'],'v.29')
  self.assertEqual(report['negotiated']['ecm'],'on')
 def test_unconfirmed_or_truncated_frame(self):
  import worker
  self.assertIsNone(worker.decode_hdlc('--> HDLC<15:FF C8 01>'))
  r=worker.parse_session_report(['Dec 05 23:45:00.00: [1]: --> HDLC<5:FF C8 21 57 BE>','Dec 05 23:45:01.00: [1]: --> [5:ERROR]'])
  self.assertNotIn('rx_CFR',r['protocol'])
 def test_peer_capability_policy(self):
  import worker,json
  c=sqlite3.connect(':memory:')
  c.executescript('CREATE TABLE fax_observations(job,dial,outcome);CREATE TABLE fax_plans(job,speed);CREATE TABLE fax_session_reports(job,data);')
  c.execute("INSERT INTO fax_observations VALUES('a','123','success')")
  c.execute("INSERT INTO fax_plans VALUES('a',14400)")
  c.execute("INSERT INTO fax_session_reports VALUES('a',?)",(json.dumps({'version':3,'remote':{'max_speed':9600},'protocol':{'rx_DIS':{'count':1}}}),))
  self.assertEqual(worker.protocol_adaptive_plan(c,'123'),(9600,'remote_capability'))
  c.execute("INSERT INTO fax_observations VALUES('b','123','t1')")
  self.assertEqual(worker.protocol_adaptive_plan(c,'123'),(14400,'t1'))

class RootCauseTests(unittest.TestCase):
 def base(self,**kwargs):
  return dict({'status':'failed','detail':'T.30 T1 timeout','pages':0,'dtmf':''},**kwargs)
 def hist(self,**kwargs):
  return dict({'t1_count':3,'modem_count':2,'other_success':1},**kwargs)
 def test_t1_repeated_not_proof_of_destination_failure(self):
  d=app.diagnose_fax(self.base(),{'counts':{'hdlc':1,'v21':5}}, {'answer':'answered','hangup':'2'},self.hist())
  self.assertEqual(d['code'],'PRE_DIS')
  self.assertIn('غیرقطعی',d['certainty'])
  self.assertIn('مسیر صوتی',d['location'])
  self.assertIn('نه اینکه سرور',d['technical'])
 def test_partial_and_unknown_override(self):
  self.assertEqual(app.diagnose_fax(self.base(pages=1),{}, {},self.hist())['code'],'PARTIAL')
  self.assertEqual(app.diagnose_fax(self.base(status='unknown'),{}, {},self.hist())['code'],'UNKNOWN')
 def test_local_and_ivr(self):
  self.assertEqual(app.diagnose_fax(self.base(detail='Document read error'),{}, {},self.hist())['code'],'DOCUMENT')
  self.assertEqual(app.diagnose_fax(self.base(detail='Busy',dtmf='8'),{}, {'scan':'TIMEOUT'},self.hist())['code'],'IVR')
 def test_no_false_pre_dis_when_dis_received(self):
  self.assertNotEqual(app.diagnose_fax(self.base(),{'protocol':{'rx_DIS':{'count':1}}}, {},self.hist())['code'],'PRE_DIS')
 def test_training_ecm_mcf_busy(self):
  for detail,code in [('training failed','TRAINING'),('ECM failure','ECM'),('missing MCF','MCF'),('Busy','BUSY'),('no answer','NO_ANSWER')]:
   self.assertEqual(app.diagnose_fax(self.base(detail=detail),{}, {},self.hist())['code'],code)
