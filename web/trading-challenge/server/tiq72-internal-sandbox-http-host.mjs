// NIJA TIQ72 v515: isolated, explicitly authorized sandbox-only HTTP host.
// This is not imported by the current Render holding server. It cannot
// generate adult owner proofs, mutate schemas, or enable live payment routes.
// A trusted independently authenticated adult issuer is required for checkout.
import http from 'node:http';
import {pathToFileURL} from 'node:url';
import {TIQ72_VERSION,TIQ72_DECISIONS} from './tiq72-authoritative-adapter.mjs';
import {createNonRoutedTiq72SandboxDependencies,signingKeyFromBase64Url} from './tiq72-isolated-v515-runtime.mjs';
import {createTiq72OwnerCheckoutGrants} from './tiq72-owner-checkout-grants.mjs';
import {createTiq72OwnerOidcFromEnv,TIQ72_OIDC_START_PATH,TIQ72_OIDC_CALLBACK_PATH} from './tiq72-owner-oidc.mjs';
import {runTiq72IsolatedDatabaseProbe} from './tiq72-isolated-db-runtime-probe.mjs';
import {inspectTiq72StripeTestPrice} from './tiq72-stripe-test-readonly-preflight.mjs';
import {inspectTiq72StripeTestAccount} from './tiq72-stripe-test-account-preflight.mjs';

const SERVICE_ID='srv-dbqeqgqfngtc73fcphhg';
const ORIGIN='https://game.nijaaitrading.com';
const allowed=new Map([
  ['/sandbox/checkout','POST'],
  ['/sandbox/report','GET'],
  ['/sandbox/stripe/webhook','POST']
]);
const response=(res,status,data)=>{
  res.writeHead(status,{'Content-Type':'application/json; charset=utf-8'});
  res.end(JSON.stringify(data));
};

// An intentionally conservative *single-instance* limit for isolated internal
// sandbox rehearsals only. Replace with durable/shared abuse controls before any
// customer-facing launch. Every unknown category is rejected.
export function makeInternalSandboxRateLimiter(now=Date.now) {
  const limits={stripe_webhook:120,authenticated_commerce:30};
  const windows=new Map();
  return async (_req,category)=>{
    const max=limits[category];
    if(!max)return false;
    const time=now();
    if(!Number.isSafeInteger(time)||time<0)return false;
    const existing=windows.get(category);
    if(!existing||time-existing.from>=60000) {
      windows.set(category,{from:time,count:1});return true;
    }
    if(time<existing.from||existing.count>=max)return false;
    existing.count++;
    return true;
  };
}

export function requireIsolatedSandboxHostScope(env) {
  if(!env||env.RENDER_SERVICE_ID!==SERVICE_ID ||
     env.TIQ72_ISOLATED_BUILD_SCOPE!=='holding-test-only' ||
     env.TIQ72_INTERNAL_SANDBOX_ROUTE_REVIEW!=='APPROVED_INTERNAL_TEST_ONLY' ||
     env.TIQ72_LIVE_PAYMENTS_ENABLED!=='false' ||
     env.STRIPE_LIVE_MODE!=='false' ||
     env.NIJA_GAME_REPORTS_ENABLED!=='false' ||
     env.NIJA_GAME_BROWSER_CHECKOUT_ENABLED!=='false' ||
     env.TIQ_ALLOWED_ORIGIN!==ORIGIN ||
     env.TIQ72_TEST_RETURN_ORIGIN!==ORIGIN)
    throw new TypeError('isolated_sandbox_host_scope_denied');
}

