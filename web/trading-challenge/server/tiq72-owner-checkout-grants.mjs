// TIQ72 isolated TEST: owner checkout grants (Revision 137).
//
// Browser flow: Google sign-in -> callback issues an opaque, single-use GRANT CODE (never a bearer
// proof) in the URL fragment of the receiver page -> the receiver POSTs the code once to
// /sandbox/owner/grant/redeem and receives a short-lived signed owner proof -> the proof authorises
// exactly ONE POST /sandbox/checkout.
//
// All state is in-process memory (single instance only, like the rate limiter). A restart discards
// every code, and proofs minted before the process started are refused (boot fence), so nothing can
// be replayed across a restart. Multi-instance use is NOT supported and is not verified.
import {createHash, randomBytes} from 'node:crypto';
import {createTiq72OwnerProof, verifyTiq72OwnerProof} from './tiq72-signed-owner-proof.mjs';

const CODE=/^[A-Za-z0-9_-]{43}$/;
export const GRANT_CODE_TTL_MS=2*60*1000;
export const CHECKOUT_PROOF_TTL_SEC=120;      // matches the 120 s signed-grant ceiling in the TEST security contract (Dot, Rev 138)
export const OWNER_APPROVAL_TTL_MS=10*60*1000;   // sign-in approval window; nothing minted from it may outlive it
const MAX_PENDING_CODES=64;
const MAX_CONSUMED=4096;
const sha=v=>createHash('sha256').update(v).digest('hex');

export function createTiq72OwnerCheckoutGrants({signingKeyFor,now=Date.now,random=randomBytes}={}){
  if(typeof signingKeyFor!=='function')throw new TypeError('grants_requirements_not_met');
  const bootSec=Math.floor(now()/1000);
  const codes=new Map();      // sha256(code) -> {ownerId, expires}
  const consumed=new Map();   // sha256(proof csrf) -> expiresSec   (checkout authorizations already used)
  const prune=()=>{
    const t=now();for(const[k,v]of codes)if(v.expires<=t)codes.delete(k);
    const s=Math.floor(t/1000);for(const[k,e]of consumed)if(e<=s)consumed.delete(k);
  };

  /** Called only after a verified Google owner sign-in. Returns an opaque code or null when full. */
  function issue(ownerId,{approvalDeadlineMs}={}){
    prune();
    if(codes.size>=MAX_PENDING_CODES)return null;
    const t=now();
    const deadline=Number.isFinite(approvalDeadlineMs)?Math.min(approvalDeadlineMs,t+OWNER_APPROVAL_TTL_MS):t+OWNER_APPROVAL_TTL_MS;
    if(deadline<=t)return null;                       // already-expired approval is never turned into a grant
    const code=random(32).toString('base64url');
    codes.set(sha(code),{ownerId,deadline,expires:Math.min(t+GRANT_CODE_TTL_MS,deadline)});
    return code;
  }

  /** Atomic single use: the entry is deleted in the same synchronous step that reads it. */
  function redeem(code){
    if(typeof code!=='string'||!CODE.test(code))return null;
    const k=sha(code),entry=codes.get(k);
    codes.delete(k);
    if(!entry||entry.expires<=now())return null;
    prune();
    const nowSec=Math.floor(now()/1000);
    // Clamp: proof expiry = min(approval deadline, ceiling). Whole seconds, rounded DOWN so it never overshoots.
    const ttlSec=Math.min(CHECKOUT_PROOF_TTL_SEC,Math.floor(entry.deadline/1000)-nowSec);
    if(!(ttlSec>0))return null;                      // approval expired -> denied before any proof exists
    const proof=createTiq72OwnerProof({ownerId:entry.ownerId,adultVerified:true},signingKeyFor(),
      {nowSec,ttlSec});
    return {token:proof.token,csrf:proof.csrfToken,expires_in:ttlSec};
  }

  /**
   * Consumes a checkout authorization. Returns 'ok' exactly once per proof; 'replayed' afterwards;
   * 'invalid' when the proof does not verify or predates this process (boot fence).
   */
  function consumeCheckoutAuthorization(authorizationHeader){
    if(typeof authorizationHeader!=='string'||!authorizationHeader.startsWith('Bearer '))return 'invalid';
    const nowSec=Math.floor(now()/1000);
    const claims=verifyTiq72OwnerProof(authorizationHeader.slice(7),signingKeyFor(),{nowSec});
    if(!claims)return 'invalid';
    // Boot fence: only proofs minted by THIS process lifetime are accepted (see issuedHere).
    const key=sha(claims.csrfToken);
    if(consumed.has(key))return 'replayed';
    if(!issuedHere.has(key))return 'invalid';          // not minted by THIS process lifetime
    issuedHere.delete(key);
    if(consumed.size>=MAX_CONSUMED)prune();
    consumed.set(key,nowSec+CHECKOUT_PROOF_TTL_SEC+60);
    return 'ok';
  }

  const issuedHere=new Set();
  const redeemTracked=code=>{
    const out=redeem(code);
    if(out){issuedHere.add(sha(out.csrf));if(issuedHere.size>MAX_CONSUMED)issuedHere.clear();}
    return out;
  };

  return Object.freeze({issue,redeem:redeemTracked,consumeCheckoutAuthorization,
    pendingCodes:()=>codes.size,bootSec});
}
