// TIQ72 isolated TEST-only owner sign-in via Google OpenID Connect (authorization
// code + PKCE). This module is a factory, not a server. It is mounted only by the
// isolated sandbox host, only when every TIQ72_OIDC_* setting is present, and it
// never runs against live payments. It never prints or returns credentials.
//
// Flow: GET /sandbox/owner/oidc/start  -> 302 to Google (state, nonce, S256 PKCE,
//       browser-binding cookie); GET /sandbox/owner/oidc/callback -> verifies the
//       one-time state and browser binding, exchanges the code, verifies the ID
//       token (RS256 signature against Google's JWKS, issuer, audience, expiry,
//       freshness, nonce) and the allow-listed owner subject, then issues a
//       short-lived signed owner proof (the "checkout grant") to the trusted origin.
//
// Fail-closed: any parse, state, binding, network, signature or claim problem
// yields a generic error and no grant. No identity claim is accepted from the browser.
import {createHash, createPublicKey, randomBytes, timingSafeEqual, verify as cryptoVerify} from 'node:crypto';
import {createTiq72OwnerProof} from './tiq72-signed-owner-proof.mjs';

export const TIQ72_OIDC_START_PATH='/sandbox/owner/oidc/start';
export const TIQ72_OIDC_CALLBACK_PATH='/sandbox/owner/oidc/callback';
export const TIQ72_OIDC_REDIRECT_URI=
  'https://nija-tiq72-upgrade6-isolated-test.onrender.com'+TIQ72_OIDC_CALLBACK_PATH;
export const TIQ72_OIDC_GRANT_RETURN_PATH='/owner-checkout';

const SERVICE_ID='srv-dbqeqgqfngtc73fcphhg';
const AUTH_ENDPOINT='https://accounts.google.com/o/oauth2/v2/auth';
const TOKEN_ENDPOINT='https://oauth2.googleapis.com/token';
const JWKS_ENDPOINT='https://www.googleapis.com/oauth2/v3/certs';
const ISSUERS=new Set(['https://accounts.google.com','accounts.google.com']);
const CLIENT_ID=/^[0-9]{6,20}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com$/;
const SUBJECT=/^[0-9]{5,40}$/;
const B64URL=/^[A-Za-z0-9_-]+$/;
const STATE_TTL_MS=5*60*1000;
const MAX_PENDING=256;
const MAX_TOKEN_BYTES=8192;
const CALLBACK_KEYS=new Set(['code','state','scope','authuser','prompt','hd','error','error_description']);

const sha256=v=>createHash('sha256').update(v).digest();
function constantEqual(a,b){
  if(typeof a!=='string'||typeof b!=='string')return false;
  return timingSafeEqual(sha256(a),sha256(b));
}
const respond=(res,status,body,headers={})=>{
  res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store',
    'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',...headers});
  res.end(JSON.stringify(body));
};
const denied=res=>respond(res,403,{error:'owner_sign_in_denied'},
  {'Set-Cookie':clearCookieValue()});
const COOKIE='__Host-tiq72_oidc';
const cookieValue=value=>`${COOKIE}=${value}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=${STATE_TTL_MS/1000}`;
function clearCookieValue(){return `${COOKIE}=; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=0`;}
function readCookie(req){
  const raw=req.headers?.cookie;
  if(typeof raw!=='string'||raw.length>2048)return null;
  const found=raw.split(';').map(p=>p.trim()).filter(p=>p.startsWith(COOKIE+'='));
  if(found.length!==1)return null;
  const v=found[0].slice(COOKIE.length+1);
  return B64URL.test(v)&&v.length>=43&&v.length<=64?v:null;
}

