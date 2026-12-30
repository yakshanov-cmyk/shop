import base64, datetime as dt, gzip, json, unittest, io
from content_plan import (MSK, load_plan, prepare, publish, draft_key, root_key, fingerprint, safe_text, cover, fallback, preview)
from delivery import send_once

OWNER=123; CHANNEL=-456; DAY='2027-01-04'
ENTRY={'time':'18:00','rubric':'Выбираем вместе','topic':'Выбираем форму сумки для города','format':'Опрос','materials':'Фото как пример','cta':'Напишите, какой вариант вам нравится.','metric':'Голоса','draft_at':'11:00'}
TEXT='Выбираете сумку на каждый день? Подумайте, что носите с собой и как часто нужна свободная рука. Какой формат нравится вам?'

def now(hr,minute=0,day=DAY): return dt.datetime.combine(dt.date.fromisoformat(day),dt.time(hr,minute),MSK)

class Mock:
    def __init__(self):self.db={};self.dec={};self.sends=[];self.fail=False;self.seq=0
    def api(self,path,body=None):
        if path.startswith('/api/idraft?key='):return self.db.get(path.split('=',1)[1],{'missing':True}).copy()
        if path=='/api/idraft':self.db[body['key']]=body.copy();return {'ok':True}
        if path.startswith('/api/dec?key='):return self.dec.get(path.split('=',1)[1],{}).copy()
        if path=='/api/published':self.dec[body['key']]['published']=body['post'];return {'ok':True}
        raise AssertionError(path)
    def tg(self,method,**kwargs):
        self.sends.append((method,kwargs)); self.seq+=1
        if method=='sendPhoto':
            if self.fail:raise TimeoutError()
            return {'message_id':self.seq,'chat':{'id':kwargs['chat_id']},'photo':[{'file_id':'photo123'}]}
        return {'message_id':self.seq}
    def prepare(self,hour=11,minute=0,rev=None):
        return prepare(self.api,self.tg,send_once,ENTRY,DAY,OWNER,now(hour,minute),rev,lambda e,p:(TEXT,False),lambda e:io.BytesIO(b'image'))
    def approve(self,rev=1):
        key=draft_key(DAY,rev);d=self.db[key];self.dec[key]={'d':'plan_approved','approved_by':OWNER,'hash':d['hash'],'msg':d['msg']}
    def public(self,h=18,m=0,enabled=True):return publish(self.api,self.tg,send_once,ENTRY,DAY,OWNER,CHANNEL,now(h,m),enabled)
    def photos(self,chat):return [kw for met,kw in self.sends if met=='sendPhoto' and kw['chat_id']==chat]

