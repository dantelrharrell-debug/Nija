import test from "node:test";
import assert from "node:assert/strict";
import {loadTiqTestReturn,testReturnPreviewEnabled,watchTiqTestReturn} from "../src/lib/tiqTestPaymentReturn.mjs";

const search="?session_id=cs_test_SyntheticReturnFixture";
const json=(status,body)=>new Response(JSON.stringify(body),{status,headers:{"Content-Type":"application/json"}});

test("return view only activates at the exact protected staging hostname",()=>{
  assert.equal(testReturnPreviewEnabled("true","nija-trading-challenge-staging.vercel.app"),true);
  assert.equal(testReturnPreviewEnabled("true","game.nijaaitrading.com"),false);
  assert.equal(testReturnPreviewEnabled(undefined,"nija-trading-challenge-staging.vercel.app"),false);
});
test("only one valid TEST payment pointer is sent, same-origin with no redirect or cache",async()=>{
  let called=0;
  const request=async (url,options)=>{
    called++;
    assert.equal(url,"/sandbox/report/return"+search);
    assert.equal(options.credentials,"same-origin");
    assert.equal(options.cache,"no-store");
    assert.equal(options.redirect,"error");
    return json(200,{report:{tradingIQ:0,rounds:12,challenges:Array(6).fill({}),assessments:{}}});
  };
  for(const bad of ["",search+"&owner=other","?session_id=cs_live_secret",search+"&session_id=cs_test_ExtraPointer"])
    assert.deepEqual(await loadTiqTestReturn(bad,{request}),{state:"invalid"});
  assert.equal(called,0);
  assert.equal((await loadTiqTestReturn(search,{request})).state,"ready");
  assert.equal(called,1);
});
test("unverified, pending, malformed and revoked outcomes never display a report",async()=>{
  for(const [status,state] of [[401,"sign_in"],[403,"unavailable"],[404,"unavailable"],[409,"pending"],[503,"retry"]])
    assert.deepEqual(await loadTiqTestReturn(search,{request:async()=>json(status,{report:{tradingIQ:20}})}),{state});
  assert.deepEqual(await loadTiqTestReturn(search,{request:async()=>json(200,{report:{tradingIQ:20}})}),{state:"retry"});
});

const validReport={tradingIQ:70,rounds:12,challenges:Array(6).fill({}),assessments:{}};

function returnBrowserFixture(initiallyHidden=false){
  const page=new EventTarget();
  const visibility=Object.assign(new EventTarget(),{hidden:initiallyHidden});
  const reads=[];
  const displayed=[];
  const publish=next=>displayed.push(next.state);
  const dispose=watchTiqTestReturn(search,{
    page,visibility,publish,conceal:publish,
    request:(_url,{signal})=>new Promise(resolve=>reads.push({signal,resolve}))
  });
  return {reads,displayed,dispose,
    visibilityChange(hidden){
      visibility.hidden=hidden;
      visibility.dispatchEvent(new Event("visibilitychange"));
    },
    hidePage(){page.dispatchEvent(new Event("pagehide"));},
    showPage(persisted){page.dispatchEvent(Object.assign(new Event("pageshow"),{persisted}));}
  };
}
const settle=()=>new Promise(resolve=>setImmediate(resolve));

test("hidden report is removed immediately and requires fresh buyer authorization when visible",async()=>{
  const b=returnBrowserFixture();
  try{
    b.reads[0].resolve(json(200,{report:validReport}));
    await settle();
    assert.equal(b.displayed.at(-1),"ready");
    b.visibilityChange(true);
    assert.equal(b.displayed.at(-1),"loading");
    assert.equal(b.reads.length,1);
    b.visibilityChange(false);
    assert.equal(b.reads.length,2);
    b.reads[1].resolve(json(403,{}));
    await settle();
    assert.equal(b.displayed.at(-1),"unavailable");
  }finally{b.dispose();}
});

test("back/forward restoration rechecks once, and ignores an aborted earlier response",async()=>{
  const b=returnBrowserFixture();
  try{
    b.showPage(false);
    assert.equal(b.reads.length,1);
    b.hidePage();
    assert.equal(b.reads[0].signal.aborted,true);
    assert.equal(b.displayed.at(-1),"loading");
    b.visibilityChange(false);
    assert.equal(b.reads.length,1);
    b.showPage(true);
    b.visibilityChange(false);
    assert.equal(b.reads.length,2);
    b.reads[1].resolve(json(401,{}));
    await settle();
    b.reads[0].resolve(json(200,{report:validReport}));
    await settle();
    assert.equal(b.displayed.at(-1),"sign_in");
    assert.equal(b.displayed.includes("ready"),false);
  }finally{b.dispose();}
});

test("initially hidden pages make no private request, and cleanup cancels pending work",async()=>{
  const b=returnBrowserFixture(true);
  assert.equal(b.reads.length,0);
  b.visibilityChange(false);
  assert.equal(b.reads.length,1);
  b.dispose();
  assert.equal(b.reads[0].signal.aborted,true);
  b.reads[0].resolve(json(200,{report:validReport}));
  await settle();
  b.showPage(true);
  assert.equal(b.reads.length,1);
  assert.equal(b.displayed.includes("ready"),false);
});
