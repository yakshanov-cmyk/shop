import time
import unittest
from pathlib import Path
from unittest.mock import patch
import instant

class RecipientTest(unittest.TestCase):
    def run_draft(self, recipient, duplicate=False):
        g = {'group':'test','src':'italianshops','srcMsg':19288,'date':int(time.time()*1000),'photos':['file'],'text':'990€-%=250€'}
        if recipient is not None: g['recipient']=recipient
        a = {'brand':'Gucci','title':'ботинки','weight':'1','category':'обувь','brand_tag':'Gucci'}
        writes=[]; sends=[]
        def api(path, body=None):
            if path=='/api/queue': return {'queue':[g]}
            if path.startswith('/api/idraft?'): return {'key':'exists'} if duplicate else {'missing':True}
            writes.append((path,body)); return {'ok':True}
        def tg(method, **kwargs):
            sends.append((method,kwargs)); return {'photo':[{'file_id':'result'}],'message_id':9}
        def card(*args, eur=None):
            Path(args[-1]).write_bytes(b'test'); return args[-1]
        with patch.multiple(instant, api=api, tg=tg, ai=lambda *a_: a, clean=lambda a_,t:a_, download=lambda f,p:p, card=card, build_caption=lambda *a_:'test', kurs=lambda:100), patch.object(instant.time,'sleep',lambda _:None):
            instant.do_draft('test')
        return sends,writes
    def test_manager(self):
        sends,writes=self.run_draft(200)
        self.assertEqual(sends[0][0],'sendPhoto'); self.assertEqual(sends[0][1]['chat_id'],200)
        draft=next(b for p,b in writes if p=='/api/idraft' and 'item' in b); self.assertEqual(draft['chat'],200); self.assertEqual(draft['msg'],9)
        self.assertEqual(draft['item']['price'],30000)
        self.assertTrue(any(x['callback_data'].startswith('ipub:') for row in sends[0][1]['reply_markup']['inline_keyboard'] for x in row if 'callback_data' in x))
    def test_legacy(self):
        sends,_=self.run_draft(None); self.assertEqual(sends[0][1]['chat_id'],instant.OWNER)
    def test_duplicate(self):
        sends,writes=self.run_draft(200,True); self.assertEqual(sends[0][0],'sendMessage'); self.assertEqual(sends[0][1]['chat_id'],200); self.assertFalse(any(p=='/api/idraft' for p,b in writes))
if __name__=='__main__': unittest.main()
