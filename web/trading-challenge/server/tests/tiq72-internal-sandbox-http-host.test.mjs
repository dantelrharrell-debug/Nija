// Regression tests for isolated internal TEST host, using only inert fixtures.
// These tests never create a Stripe charge, open a database, or issue owner proofs.
import test from 'node:test';
import assert from 'node:assert/strict';
import {once} from 'node:events';
import {
  makeInternalSandboxRateLimiter,
  requireIsolatedSandboxHostScope,
  createTiq72InternalSandboxHttpHost
} from '../tiq72-internal-sandbox-http-host.mjs';

const ORIGIN='https://game.nijaaitrading.com';
const scope=Object.freeze({
  RENDER_SERVICE_ID:'srv-dbqeqgqfngtc73fcphhg',
  TIQ72_ISOLATED_BUILD_SCOPE:'holding-test-only',
  TIQ72_INTERNAL_SANDBOX_ROUTE_REVIEW:'APPROVED_INTERNAL_TEST_ONLY',
  TIQ72_LIVE_PAYMENTS_ENABLED:'false',
  STRIPE_LIVE_MODE:'false',
  NIJA_GAME_REPORTS_ENABLED:'false',
  NIJA_GAME_BROWSER_CHECKOUT_ENABLED:'false',
  TIQ_ALLOWED_ORIGIN:ORIGIN,
  TIQ72_TEST_RETURN_ORIGIN:ORIGIN
});
const fakeDb=()=>({status:'identity_verified_read_only',
  expected_schema_present:true,schema_contract_verified:true,expected_tables_missing:[]});
const fakePrice=async()=>({status:'price_verified_test_mode_read_only',
  stripe_test_price_verified:true});
const fakeAccount=async()=>({status:'sandbox_account_verified_read_only',
  stripe_test_account_verified:true});

test('scope validation fails before provider use for wrong or missing flags',async()=>{
  for(const [name,env] of [
    ['wrong_service',{...scope,RENDER_SERVICE_ID:'srv-production'}],
    ['missing_explicit_review',{...scope,TIQ72_INTERNAL_SANDBOX_ROUTE_REVIEW:''}],
    ['missing_build_scope',{...scope,TIQ72_ISOLATED_BUILD_SCOPE:''}],
    ['browser_checkout_enabled',{...scope,NIJA_GAME_BROWSER_CHECKOUT_ENABLED:'true'}],
    ['reports_enabled',{...scope,NIJA_GAME_REPORTS_ENABLED:'true'}],
    ['live_enabled',{...scope,TIQ72_LIVE_PAYMENTS_ENABLED:'true'}],
    ['stripe_live_enabled',{...scope,STRIPE_LIVE_MODE:'true'}],
    ['wrong_origin',{...scope,TIQ_ALLOWED_ORIGIN:'https://unsafe.example'}]
  ]){
    let calls=0;
    await assert.rejects(()=>createTiq72InternalSandboxHttpHost({
      env,
      databaseProbe:()=>{calls++;return fakeDb();},
      priceProbe:()=>{calls++;return fakePrice();},
      dependenciesFactory:()=>{calls++;throw Error('unexpected_provider_access');}
    }),{name:'TypeError',message:'isolated_sandbox_host_scope_denied'},name);
    assert.equal(calls,0,name);
  }
});

test('missing reviewed schema or validated Stripe TEST price rejects before dependency construction',async()=>{
  let dependencies=0;
  await assert.rejects(()=>createTiq72InternalSandboxHttpHost({
    env:scope,databaseProbe:()=>({...fakeDb(),expected_schema_present:false,
      expected_tables_missing:['tiq72_v515_runs']}),
    priceProbe:()=>{throw Error('price_must_not_be_checked_after_missing_db');},
    dependenciesFactory:()=>{dependencies++;throw Error('no');}
  }),{message:'isolated_sandbox_schema_unavailable'});
  await assert.rejects(()=>createTiq72InternalSandboxHttpHost({
    env:scope,databaseProbe:fakeDb,priceProbe:async()=>({
      status:'blocked',stripe_test_price_verified:false}),
    dependenciesFactory:()=>{dependencies++;throw Error('no');}
  }),{message:'isolated_sandbox_stripe_price_unavailable'});
  await assert.rejects(()=>createTiq72InternalSandboxHttpHost({
    env:scope,databaseProbe:()=>({...fakeDb(),schema_contract_verified:false}),
    priceProbe:()=>{throw Error('price_must_not_be_checked_after_invalid_contract');},
    dependenciesFactory:()=>{dependencies++;throw Error('no');}
  }),{message:'isolated_sandbox_schema_unavailable'});
  assert.equal(dependencies,0);
});

