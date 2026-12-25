// Revision 137: owner checkout receiver, atomic single use, replay and state-lifecycle tests.
import test from 'node:test';
import assert from 'node:assert/strict';
import {once} from 'node:events';
import {createRequire} from 'node:module';
import {createTiq72OwnerCheckoutGrants,GRANT_CODE_TTL_MS,CHECKOUT_PROOF_TTL_SEC,OWNER_APPROVAL_TTL_MS} from '../tiq72-owner-checkout-grants.mjs';
import {createTiq72InternalSandboxHttpHost} from '../tiq72-internal-sandbox-http-host.mjs';
import {verifyTiq72OwnerProof} from '../tiq72-signed-owner-proof.mjs';

const KEY=Buffer.alloc(32,9);
const make=(o={})=>{let t=1_800_000_000_000;const g=createTiq72OwnerCheckoutGrants({signingKeyFor:()=>KEY,now:()=>t,...o});
  return {g,advance:ms=>{t+=ms;},now:()=>t};};

test('code redeems exactly once and yields a short-lived proof for the signed-in owner',()=>{
  const {g,now}=make();const code=g.issue('google:1');
  const out=g.redeem(code);
  assert.ok(out&&out.expires_in===CHECKOUT_PROOF_TTL_SEC);
  assert.equal(verifyTiq72OwnerProof(out.token,KEY,{nowSec:Math.floor(now()/1000)}).ownerId,'google:1');
  assert.equal(g.redeem(code),null);                       // replay
});
test('concurrent redemption of one code: exactly one winner',async()=>{
  const {g}=make();const code=g.issue('google:1');
  const results=await Promise.all(Array.from({length:50},()=>Promise.resolve().then(()=>g.redeem(code))));
  assert.equal(results.filter(Boolean).length,1);
});
test('expired, malformed, unknown and over-limit codes are refused',()=>{
  const {g,advance}=make();const code=g.issue('google:1');advance(GRANT_CODE_TTL_MS+1);
  assert.equal(g.redeem(code),null);
  for(const bad of [undefined,null,42,'','short','x'.repeat(43)+'!','A'.repeat(43)])assert.equal(g.redeem(bad),null);
  for(let i=0;i<64;i++)assert.ok(g.issue('google:1'));
  assert.equal(g.issue('google:1'),null);                  // bounded pending set
});
test('checkout authorization is consumed once; replay and foreign proofs are refused',()=>{
  const {g}=make();const out=g.redeem(g.issue('google:1'));
  const h='Bearer '+out.token;
  assert.equal(g.consumeCheckoutAuthorization(h),'ok');
  assert.equal(g.consumeCheckoutAuthorization(h),'replayed');
  assert.equal(g.consumeCheckoutAuthorization('Bearer '+out.token.slice(0,-2)+'xx'),'invalid');
  assert.equal(g.consumeCheckoutAuthorization(undefined),'invalid');
  // a validly signed proof that THIS process never issued (e.g. minted before a restart) is refused
  const other=make().g;const foreign=other.redeem(other.issue('google:1'));
  assert.equal(g.consumeCheckoutAuthorization('Bearer '+foreign.token),'invalid');
});
test('concurrent checkout attempts with one proof: exactly one succeeds',async()=>{
  const {g}=make();const h='Bearer '+g.redeem(g.issue('google:1')).token;
  const r=await Promise.all(Array.from({length:50},()=>Promise.resolve().then(()=>g.consumeCheckoutAuthorization(h))));
  assert.equal(r.filter(x=>x==='ok').length,1);
});
test('restart: a new process rejects every code and proof from the previous one',()=>{
  const a=make().g;const code=a.issue('google:1');const proof=a.redeem(a.issue('google:1'));
  const b=make().g;                                          // simulated restart
  assert.equal(b.redeem(code),null);
  assert.equal(b.consumeCheckoutAuthorization('Bearer '+proof.token),'invalid');
});

