import assert from "node:assert/strict";
import test from "node:test";
import {TAKE_PREVIEW_RATE_LIMIT} from "../server/v515-pg-preview-rate-limit.mjs";
import {createTiq72PgProtectedStaging} from "../server/v515-pg-protected-staging.mjs";

const ORIGIN="https://nija-trading-challenge-staging.vercel.app";
const actor="tiq-stage-fixture";
const browser=()=>({method:"GET",url:"/sandbox/checkout/session",
  headers:{accept:"application/json","sec-fetch-site":"same-origin"}});
const owner=()=>({method:"POST",url:"/sandbox/owner/adult-review",
  headers:{origin:ORIGIN,"sec-fetch-site":"same-origin"},
  [Symbol.asyncIterator]:()=>assert.fail("request body was read before cap")});
const deps=pool=>({enabled:true,reviewedTestOnly:true,rateLimitPool:pool,reviewerId:actor,
  readPrivateSession:async()=>null,lookupActiveProfile:()=>assert.fail("no issuer before valid session"),
  reviewStore:{getLatest(){},record(){}},checkoutStore:{findOwnedTestReturn(){}},
  stripe:{},webhookSecret:["whsec","SyntheticFixture0123456789"].join("_")});
const send=async(handler,req)=>{
  const out={writeHead(status,headers){this.status=status;this.headers=headers;},
    end(body){this.body=JSON.parse(body);}};
  await handler(req,out);
  return out;
};

test("requires both exact opt-ins and an actual query adapter, never a substitute limiter",async()=>{
  const pool={query:()=>assert.fail("disabled database query")};
  for(const override of [{enabled:false},{reviewedTestOnly:false},{reviewedTestOnly:"true"}]){
    const result=await send(createTiq72PgProtectedStaging({...deps(pool),...override}),browser());
    assert.equal(result.status,503);
    assert.equal(result.headers["Cache-Control"],"private, no-store");
  }
  assert.throws(()=>createTiq72PgProtectedStaging({...deps(),takeRateLimit:()=>true}),
    /exact_private_pg_pool_required/);
});

test("independent workers share both guarded lanes and do not read the issuer after a denial",async()=>{
  let identityReads=0;
  const remaining=new Map([["authenticated_commerce",1],["owner_review",1]]);
  const calls=[];
  // Both worker fixtures point to the same database budget, not to each other.
  const openWorkerPool=()=>({query:async(sql,params)=>{
    calls.push([sql,params]);
    const [lane]=params;
    if(remaining.get(lane)===0) return {rowCount:0,rows:[]};
    remaining.set(lane,0);
    return {rowCount:1,rows:[{allowed:1}]};
  }});
  const workers=Array.from({length:2},()=>createTiq72PgProtectedStaging({...deps(openWorkerPool()),
    readPrivateSession:async()=>{identityReads++;return null;},takeRateLimit:()=>assert.fail("fallback used")}));
  const replies=await Promise.all(workers.map(w=>send(w,browser())));
  assert.deepEqual(replies.map(x=>x.status).sort(),[401,429]);
  assert.equal(identityReads,1);
  const first=await send(workers[0],{...owner(),body:{}});
  assert.equal(first.status,400);
  const refused=await send(workers[1],owner());
  assert.equal(refused.status,429);
  assert.equal(identityReads,1);
  assert.deepEqual(calls.map(([sql,args])=>[sql===TAKE_PREVIEW_RATE_LIMIT,...args.slice(0,2)]),
    [[true,"authenticated_commerce",30],[true,"authenticated_commerce",30],
     [true,"owner_review",8],[true,"owner_review",8]]);
  assert(calls.every(([,args])=>args[2]==="nija_tiq72_upgrade6_isolated_test"&&
    args[3]==="nija_tiq72_upgrade6_isolated_test_user"));
});

test("a missing or unreachable preview schema refuses both requests without falling back",async()=>{
  const handler=createTiq72PgProtectedStaging({...deps({query:async()=>{throw Error("offline");}}),
    readPrivateSession:()=>assert.fail("issuer read on database failure")});
  for(const req of [browser(),owner()]){
    const result=await send(handler,req);
    assert.equal(result.status,429);
    assert.deepEqual(result.body,{error:"rate_limited"});
  }
});