test('internal host serves only health and explicitly permitted TEST routes',async t=>{
  let handled=0,closed=0,constructed=0;
  const host=await createTiq72InternalSandboxHttpHost({
    env:scope,databaseProbe:fakeDb,priceProbe:fakePrice,accountProbe:fakeAccount,
    dependenciesFactory:()=>{
      constructed++;
      return {
        handler:async (_req,res)=>{
          handled++;res.statusCode=401;
          res.setHeader('Content-Type','application/json');
          res.end(JSON.stringify({error:'authentication_required'}));
        },
        close:async()=>{closed++;}
      };
    }
  });
  host.server.listen(0,'127.0.0.1');
  await once(host.server,'listening');
  t.after(async()=>{
    await new Promise((resolve,reject)=>host.server.close(e=>e?reject(e):resolve()));
    await host.close();
    assert.equal(closed,1);
  });
  const base='http://127.0.0.1:'+host.server.address().port;
  const health=await fetch(base+'/healthz');
  assert.equal(health.status,200);
  const state=await health.json();
  assert.equal(state.status,'internal_test_only');
  assert.equal(state.decisions,72);
  assert.equal(state.customer_checkout_available,false);
  assert.equal(state.sandbox_e2e_certified,false);
  assert.equal(state.live_payments_enabled,false);
  assert.equal(health.headers.get('cache-control'),'no-store');
  assert.equal(health.headers.get('x-content-type-options'),'nosniff');

  const unknown=await fetch(base+'/api/tiq72/checkout',{method:'POST'});
  assert.equal(unknown.status,404);
  const wrongMethod=await fetch(base+'/sandbox/checkout');
  assert.equal(wrongMethod.status,405);
  const query=await fetch(base+'/sandbox/checkout?force=true',{method:'POST'});
  assert.equal(query.status,400);
  const badOrigin=await fetch(base+'/sandbox/checkout',{method:'POST',headers:{Origin:'https://evil.invalid'}});
  assert.equal(badOrigin.status,403);
  const denied=await fetch(base+'/sandbox/checkout',{method:'POST',headers:{Origin:ORIGIN}});
  assert.equal(denied.status,401);
  assert.equal((await denied.json()).error,'authentication_required');
  const report=await fetch(base+'/sandbox/report?run_id=unpaid',{headers:{Origin:ORIGIN}});
  assert.equal(report.status,401);
  const webhook=await fetch(base+'/sandbox/stripe/webhook',{method:'POST'});
  assert.equal(webhook.status,401);
  assert.equal(handled,3);
  assert.equal(constructed,1);

  const preflight=await fetch(base+'/sandbox/checkout',{
    method:'OPTIONS',headers:{Origin:ORIGIN}});
  assert.equal(preflight.status,204);
  assert.equal(preflight.headers.get('access-control-allow-origin'),ORIGIN);
  const webhookPreflight=await fetch(base+'/sandbox/stripe/webhook',{
    method:'OPTIONS',headers:{Origin:ORIGIN}});
  assert.equal(webhookPreflight.status,403);
});

test('single-instance internal rate gate denies unknown categories and bursts',async()=>{
  let tick=10000;
  const limit=makeInternalSandboxRateLimiter(()=>tick);
  assert.equal(await limit({},'unsupported'),false);
  for(let i=0;i<30;i++)assert.equal(await limit({},'authenticated_commerce'),true);
  assert.equal(await limit({},'authenticated_commerce'),false);
  tick+=60000;
  assert.equal(await limit({},'authenticated_commerce'),true);
});

