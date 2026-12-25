// Rev 136: adversarial tests for the isolated TEST owner OIDC callback. Offline only:
// RSA keys are generated in-process; Google token/JWKS endpoints are fakes.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash,generateKeyPairSync,createSign} from 'node:crypto';
import {
  createTiq72OwnerOidc,createTiq72OwnerOidcFromEnv,verifyGoogleIdToken,
  TIQ72_OIDC_REDIRECT_URI,TIQ72_OIDC_CALLBACK_PATH,TIQ72_OIDC_START_PATH
} from '../tiq72-owner-oidc.mjs';
import {verifyTiq72OwnerProof} from '../tiq72-signed-owner-proof.mjs';

const CLIENT='123456789012-abcdefghijklmnop.apps.googleusercontent.com';
const OWNER='108123456789012345678';
import {createTiq72OwnerCheckoutGrants} from '../tiq72-owner-checkout-grants.mjs';
const KEY=Buffer.alloc(32,7);
const ORIGIN='https://game.nijaaitrading.com';
const NOW=1_800_000_000_000;
const {privateKey,publicKey}=generateKeyPairSync('rsa',{modulusLength:2048});
const other=generateKeyPairSync('rsa',{modulusLength:2048});
const jwkOf=(pub,kid)=>({...pub.export({format:'jwk'}),kid,use:'sig',alg:'RS256'});
const b64=o=>Buffer.from(JSON.stringify(o)).toString('base64url');
function jwt(claims,{kid='k1',alg='RS256',key=privateKey,header={}}={}){
  const h=b64({alg,kid,typ:'JWT',...header}),p=b64(claims);
  const sig=alg==='none'?'':createSign('RSA-SHA256').update(h+'.'+p).sign(key).toString('base64url');
  return h+'.'+p+'.'+sig;
}
const goodClaims=nonce=>({iss:'https://accounts.google.com',aud:CLIENT,azp:CLIENT,sub:OWNER,
  nonce,iat:Math.floor(NOW/1000)-5,exp:Math.floor(NOW/1000)+3000});

function fixture({claimsFor=goodClaims,tokenStatus=200,jwtOpts={},mutateToken=t=>t}={}){
  const calls=[];let lastNonce;
  const request=async(url,init={})=>{
    calls.push({url:String(url),init});
    if(String(url).includes('/token')){
      const params=new URLSearchParams(init.body);
      calls.at(-1).params=params;
      if(tokenStatus!==200)return {status:tokenStatus,headers:new Headers(),json:async()=>({})};
      return {status:200,headers:new Headers({'content-type':'application/json'}),
        json:async()=>({token_type:'Bearer',id_token:mutateToken(jwt(claimsFor(lastNonce),jwtOpts))})};
    }
    throw new Error('unexpected network '+url);
  };
  const getJwks=async()=>[jwkOf(publicKey,'k1')];
  const grants=mkGrants();
  const oidc=createTiq72OwnerOidc({clientId:CLIENT,clientSecret:'x'.repeat(24),ownerSubject:OWNER,
    ownerAdultAttested:true,signingKey:KEY,grants,trustedOrigin:ORIGIN,rateLimit:async()=>true,request,getJwks,
    now:()=>NOW});
  return {oidc,grants,calls,setNonce:n=>{lastNonce=n;}};
}
function mkGrants(){return createTiq72OwnerCheckoutGrants({signingKeyFor:()=>KEY,now:()=>NOW});}
const mkRes=()=>{const r={headers:{},status:0,body:'',writeHead(s,h){r.status=s;Object.assign(r.headers,h);},
  end(b){r.body=b||'';}};return r;};
async function begin(fx){
  const res=mkRes();await fx.oidc.start({headers:{}},res);
  const loc=new URL(res.headers.Location);
  const cookie=/__Host-tiq72_oidc=([^;]+)/.exec(res.headers['Set-Cookie'])[1];
  fx.setNonce(loc.searchParams.get('nonce'));
  return {res,loc,cookie,state:loc.searchParams.get('state')};
}
async function cb(fx,{state,cookie,extra='',code='4/0AabcdefGHIJ'}){
  const res=mkRes();
  await fx.oidc.callback({headers:cookie?{cookie:'__Host-tiq72_oidc='+cookie}:{}},res,
    '?code='+code+'&state='+state+extra);
  return res;
}

