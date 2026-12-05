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
  self.assertEqual(r.status_code,400)
 def test_outbound_requires_allowlist(self):
  t=self.login()
  self.assertEqual(self.client.post('/settings',data=dict(csrf=t,enabled='yes',destinations=''),base_url='https://localhost').status_code,400)

class FaxOptionsTests(unittest.TestCase):
 def test_valid(self):
  with app.app.test_request_context('/'):
   self.assertEqual(app.fax_options({'dtmf':',,,,,,,123','ring_wait':'120'},'admin','02112345678'),(',,,,,,,123',0,120,0))
 def test_injection(self):
  from werkzeug.exceptions import BadRequest
  with app.app.test_request_context('/'):
   with self.assertRaises(BadRequest):app.fax_options({'dtmf':'1\\nChannel: SIP/test'},'admin','02112345678')