test('an active TEST price belonging to another account cannot create routes',async()=>{
  let dependencyCalls=0,accountCalls=0,priceCalls=0;
  await assert.rejects(()=>createTiq72InternalSandboxHttpHost({
    env:scope,databaseProbe:fakeDb,
    priceProbe:async()=>{priceCalls++;return fakePrice();},
    accountProbe:async()=>{accountCalls++;return {
      status:'blocked',reason:'stripe_test_account_mismatch',
      stripe_test_account_verified:false,checkout_available:false};},
    dependenciesFactory:()=>{dependencyCalls++;throw Error('must_not_build_checkout');}
  }),{name:'TypeError',message:'isolated_sandbox_stripe_account_unavailable'});
  assert.equal(priceCalls,1);
  assert.equal(accountCalls,1);
  assert.equal(dependencyCalls,0);
});

test('missing or restricted account verification remains fail-closed',async()=>{
  let dependencies=0;
  for(const accountProbe of [
    async()=>({status:'blocked',reason:'stripe_test_account_key_rejected_or_restricted',
      stripe_test_account_verified:false}),
    async()=>null,
    async()=>({status:'sandbox_account_verified_read_only',
      stripe_test_account_verified:false}),
    async()=>({stripe_test_account_verified:true})
  ]){
    await assert.rejects(()=>createTiq72InternalSandboxHttpHost({
      env:scope,databaseProbe:fakeDb,priceProbe:fakePrice,
      accountProbe,dependenciesFactory:()=>{dependencies++;throw Error('must_not_construct');}
    }),{name:'TypeError',message:'isolated_sandbox_stripe_account_unavailable'});
  }
  assert.equal(dependencies,0);
});

// Rev 136: owner OIDC routes are mounted only when explicitly configured.
const oidcEnv={...scope,TIQ72_TEST_OWNER_SIGNING_KEY_B64URL:Buffer.alloc(32,9).toString('base64url'),
  TIQ72_OIDC_CLIENT_ID:'123456789012-abcdefghijklmnop.apps.googleusercontent.com',
  TIQ72_OIDC_CLIENT_SECRET:'s'.repeat(24),
  TIQ72_OIDC_REDIRECT_URI:'https://nija-tiq72-upgrade6-isolated-test.onrender.com/sandbox/owner/oidc/callback',
  TIQ72_OWNER_GOOGLE_SUB:'108123456789012345678',TIQ72_OWNER_ADULT_ATTESTED:'true'};
const inert={databaseProbe:fakeDb,priceProbe:fakePrice,accountProbe:fakeAccount,
  dependenciesFactory:()=>({handler:async(_q,r)=>{r.statusCode=401;r.end('{}');},close:async()=>{}})};
async function serve(t,opts){
  const host=await createTiq72InternalSandboxHttpHost({...inert,...opts});
  host.server.listen(0,'127.0.0.1');await once(host.server,'listening');
  t.after(()=>new Promise(r=>host.server.close(()=>r())));
  return 'http://127.0.0.1:'+host.server.address().port;
}
test('OIDC callback path is 404 when OIDC settings are absent (fail closed)',async t=>{
  const base=await serve(t,{env:scope});
  assert.equal((await fetch(base+'/sandbox/owner/oidc/callback?code=x&state=y')).status,404);
  assert.equal((await fetch(base+'/sandbox/owner/oidc/start')).status,404);
});
test('partial OIDC settings stop startup',async()=>{
  const {TIQ72_OWNER_GOOGLE_SUB,...partial}=oidcEnv;
  await assert.rejects(()=>createTiq72InternalSandboxHttpHost({...inert,env:partial}),
    {message:'owner_oidc_requirements_not_met'});
});
test('configured OIDC mounts GET start/callback only; callback without state is denied',async t=>{
  const base=await serve(t,{env:oidcEnv,rateLimit:async()=>true});
  const start=await fetch(base+'/sandbox/owner/oidc/start',{redirect:'manual'});
  assert.equal(start.status,302);
  assert.match(start.headers.get('location'),/^https:\/\/accounts\.google\.com\/o\/oauth2\/v2\/auth\?/);
  assert.equal((await fetch(base+'/sandbox/owner/oidc/start?x=1')).status,400);
  assert.equal((await fetch(base+'/sandbox/owner/oidc/callback?code=abcdefgh1&state=nope')).status,403);
  assert.equal((await fetch(base+'/sandbox/owner/oidc/callback',{method:'POST'})).status,404);
});