test('start sends exact redirect_uri, S256 PKCE, state, nonce and sets a __Host- binding cookie',async()=>{
  const fx=fixture();const {res,loc}=await begin(fx);
  assert.equal(res.status,302);
  assert.equal(loc.origin+loc.pathname,'https://accounts.google.com/o/oauth2/v2/auth');
  assert.equal(loc.searchParams.get('redirect_uri'),TIQ72_OIDC_REDIRECT_URI);
  assert.equal(TIQ72_OIDC_REDIRECT_URI,'https://nija-tiq72-upgrade6-isolated-test.onrender.com/sandbox/owner/oidc/callback');
  assert.equal(loc.searchParams.get('code_challenge_method'),'S256');
  assert.equal(loc.searchParams.get('scope'),'openid');
  assert.ok(loc.searchParams.get('state').length>=43&&loc.searchParams.get('nonce').length>=43);
  assert.match(res.headers['Set-Cookie'],/HttpOnly; Secure; SameSite=Lax; Path=\/; Max-Age=300/);
});

test('happy path verifies everything and issues a short-lived signed owner grant in the fragment',async()=>{
  const fx=fixture();const b=await begin(fx);
  const res=await cb(fx,b);
  assert.equal(res.status,303);
  const loc=new URL(res.headers.Location);
  assert.equal(loc.origin,ORIGIN);
  const frag=new URLSearchParams(loc.hash.slice(1));
  assert.ok(/^[A-Za-z0-9_-]{43}$/.test(frag.get('g')));           // opaque code only, never a signed proof
  assert.equal(frag.get('grant'),null);assert.equal(frag.get('csrf'),null);
  const redeemed=fx.grants.redeem(frag.get('g'));
  const claims=verifyTiq72OwnerProof(redeemed.token,KEY,{nowSec:Math.floor(NOW/1000)});
  assert.equal(claims.ownerId,'google:'+OWNER);
  assert.equal(claims.csrfToken,redeemed.csrf);
  assert.equal(loc.search,'');
  // PKCE verifier sent to the token endpoint matches the challenge
  const params=fx.calls.at(-1).params;
  assert.equal(createHash('sha256').update(params.get('code_verifier')).digest('base64url'),
    b.loc.searchParams.get('code_challenge'));
  assert.equal(params.get('redirect_uri'),TIQ72_OIDC_REDIRECT_URI);
  assert.match(res.headers['Set-Cookie'],/Max-Age=0/);
  assert.equal(verifyTiq72OwnerProof(redeemed.token,KEY,{nowSec:Math.floor(NOW/1000)+121}),null);
});

test('the Google approval deadline must propagate: proof never outlives the id_token exp',async()=>{
  const soon=Math.floor(NOW/1000)+40;
  const fx=fixture({claimsFor:n=>({...goodClaims(n),exp:soon})});const b=await begin(fx);
  const res=await cb(fx,b);assert.equal(res.status,303);
  const redeemed=fx.grants.redeem(new URLSearchParams(new URL(res.headers.Location).hash.slice(1)).get('g'));
  assert.equal(redeemed.expires_in,40);
  assert.ok(verifyTiq72OwnerProof(redeemed.token,KEY,{nowSec:soon-1}));
  assert.equal(verifyTiq72OwnerProof(redeemed.token,KEY,{nowSec:soon}),null);
});

test('state is single use: replay is denied',async()=>{
  const fx=fixture();const b=await begin(fx);
  assert.equal((await cb(fx,b)).status,303);
  assert.equal((await cb(fx,b)).status,403);
});