/** Verify a Google ID token. Returns the claims, or throws Error('id_token_invalid:<reason>'). */
export async function verifyGoogleIdToken(idToken,{clientId,nonce,nowSec,getJwks}){
  const fail=r=>{throw new Error('id_token_invalid:'+r);};
  if(typeof idToken!=='string'||idToken.length>MAX_TOKEN_BYTES)fail('format');
  const parts=idToken.split('.');
  if(parts.length!==3||!parts.every(p=>B64URL.test(p)))fail('format');
  let header,claims;
  try{
    header=JSON.parse(Buffer.from(parts[0],'base64url').toString('utf8'));
    claims=JSON.parse(Buffer.from(parts[1],'base64url').toString('utf8'));
  }catch{fail('format');}
  if(!header||typeof header!=='object'||header.alg!=='RS256'||typeof header.kid!=='string'||
     header.kid.length<1||header.kid.length>128||header.crit!==undefined||header.jku!==undefined||
     header.x5u!==undefined||header.jwk!==undefined)fail('header');
  const jwk=(await getJwks(header.kid))?.find?.(k=>k&&k.kid===header.kid&&k.kty==='RSA'&&
    (k.alg===undefined||k.alg==='RS256')&&(k.use===undefined||k.use==='sig'));
  if(!jwk)fail('unknown_key');
  let ok=false;
  try{
    ok=cryptoVerify('RSA-SHA256',Buffer.from(parts[0]+'.'+parts[1],'ascii'),
      createPublicKey({key:jwk,format:'jwk'}),Buffer.from(parts[2],'base64url'));
  }catch{fail('signature');}
  if(!ok)fail('signature');
  if(!claims||typeof claims!=='object'||Array.isArray(claims))fail('claims');
  if(typeof claims.iss!=='string'||!ISSUERS.has(claims.iss))fail('issuer');
  if(typeof claims.aud!=='string'||!constantEqual(claims.aud,clientId))fail('audience');
  if(claims.azp!==undefined&&!(typeof claims.azp==='string'&&constantEqual(claims.azp,clientId)))fail('audience');
  if(!Number.isSafeInteger(claims.exp)||claims.exp<=nowSec-30)fail('expired');
  if(!Number.isSafeInteger(claims.iat)||claims.iat>nowSec+60||nowSec-claims.iat>10*60)fail('freshness');
  if(typeof claims.nonce!=='string'||!constantEqual(claims.nonce,nonce))fail('nonce');
  if(typeof claims.sub!=='string'||!SUBJECT.test(claims.sub))fail('subject');
  return claims;
}

/** JWKS cache honouring Cache-Control max-age (bounded) with at most one forced refresh per 60 s. */
export function createGoogleJwksProvider({request=fetch,now=Date.now}={}){
  let keys=null,expires=0,lastForced=0;
  async function load(){
    const r=await request(JWKS_ENDPOINT,{method:'GET',headers:{Accept:'application/json'},
      redirect:'error',cache:'no-store',signal:AbortSignal.timeout(4000)});
    if(r.status!==200)throw new Error('jwks_unavailable');
    const body=await r.json();
    if(!body||!Array.isArray(body.keys)||body.keys.length>20)throw new Error('jwks_unavailable');
    const m=/max-age=(\d{1,7})/.exec(r.headers?.get?.('cache-control')||'');
    const ttl=Math.min(Math.max(m?Number(m[1]):300,60),6*3600)*1000;
    keys=body.keys;expires=now()+ttl;
  }
  return async kid=>{
    if(!keys||now()>=expires)await load();
    if(!keys.some(k=>k?.kid===kid)&&now()-lastForced>=60000){lastForced=now();await load();}
    return keys;
  };
}