// Rev 137: redeem route, single-use checkout authorization, CORS and replay at HTTP level.
const ORIGIN_G='https://game.nijaaitrading.com';
async function serveWithHost(t,handler){
  const host=await createTiq72InternalSandboxHttpHost({...inert,env:oidcEnv,rateLimit:async()=>true,
    dependenciesFactory:()=>({handler,close:async()=>{}})});
  host.server.listen(0,'127.0.0.1');await once(host.server,'listening');
  t.after(()=>new Promise(r=>host.server.close(()=>r())));
  return {base:'http://127.0.0.1:'+host.server.address().port,grants:host._grantsForTests};
}
const post=(url,body,headers={})=>fetch(url,{method:'POST',headers:{'Content-Type':'application/json',...headers},body:JSON.stringify(body)});
test('redeem route: exact origin, one key, single use, no token in any URL',async t=>{
  const {base,grants}=await serveWithHost(t,async(_q,r)=>{r.statusCode=200;r.end('{}');});
  const code=grants.issue('google:1');
  assert.equal((await post(base+'/sandbox/owner/grant/redeem',{code})).status,403);                     // no Origin
  assert.equal((await post(base+'/sandbox/owner/grant/redeem',{code},{Origin:'https://evil.example'})).status,403);
  assert.equal((await post(base+'/sandbox/owner/grant/redeem',{code,x:1},{Origin:ORIGIN_G})).status,400);
  assert.equal((await fetch(base+'/sandbox/owner/grant/redeem?code='+code,{method:'POST',headers:{Origin:ORIGIN_G}})).status,400);
  const ok=await post(base+'/sandbox/owner/grant/redeem',{code},{Origin:ORIGIN_G});
  assert.equal(ok.status,200);assert.equal(ok.headers.get('access-control-allow-origin'),ORIGIN_G);
  assert.equal(ok.headers.get('cache-control'),'no-store');
  assert.equal((await post(base+'/sandbox/owner/grant/redeem',{code},{Origin:ORIGIN_G})).status,403); // replay
  assert.equal((await fetch(base+'/sandbox/owner/grant/redeem',{method:'GET'})).status,405);
});
test('checkout: one proof authorises exactly one checkout; replay is 409; unauthenticated is 401',async t=>{
  let reached=0;
  const {base,grants}=await serveWithHost(t,async(_q,r)=>{reached++;r.statusCode=200;r.end('{}');});
  const out=grants.redeem(grants.issue('google:1'));
  const h={Authorization:'Bearer '+out.token,Origin:ORIGIN_G};
  assert.equal((await post(base+'/sandbox/checkout',{},{Origin:ORIGIN_G})).status,401);
  assert.equal((await post(base+'/sandbox/checkout',{},h)).status,200);
  assert.equal((await post(base+'/sandbox/checkout',{},h)).status,409);
  assert.equal(reached,1);
  const parallel=grants.redeem(grants.issue('google:1'));
  const hs={Authorization:'Bearer '+parallel.token,Origin:ORIGIN_G};
  const rs=await Promise.all(Array.from({length:10},()=>post(base+'/sandbox/checkout',{},hs)));
  assert.equal(rs.filter(r=>r.status===200).length,1);
  assert.equal(reached,2);
});
test('without OIDC the redeem route does not exist and checkout is not gated by grants',async t=>{
  const base=await serve(t,{env:scope});
  assert.equal((await post(base+'/sandbox/owner/grant/redeem',{code:'x'},{Origin:ORIGIN_G})).status,404);
});
