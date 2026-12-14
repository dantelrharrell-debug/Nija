/* TIQ72 isolated TEST owner-checkout receiver (Revision 137).
 * The sign-in redirect carries only an opaque single-use code in the URL FRAGMENT (#g=...).
 * This script removes it from the address bar and history before any network call, redeems it once at the
 * isolated TEST host, and keeps the resulting short-lived proof in memory only (never storage, never URL,
 * never logged). The game obtains it once through takeAuthorization(), which also forgets it. */
(function (root) {
  'use strict';
  var HOST = 'https://nija-tiq72-upgrade6-isolated-test.onrender.com';
  var REDEEM = HOST + '/sandbox/owner/grant/redeem';
  var CODE = /^#g=([A-Za-z0-9_-]{43})$/;
  var held = null;

  function setStatus(doc, text) { var el = doc && doc.getElementById && doc.getElementById('status'); if (el) el.textContent = text; }

  async function receive(env) {
    var loc = env.location, doc = env.document;
    var m = CODE.exec(loc.hash || '');
    env.history.replaceState(null, '', loc.pathname);              // fragment gone before any request
    if (!m) { setStatus(doc, 'This authorization link is invalid or already used.'); return false; }
    try {
      var res = await env.fetch(REDEEM, { method: 'POST', cache: 'no-store', credentials: 'omit',
        referrerPolicy: 'no-referrer', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: m[1] }) });
      if (!res.ok) throw new Error('denied');
      var out = await res.json();
      if (!out || typeof out.token !== 'string' || typeof out.csrf !== 'string' ||
          !Number.isInteger(out.expires_in) || out.expires_in < 1 || out.expires_in > 600) throw new Error('bad');
      held = { token: out.token, csrf: out.csrf, expiresAt: Date.now() + out.expires_in * 1000 };
      setStatus(doc, 'Authorized for ONE TEST checkout. Return to the game to continue.');
      return true;
    } catch (e) {
      held = null;
      setStatus(doc, 'This authorization link is invalid or already used.');
      return false;
    }
  }

  /** One-shot hand-off to the game: returns the authorization once, then forgets it. */
  function takeAuthorization() {
    var a = held; held = null;
    if (!a || Date.now() >= a.expiresAt) return null;
    return { token: a.token, csrf: a.csrf };
  }

  var api = { receive: receive, takeAuthorization: takeAuthorization, REDEEM: REDEEM };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else {
    Object.defineProperty(root, '__tiq72OwnerReceiver', { value: Object.freeze({ takeAuthorization: takeAuthorization }) });
    receive(root);
  }
})(typeof window !== 'undefined' ? window : globalThis);