export function createTiq72OwnerOidc({
  clientId,clientSecret,redirectUri=TIQ72_OIDC_REDIRECT_URI,ownerSubject,ownerAdultAttested,
  signingKey,trustedOrigin,rateLimit,request=fetch,getJwks,now=Date.now,random=randomBytes,grants
}={}){
  if(typeof clientId!=='string'||!CLIENT_ID.test(clientId)||typeof clientSecret!=='string'||
     clientSecret.length<16||clientSecret.length>256||redirectUri!==TIQ72_OIDC_REDIRECT_URI||
     typeof ownerSubject!=='string'||!SUBJECT.test(ownerSubject)||ownerAdultAttested!==true||
     !Buffer.isBuffer(signingKey)||signingKey.length<32||signingKey.length>128||trustedOrigin!=='https://game.nijaaitrading.com'||
     typeof rateLimit!=='function'||typeof request!=='function'||
     typeof grants?.issue!=='function')
    throw new TypeError('owner_oidc_requirements_not_met');
  const jwks=getJwks||createGoogleJwksProvider({request,now});
  const pending=new Map(); // state -> {nonce,verifier,binding,expires}
  const prune=()=>{const t=now();for(const[k,v]of pending)if(v.expires<=t)pending.delete(k);};

  async function start(req,res){
    if(!await rateLimit(req,'authenticated_commerce'))return respond(res,429,{error:'rate_limited'});
    prune();
    if(pending.size>=MAX_PENDING)return respond(res,429,{error:'rate_limited'});
    const state=random(32).toString('base64url'),nonce=random(32).toString('base64url');
    const verifier=random(48).toString('base64url'),binding=random(32).toString('base64url');
    pending.set(state,{nonce,verifier,binding:sha256(binding).toString('hex'),expires:now()+STATE_TTL_MS});
    const url=new URL(AUTH_ENDPOINT);
    for(const[k,v]of Object.entries({client_id:clientId,redirect_uri:redirectUri,response_type:'code',
      scope:'openid',state,nonce,code_challenge:createHash('sha256').update(verifier).digest('base64url'),
      code_challenge_method:'S256',prompt:'select_account'}))url.searchParams.set(k,v);
    res.writeHead(302,{Location:url.href,'Set-Cookie':cookieValue(binding),'Cache-Control':'no-store',
      'Referrer-Policy':'no-referrer'});
    res.end();
  }

  async function callback(req,res,search){
    try{
      if(!await rateLimit(req,'authenticated_commerce'))return respond(res,429,{error:'rate_limited'});
      const params=new URLSearchParams(search);
      const seen=new Set();
      for(const k of params.keys()){
        if(seen.has(k)||!CALLBACK_KEYS.has(k))return denied(res);
        seen.add(k);
      }
      const state=params.get('state');
      if(typeof state!=='string'||!B64URL.test(state)||state.length>64)return denied(res);
      // Single use: consume before any other decision so a failed attempt cannot be replayed.
      const entry=pending.get(state);pending.delete(state);prune();
      if(!entry||entry.expires<=now())return denied(res);
      const cookie=readCookie(req);
      if(!cookie||!constantEqual(sha256(cookie).toString('hex'),entry.binding))return denied(res);
      if(params.get('error')!==null)return denied(res);
      const code=params.get('code');
      if(typeof code!=='string'||code.length<8||code.length>2048||/[^\x21-\x7e]/.test(code))return denied(res);
      const body=new URLSearchParams({code,client_id:clientId,client_secret:clientSecret,
        redirect_uri:redirectUri,grant_type:'authorization_code',code_verifier:entry.verifier});
      const token=await request(TOKEN_ENDPOINT,{method:'POST',
        headers:{'Content-Type':'application/x-www-form-urlencoded',Accept:'application/json'},
        body:body.toString(),redirect:'error',cache:'no-store',signal:AbortSignal.timeout(5000)});
      if(token.status!==200||!token.headers?.get?.('content-type')?.startsWith('application/json'))
        return denied(res);
      const tokenBody=await token.json();
      if(!tokenBody||typeof tokenBody.id_token!=='string'||
         (tokenBody.token_type!==undefined&&String(tokenBody.token_type).toLowerCase()!=='bearer'))
        return denied(res);
      const claims=await verifyGoogleIdToken(tokenBody.id_token,{clientId,nonce:entry.nonce,
        nowSec:Math.floor(now()/1000),getJwks:jwks});
      if(!constantEqual(claims.sub,ownerSubject))return denied(res);
      // Rev 137: the browser only ever receives an opaque single-use CODE in the URL fragment
      // (never sent to a server, never in logs or Referer); the signed proof is minted on redemption.
      const idExpMs=Number.isFinite(claims.exp)?claims.exp*1000:undefined;     // the Google approval itself bounds the grant
      const code2=grants.issue('google:'+claims.sub,{approvalDeadlineMs:idExpMs});
      if(!code2)return respond(res,429,{error:'rate_limited'});
      res.writeHead(303,{Location:trustedOrigin+TIQ72_OIDC_GRANT_RETURN_PATH+'#g='+code2,
        'Set-Cookie':clearCookieValue(),'Cache-Control':'no-store','Referrer-Policy':'no-referrer'});
      res.end();
    }catch{
      return denied(res);
    }
  }
  return Object.freeze({start,callback,pendingCount:()=>pending.size});
}

/** Reads TIQ72_OIDC_* settings. Returns null when none is set (routes stay unmounted); throws when partial/invalid. */
export function createTiq72OwnerOidcFromEnv(env,{signingKeyFor,rateLimit,request=fetch,grants}={}){
  const names=['TIQ72_OIDC_CLIENT_ID','TIQ72_OIDC_CLIENT_SECRET','TIQ72_OIDC_REDIRECT_URI',
    'TIQ72_OWNER_GOOGLE_SUB','TIQ72_OWNER_ADULT_ATTESTED'];
  const set=names.filter(n=>env?.[n]!==undefined&&env[n]!=='');
  if(set.length===0)return null;
  if(set.length!==names.length||env.RENDER_SERVICE_ID!==SERVICE_ID)
    throw new TypeError('owner_oidc_requirements_not_met');
  return createTiq72OwnerOidc({clientId:env.TIQ72_OIDC_CLIENT_ID,clientSecret:env.TIQ72_OIDC_CLIENT_SECRET,
    redirectUri:env.TIQ72_OIDC_REDIRECT_URI,ownerSubject:env.TIQ72_OWNER_GOOGLE_SUB,
    ownerAdultAttested:env.TIQ72_OWNER_ADULT_ATTESTED==='true',signingKey:signingKeyFor(),
    trustedOrigin:'https://game.nijaaitrading.com',rateLimit,request,grants});
}