test('unknown, expired, malformed, missing state is denied and no token request is made',async()=>{
  const fx=fixture();const b=await begin(fx);
  for(const state of ['A'.repeat(43),'bad state!','','x'.repeat(200)])
    assert.equal((await cb(fx,{...b,state})).status,403);
  assert.equal(fx.calls.length,0);
  let t=NOW;
  const oidc=createTiq72OwnerOidc({clientId:CLIENT,clientSecret:'x'.repeat(24),ownerSubject:OWNER,
    ownerAdultAttested:true,signingKey:KEY,grants:mkGrants(),trustedOrigin:ORIGIN,rateLimit:async()=>true,
    request:async()=>{throw new Error('no network');},getJwks:async()=>[],now:()=>t});
  const res=mkRes();await oidc.start({headers:{}},res);
  const loc=new URL(res.headers.Location);
  const cookie=/__Host-tiq72_oidc=([^;]+)/.exec(res.headers['Set-Cookie'])[1];
  t+=5*60*1000+1;
  const r2=mkRes();
  await oidc.callback({headers:{cookie:'__Host-tiq72_oidc='+cookie}},r2,'?code=4/0Aabcdefgh&state='+loc.searchParams.get('state'));
  assert.equal(r2.status,403);
});

test('browser binding: missing, wrong or duplicated cookie is denied (login CSRF)',async()=>{
  for(const mut of [()=>undefined,()=>'Z'.repeat(43)]){
    const fx=fixture();const b=await begin(fx);
    assert.equal((await cb(fx,{...b,cookie:mut()})).status,403);
    assert.equal(fx.calls.length,0);
  }
});

test('unexpected, duplicate or error parameters are denied',async()=>{
  for(const extra of ['&evil=1','&code=4/0Aother&x=1','&error=access_denied','&state=dup']){
    const fx=fixture();const b=await begin(fx);
    assert.equal((await cb(fx,{...b,extra})).status,403,extra);
  }
  for(const code of ['a','x'.repeat(3000)]){
    const fx=fixture();const b=await begin(fx);
    assert.equal((await cb(fx,{...b,code})).status,403);
  }
});

const denyCases={
  alg_none:{jwtOpts:{alg:'none'}},
  alg_hs256_key_confusion:{jwtOpts:{alg:'HS256'}},
  wrong_signing_key:{jwtOpts:{key:other.privateKey}},
  unknown_kid:{jwtOpts:{kid:'nope'}},
  jku_header:{jwtOpts:{header:{jku:'https://evil.example/jwks'}}},
  embedded_jwk:{jwtOpts:{header:{jwk:{}}}},
  wrong_issuer:{claimsFor:n=>({...goodClaims(n),iss:'https://evil.example'})},
  wrong_audience:{claimsFor:n=>({...goodClaims(n),aud:'999999999999-zzzzzzzzzzzzzzzz.apps.googleusercontent.com'})},
  audience_array:{claimsFor:n=>({...goodClaims(n),aud:[CLIENT]})},
  wrong_azp:{claimsFor:n=>({...goodClaims(n),azp:'other'})},
  expired:{claimsFor:n=>({...goodClaims(n),exp:Math.floor(NOW/1000)-120})},
  stale_iat:{claimsFor:n=>({...goodClaims(n),iat:Math.floor(NOW/1000)-3600})},
  future_iat:{claimsFor:n=>({...goodClaims(n),iat:Math.floor(NOW/1000)+3600})},
  wrong_nonce:{claimsFor:()=>goodClaims('N'.repeat(43))},
  missing_nonce:{claimsFor:n=>{const c=goodClaims(n);delete c.nonce;return c;}},
  non_owner_subject:{claimsFor:n=>({...goodClaims(n),sub:'100000000000000000001'})},
  missing_subject:{claimsFor:n=>{const c=goodClaims(n);delete c.sub;return c;}},
  email_only_no_sub:{claimsFor:n=>({...goodClaims(n),sub:'owner@example.com'})},
  token_endpoint_error:{tokenStatus:400},
  tampered_payload:{mutateToken:t=>{const [h,p,s]=t.split('.');
    const c=JSON.parse(Buffer.from(p,'base64url'));c.sub='100000000000000000001';
    return h+'.'+Buffer.from(JSON.stringify(c)).toString('base64url')+'.'+s;}}
};
for(const [name,opts] of Object.entries(denyCases)){
  test('denied, no grant: '+name,async()=>{
    const fx=fixture(opts);const b=await begin(fx);
    const res=await cb(fx,b);
    assert.equal(res.status,403);
    assert.ok(!('Location' in res.headers));
    assert.ok(!/grant/.test(res.body));
  });
}