export async function createTiq72InternalSandboxHttpHost({
  env=process.env,
  databaseProbe=runTiq72IsolatedDatabaseProbe,
  priceProbe=inspectTiq72StripeTestPrice,
  accountProbe=inspectTiq72StripeTestAccount,
  dependenciesFactory=createNonRoutedTiq72SandboxDependencies,
  oidcFactory=createTiq72OwnerOidcFromEnv,
  rateLimit=makeInternalSandboxRateLimiter()
}={}) {
  // Never access provider services unless the dedicated internal test-only
  // deployment has first been explicitly authorized by its operator.
  requireIsolatedSandboxHostScope(env);
  const db=databaseProbe(env);
  if(db?.status!=='identity_verified_read_only' ||
     db.expected_schema_present!==true ||
     db.schema_contract_verified!==true ||
     !Array.isArray(db.expected_tables_missing) ||
     db.expected_tables_missing.length!==0)
    throw new TypeError('isolated_sandbox_schema_unavailable');
  const price=await priceProbe(env);
  if(price?.status!=='price_verified_test_mode_read_only' ||
     price.stripe_test_price_verified!==true)
    throw new TypeError('isolated_sandbox_stripe_price_unavailable');
  // This TEST Price can exist under a *different* Stripe account from
  // the intended NIJA sandbox webhook. Only the independently verified
  // connected account may mount even internal payment rehearsal routes.
  // A passing Price GET by itself is never adequate.
  const account=await accountProbe(env);
  if(account?.status!=='sandbox_account_verified_read_only' ||
     account.stripe_test_account_verified!==true)
    throw new TypeError('isolated_sandbox_stripe_account_unavailable');
  const dependencies=dependenciesFactory({env,rateLimit});
  if(typeof dependencies?.handler!=='function' ||
     typeof dependencies?.close!=='function')
    throw new TypeError('isolated_sandbox_dependencies_unavailable');

  // Owner sign-in (Google OIDC). Returns null (routes stay unmounted, 404) unless every
  // TIQ72_OIDC_* setting is present; a partial or invalid setting stops startup (fail closed).
  const signingKeyFor=()=>signingKeyFromBase64Url(env.TIQ72_TEST_OWNER_SIGNING_KEY_B64URL);
  const grants=createTiq72OwnerCheckoutGrants({signingKeyFor});
  const oidc=oidcFactory(env,{signingKeyFor,rateLimit,grants});
  const REDEEM_PATH='/sandbox/owner/grant/redeem';
  async function redeemGrant(req,res){
    if(!await rateLimit(req,'authenticated_commerce'))return response(res,429,{error:'rate_limited'});
    const chunks=[];let size=0;
    for await(const c of req){size+=c.length;if(size>512)return response(res,413,{error:'payload_too_large'});chunks.push(c);}
    let body;try{body=JSON.parse(Buffer.concat(chunks).toString('utf8'));}catch{return response(res,400,{error:'invalid_request'});}
    const keys=body&&typeof body==='object'?Object.keys(body):[];
    if(keys.length!==1||keys[0]!=='code')return response(res,400,{error:'invalid_request'});
    const out=grants.redeem(body.code);
    if(!out)return response(res,403,{error:'grant_invalid'});
    return response(res,200,out);
  }
  const server=http.createServer((req,res)=>{
    res.setHeader('Cache-Control','no-store');
    res.setHeader('X-Content-Type-Options','nosniff');
    res.setHeader('Referrer-Policy','no-referrer');
    let path, query;
    try{
      const parsed=new URL(req.url,'https://internal.invalid');
      path=parsed.pathname;query=parsed.search;
    }catch{
      return response(res,400,{error:'invalid_request'});
    }
    if(req.headers.origin===ORIGIN) {
      res.setHeader('Access-Control-Allow-Origin',ORIGIN);
      res.setHeader('Vary','Origin');
    }
    if(path==='/healthz'&&req.method==='GET')
      return response(res,200,{status:'internal_test_only',version:TIQ72_VERSION,
        decisions:TIQ72_DECISIONS,customer_checkout_available:false,
        sandbox_e2e_certified:false,live_payments_enabled:false});
    if(req.method==='OPTIONS') {
      const isRedeem=Boolean(oidc)&&path===REDEEM_PATH;
      if(req.headers.origin!==ORIGIN||(!allowed.has(path)&&!isRedeem)||path==='/sandbox/stripe/webhook')
        return response(res,403,{error:'origin_not_allowed'});
      res.setHeader('Access-Control-Allow-Methods',(isRedeem?'POST':allowed.get(path))+', OPTIONS');
      res.setHeader('Access-Control-Allow-Headers','Authorization, Content-Type, X-CSRF-Token');
      res.setHeader('Access-Control-Max-Age','300');
      res.statusCode=204;return res.end();
    }
    if(oidc&&req.method==='GET'&&(path===TIQ72_OIDC_START_PATH||path===TIQ72_OIDC_CALLBACK_PATH)){
      if(path===TIQ72_OIDC_START_PATH&&query)return response(res,400,{error:'unexpected_query'});
      return void Promise.resolve()
        .then(()=>path===TIQ72_OIDC_START_PATH?oidc.start(req,res):oidc.callback(req,res,query))
        .catch(()=>{if(!res.headersSent)return response(res,503,{error:'internal_test_unavailable'});
          if(!res.writableEnded)res.destroy();});
    }
    if(oidc&&path===REDEEM_PATH){
      if(req.method!=='POST')return response(res,405,{error:'method_not_allowed'});
      if(req.headers.origin!==ORIGIN)return response(res,403,{error:'origin_not_allowed'});
      if(query)return response(res,400,{error:'unexpected_query'});
      return void redeemGrant(req,res).catch(()=>{if(!res.headersSent)return response(res,503,{error:'internal_test_unavailable'});});
    }
    if(!allowed.has(path))return response(res,404,{error:'not_found'});
    if(req.method!==allowed.get(path))
      return response(res,405,{error:'method_not_allowed'});
    if(path!=='/sandbox/report'&&query)
      return response(res,400,{error:'unexpected_query'});
    // All browser-supplied identities must still pass the signed owner-proof
    // adapter; the host never exposes a token-issuing endpoint.
    if(req.headers.origin && req.headers.origin!==ORIGIN)
      return response(res,403,{error:'origin_not_allowed'});
    // Rev 137: when owner sign-in is mounted, each signed proof authorises exactly ONE checkout.
    if(oidc&&path==='/sandbox/checkout'){
      const decision=grants.consumeCheckoutAuthorization(req.headers.authorization);
      if(decision==='replayed')return response(res,409,{error:'authorization_already_used'});
      if(decision!=='ok')return response(res,401,{error:'owner_authorization_required'});
    }
    void Promise.resolve().then(()=>dependencies.handler(req,res)).catch(()=>{
      if(!res.headersSent)return response(res,503,{error:'internal_test_unavailable'});
      if(!res.writableEnded)res.destroy();
    });
  });
  server.requestTimeout=12000;
  server.headersTimeout=10000;
  server.maxHeadersCount=32;
  return {server,close:()=>dependencies.close(),_grantsForTests:grants};
}

// Not Render's startup command. Deliberately independent of the holding server.
// Starting this file requires configured keys, reviewed storage, verified TEST
// price and explicit operator-scope authorization, otherwise it exits closed.
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){
  createTiq72InternalSandboxHttpHost().then(({server})=>{
    const port=Number(process.env.PORT||10000);
    if(!Number.isSafeInteger(port)||port<1||port>65535)
      throw new TypeError('invalid_sandbox_port');
    server.listen(port,'0.0.0.0');
  }).catch(()=>{
    console.error('TIQ72_INTERNAL_TEST_HTTP blocked: release_requirements_unverified');
    process.exitCode=2;
  });
}