class CalendarTests(unittest.TestCase):
    def test_private_preview_one_only_no_review_or_public_state(self):
        m=Mock(); data={DAY:{**ENTRY,'format':'Пост'}}
        earlier=now(10,day='2026-12-30')
        invoke=lambda:preview(m.api,m.tg,send_once,data,OWNER,earlier,lambda e:(TEXT,False),lambda e:io.BytesIO(b'image'))
        self.assertEqual(invoke(),'private preview delivered')
        self.assertEqual(invoke(),'preview already delivered')
        self.assertEqual(len(m.photos(OWNER)),1)
        self.assertEqual(len(m.photos(CHANNEL)),0)
        self.assertNotIn(root_key(DAY),m.db)
        self.assertNotIn('reply_markup',m.photos(OWNER)[0])
        self.assertIn('ТЕСТ',m.photos(OWNER)[0]['caption'])

    def test_calendar_format_and_guard(self):
        data={}
        for i in range(365):
            d=dt.date(2027,1,1)+dt.timedelta(days=i);data[str(d)]={**ENTRY,'time':'12:00' if d.weekday()>=5 else '18:00'}
        enc=lambda data:base64.b64encode(gzip.compress(json.dumps(data).encode())).decode()
        self.assertEqual(len(load_plan(enc(data))),365)
        data.pop('2027-01-01');self.assertRaises(ValueError,load_plan,enc(data))
        self.assertTrue(safe_text(TEXT));self.assertFalse(safe_text(TEXT+' 9–13 тыс. ₽'));self.assertFalse(safe_text(TEXT+' В наличии!'))
    def test_draft_only_owner_and_no_duplicates(self):
        m=Mock(); self.assertEqual(m.prepare(10),'outside draft window');self.assertEqual(m.prepare(),'draft delivered')
        self.assertEqual(m.prepare(11,15),'already delivered');self.assertEqual(len(m.photos(OWNER)),1);self.assertEqual(len(m.photos(CHANNEL)),0)
        self.assertEqual(m.public(),'not approved');self.assertEqual(len(m.photos(CHANNEL)),0)
    def test_approval_and_schedule(self):
        m=Mock();m.prepare();m.approve()
        self.assertEqual(m.public(enabled=False),'publication disabled');self.assertEqual(m.public(17,59),'outside publication window')
        self.assertEqual(m.public(18,25),'outside publication window');self.assertEqual(m.public(),'published')
        self.assertEqual(m.public(18,10),'already published');self.assertEqual(len(m.photos(CHANNEL)),1)
        d=m.db[draft_key(DAY,1)];p=m.photos(CHANNEL)[0];self.assertEqual(p['caption'],d['html']);self.assertEqual(p['photo'],d['editorial_photo'])
    def test_invalid_owner_and_modified_revision(self):
        m=Mock();m.prepare();m.approve();k=draft_key(DAY,1);m.dec[k]['approved_by']=42;self.assertEqual(m.public(),'not approved')
        m.approve();m.db[k]['html']+=' изменение';self.assertEqual(m.public(),'changed after approval');self.assertEqual(len(m.photos(CHANNEL)),0)
    def test_revision_requires_new_approval(self):
        m=Mock();m.prepare();k=draft_key(DAY,1);m.dec[k]={'d':'plan_revision','approved_by':OWNER}
        self.assertEqual(m.prepare(12,rev=1),'draft delivered');self.assertEqual(m.db[root_key(DAY)]['revision'],2);self.assertEqual(m.prepare(12,rev=1),'stale revision')
        self.assertEqual(m.public(),'not approved');m.approve(2);self.assertEqual(m.public(),'published');self.assertEqual(len(m.photos(CHANNEL)),1)
    def test_uncertain_sends_are_never_retried(self):
        m=Mock();m.fail=True;self.assertRaises(TimeoutError,m.prepare);m.fail=False;self.assertRaises(RuntimeError,m.prepare,11,15);self.assertEqual(len(m.photos(OWNER)),1)
        n=Mock();n.prepare();n.approve();n.fail=True;self.assertRaises(TimeoutError,n.public);n.fail=False;self.assertRaises(RuntimeError,n.public,18,10);self.assertEqual(len(n.photos(CHANNEL)),1)
    def test_cover(self):
        from PIL import Image
        im=Image.open(cover(ENTRY));self.assertEqual(im.size,(1080,1080)); self.assertTrue(safe_text(fallback(ENTRY)))
    def test_native_poll_exact_options(self):
        m=Mock(); entry={**ENTRY,'topic':'Сумка: тоут или кросс-боди?'}
        self.assertEqual(prepare(m.api,m.tg,send_once,entry,DAY,OWNER,now(11)), 'draft delivered')
        self.assertFalse(m.photos(OWNER)); self.assertEqual(m.db[draft_key(DAY,1)]['poll']['options'],['тоут','кросс-боди'])
        m.approve();self.assertEqual(publish(m.api,m.tg,send_once,entry,DAY,OWNER,CHANNEL,now(18),True),'published')
        calls=[kw for meth,kw in m.sends if meth=='sendPoll'];self.assertEqual(len(calls),1);self.assertEqual(calls[0]['options'],[{'text':'тоут'},{'text':'кросс-боди'}]);self.assertTrue(calls[0]['is_anonymous'])

if __name__=='__main__':unittest.main()