test('verifyGoogleIdToken accepts a well-formed token and returns claims',async()=>{
  const claims=await verifyGoogleIdToken(jwt(goodClaims('n'.repeat(43))),{clientId:CLIENT,
    nonce:'n'.repeat(43),nowSec:Math.floor(NOW/1000),getJwks:async()=>[jwkOf(publicKey,'k1')]});
  assert.equal(claims.sub,OWNER);
});

test('configuration is fail closed: wrong redirect, missing owner attestation, bad client id, weak secret',()=>{
  const base={clientId:CLIENT,clientSecret:'x'.repeat(24),ownerSubject:OWNER,ownerAdultAttested:true,
    signingKey:KEY,grants:mkGrants(),trustedOrigin:ORIGIN,rateLimit:async()=>true};
  assert.doesNotThrow(()=>createTiq72OwnerOidc(base));
  for(const bad of [{redirectUri:'https://evil.example/sandbox/owner/oidc/callback'},
    {redirectUri:TIQ72_OIDC_REDIRECT_URI+'/'},{ownerAdultAttested:false},{ownerAdultAttested:undefined},
    {clientId:'abc'},{clientSecret:'short'},{ownerSubject:'owner@example.com'},{signingKey:Buffer.alloc(8)},
    {trustedOrigin:'https://evil.example'},{rateLimit:undefined}])
    assert.throws(()=>createTiq72OwnerOidc({...base,...bad}),/owner_oidc_requirements_not_met/);
});

test('env factory: unset mounts nothing, partial or wrong service throws, complete builds',()=>{
  const sf=()=>KEY,rl=async()=>true;
  assert.equal(createTiq72OwnerOidcFromEnv({RENDER_SERVICE_ID:'srv-dbqeqgqfngtc73fcphhg'},{signingKeyFor:sf,rateLimit:rl,grants:mkGrants()}),null);
  const full={RENDER_SERVICE_ID:'srv-dbqeqgqfngtc73fcphhg',TIQ72_OIDC_CLIENT_ID:CLIENT,
    TIQ72_OIDC_CLIENT_SECRET:'x'.repeat(24),TIQ72_OIDC_REDIRECT_URI,TIQ72_OWNER_GOOGLE_SUB:OWNER,
    TIQ72_OWNER_ADULT_ATTESTED:'true'};
  assert.ok(createTiq72OwnerOidcFromEnv(full,{signingKeyFor:sf,rateLimit:rl,grants:mkGrants()}));
  const {TIQ72_OWNER_GOOGLE_SUB,...partial}=full;
  assert.throws(()=>createTiq72OwnerOidcFromEnv(partial,{signingKeyFor:sf,rateLimit:rl,grants:mkGrants()}));
  assert.throws(()=>createTiq72OwnerOidcFromEnv({...full,RENDER_SERVICE_ID:'srv-other'},{signingKeyFor:sf,rateLimit:rl,grants:mkGrants()}));
  assert.throws(()=>createTiq72OwnerOidcFromEnv({...full,TIQ72_OWNER_ADULT_ATTESTED:'yes'},{signingKeyFor:sf,rateLimit:rl,grants:mkGrants()}));
});

test('rate limit denial blocks start and callback before any state or network use',async()=>{
  const oidc=createTiq72OwnerOidc({clientId:CLIENT,clientSecret:'x'.repeat(24),ownerSubject:OWNER,
    ownerAdultAttested:true,signingKey:KEY,grants:mkGrants(),trustedOrigin:ORIGIN,rateLimit:async()=>false,
    request:async()=>{throw new Error('net');},getJwks:async()=>[],now:()=>NOW});
  const a=mkRes();await oidc.start({headers:{}},a);assert.equal(a.status,429);
  const b=mkRes();await oidc.callback({headers:{}},b,'?code=x&state=y');assert.equal(b.status,429);
  assert.equal(oidc.pendingCount(),0);
});