test('proof never outlives the owner approval: lifetime is clamped, expired approval is denied',()=>{
  const {g,advance,now}=make();
  const deadline=now()+45_000;
  const code=g.issue('google:1',{approvalDeadlineMs:deadline});     // approval ends in 45 s
  advance(10_000);
  const out=g.redeem(code);
  assert.equal(out.expires_in,35);                                      // min(120, 45-10)
  const last=Math.floor(deadline/1000)-1;                               // last second inside the approval
  assert.ok(verifyTiq72OwnerProof(out.token,KEY,{nowSec:last}));
  assert.equal(verifyTiq72OwnerProof(out.token,KEY,{nowSec:Math.floor(deadline/1000)}),null);  // dead at the deadline
  advance(36_000);                                                       // past approval deadline
  assert.equal(g.consumeCheckoutAuthorization('Bearer '+out.token),'invalid');
  // approval already expired when issuing / when redeeming
  assert.equal(g.issue('google:1',{approvalDeadlineMs:now()-1}),null);
  const c2=g.issue('google:1',{approvalDeadlineMs:now()+1_500});
  advance(1_200);assert.equal(g.redeem(c2),null);                        // <1 whole second left -> denied
  // default window is the 10-minute ceiling and a caller cannot extend it
  const c3=g.issue('google:1',{approvalDeadlineMs:now()+10*OWNER_APPROVAL_TTL_MS});
  assert.equal(g.redeem(c3).expires_in,CHECKOUT_PROOF_TTL_SEC);
});

// ---- receiver (public/owner-checkout.js) ----
const receiver=createRequire(import.meta.url)('../../public/owner-checkout.js');
function env(hash,fetchImpl){
  const el={textContent:''};const hist=[];
  return {el,hist,e:{location:{hash,pathname:'/owner-checkout'},document:{getElementById:()=>el},
    history:{replaceState:(...a)=>hist.push(a)},fetch:fetchImpl}};
}
test('receiver clears the fragment before any network call and redeems once',async()=>{
  const code='A'.repeat(43);let order=[];
  const x=env('#g='+code,async(url,init)=>{order.push('fetch');
    assert.equal(url,receiver.REDEEM);assert.equal(init.credentials,'omit');
    assert.equal(JSON.parse(init.body).code,code);
    return {ok:true,json:async()=>({token:'t',csrf:'c',expires_in:120})};});
  x.e.history.replaceState=(...a)=>{order.push('clear');x.hist.push(a);};
  assert.equal(await receiver.receive(x.e),true);
  assert.deepEqual(order,['clear','fetch']);
  assert.deepEqual(receiver.takeAuthorization(),{token:'t',csrf:'c'});
  assert.equal(receiver.takeAuthorization(),null);          // one-shot hand-off
});
test('receiver refuses malformed fragments without any network call and tolerates denial',async()=>{
  let calls=0;const f=async()=>{calls++;return {ok:false};};
  for(const h of ['','#g=short','#grant=abc','#g='+'A'.repeat(43)+'&x=1','?g='+'A'.repeat(43)])
    assert.equal(await receiver.receive(env(h,f).e),false);
  assert.equal(calls,0);
  const x=env('#g='+'B'.repeat(43),f);
  assert.equal(await receiver.receive(x.e),false);assert.equal(receiver.takeAuthorization(),null);
  assert.match(x.el.textContent,/invalid or already used/);
});

// ---- host wiring ----
const scope={RENDER_SERVICE_ID:'srv-dbqeqgqfngtc73fcphhg'};
test('host: redeem route and single-use checkout only exist when OIDC is configured (source contract)',async()=>{
  const src=(await import('node:fs')).readFileSync(new URL('../tiq72-internal-sandbox-http-host.mjs',import.meta.url),'utf8');
  assert.match(src,/if\(oidc&&path===REDEEM_PATH\)/);
  assert.match(src,/if\(oidc&&path==='\/sandbox\/checkout'\)/);
  assert.match(src,/consumeCheckoutAuthorization/);
});
