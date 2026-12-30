import test from 'node:test';
import assert from 'node:assert/strict';
import worker from './worker.js';

test('calendar callbacks are owner-only, current revision only, and never publish immediately', async () => {
  const originalNow=Date.now, originalFetch=globalThis.fetch;
  Date.now=()=>Date.parse('2027-01-04T10:00:00Z');
  const storage=new Map(), calls=[];const owner=123,lana=321,key='plan-2027-01-04-v1';
  const set=(k,v)=>storage.set(k,JSON.stringify(v)); const get=k=>JSON.parse(storage.get(k)||'null');
  const DB={get:async k=>storage.get(k)??null,put:async(k,v)=>storage.set(k,v),delete:async k=>storage.delete(k),list:async ({prefix})=>({keys:[...storage.keys()].filter(k=>k.startsWith(prefix)).map(name=>({name})),list_complete:true})};
  const env={DB,OWNER_ID:String(owner),BOT_TOKEN:'test',WEBHOOK_SECRET:'secret',GH_TOKEN:'mock'};
  const seed=()=>{set('admin:lana',lana);set('idraft:plan-current-2027-01-04',{ready:true,owner,revision:1,msg:101,hash:'abc',publication:'18:00'});set('idraft:'+key,{chat:owner,revision:1,msg:101,hash:'abc'});storage.delete('dec:'+key);};
  globalThis.fetch=async (url,init)=>{calls.push({url:String(url),body:JSON.parse(init.body)});return String(url).includes('github.com')?{status:204}:{json:async()=>({ok:true,result:{message_id:4}})};};
  let uid=1;
  const cb=(from,data,mid=101,chat=from)=>worker.fetch(new Request('https://w/tg',{method:'POST',headers:{'X-Telegram-Bot-Api-Secret-Token':'secret'},body:JSON.stringify({update_id:uid++,callback_query:{id:'q'+uid,from:{id:from},message:{chat:{id:chat,type:'private'},message_id:mid},data}})}),env);
  try{
    seed();await cb(lana,'plan:approve:2027-01-04:1');assert.equal(get('dec:'+key),null);
    await cb(owner,'plan:approve:2027-01-04:1',999);assert.equal(get('dec:'+key),null);
    await cb(owner,'ipub:'+key);assert.equal(get('dec:'+key),null);
    await cb(owner,'plan:approve:2027-01-04:1');assert.equal(get('dec:'+key).d,'plan_approved');assert.equal(get('dec:'+key).approved_by,owner);
    assert.equal(calls.filter(x=>x.url.includes('github.com')).length,0);
    await cb(owner,'plan:revise:2027-01-04:1');assert.equal(get('dec:'+key).d,'plan_approved');
    seed();await cb(owner,'plan:skip:2027-01-04:1');assert.equal(get('dec:'+key).d,'plan_skip');
    seed();await cb(owner,'plan:revise:2027-01-04:1');assert.equal(get('dec:'+key).d,'plan_revision');assert.equal(calls.filter(x=>x.body.event_type==='plan_revision').length,1);
    seed();Date.now=()=>Date.parse('2027-01-04T15:00:00Z');await cb(owner,'plan:approve:2027-01-04:1');assert.equal(get('dec:'+key),null);
  }finally{Date.now=originalNow;globalThis.fetch=originalFetch;}
});
