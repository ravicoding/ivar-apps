// Shared by the feed and the entry page: Google sign-in (Cognito hosted sign-in, authorization code
// with PKCE), API calls and small helpers. window.SIGN_IN comes from /config.js.
(() => {
  "use strict";
  const SIGN_IN = window.SIGN_IN || {};
  const AUTH_KEY = "st_auth", OAUTH_KEY = "st_oauth";
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
    del(k) { try { localStorage.removeItem(k); } catch { /* private mode */ } },
  };
  const readJson = (k) => { try { return JSON.parse(store.get(k) || "null"); } catch { return null; } };
  const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  // Google always returns to the entry page; that is the only callback URL the sign-in client allows.
  const redirectUri = () => location.origin + "/entry.html";
  const claimsOf = (jwt) => {
    try { return JSON.parse(decodeURIComponent(escape(atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))))); } catch { return {}; }
  };
  let auth = readJson(AUTH_KEY);   // { id, refresh, exp }

  function saveAuth(data, refresh) {
    auth = { id: data.id_token, refresh: data.refresh_token || refresh, exp: Date.now() + (data.expires_in || 3600) * 1000 };
    store.set(AUTH_KEY, JSON.stringify(auth));
  }
  function clearAuth() { auth = null; store.del(AUTH_KEY); }

  async function tokenCall(params) {
    let r;
    try {
      r = await fetch(`https://${SIGN_IN.authDomain}/oauth2/token`, {
        method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ client_id: SIGN_IN.clientId, ...params }).toString(),
      });
    } catch { throw new Error("Couldn't reach the sign-in service. Check your connection and try again."); }
    const data = await r.json().catch(() => ({}));
    return r.ok && data.id_token ? data : null;
  }

  // A valid ID token, refreshed when close to expiry. Null means "sign in again".
  async function idToken(force) {
    if (!auth) return null;
    if (!force && auth.exp - Date.now() > 60000) return auth.id;
    if (!auth.refresh) { clearAuth(); return null; }
    const data = await tokenCall({ grant_type: "refresh_token", refresh_token: auth.refresh }).catch(() => null);
    if (!data) { clearAuth(); return null; }
    saveAuth(data, auth.refresh);
    return auth.id;
  }

  async function startGoogle(retried) {
    if (!SIGN_IN.clientId || !SIGN_IN.authDomain) throw new Error("Google sign-in isn't set up for this page.");
    const verifier = b64url(crypto.getRandomValues(new Uint8Array(48)));
    const challenge = b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
    const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
    store.set(OAUTH_KEY, JSON.stringify({ verifier, state, retried: !!retried }));
    location.assign(`https://${SIGN_IN.authDomain}/oauth2/authorize?` + new URLSearchParams({
      response_type: "code", client_id: SIGN_IN.clientId, redirect_uri: redirectUri(), scope: "openid email profile",
      identity_provider: "Google", code_challenge: challenge, code_challenge_method: "S256", state, prompt: "select_account",
    }));
  }

  // Back from Google: swap the one-time code for tokens. Returns error text to show, "" if fine.
  async function finishGoogle() {
    const q = new URLSearchParams(location.search);
    if (!q.has("code") && !q.has("error")) return "";
    const o = readJson(OAUTH_KEY) || {};
    store.del(OAUTH_KEY);
    history.replaceState(null, "", location.pathname);
    if (q.get("error")) {
      const desc = q.get("error_description") || q.get("error");
      // The first Google sign-in can report this while Cognito links accounts; a second try works.
      if (/Already found an entry for username/i.test(desc) && !o.retried) { await startGoogle(true); return "redirecting"; }
      return /PreSignUp|verified/i.test(desc) ? "Google couldn't confirm this account's email address, so sign-in was refused." : "Google sign-in didn't finish. Please try again.";
    }
    if (!o.state || q.get("state") !== o.state || !o.verifier) return "That sign-in couldn't be verified. Please try again.";
    const data = await tokenCall({ grant_type: "authorization_code", code: q.get("code"), redirect_uri: redirectUri(), code_verifier: o.verifier }).catch(() => null);
    if (!data) return "Google sign-in didn't finish. Please try again.";
    saveAuth(data);
    return "";
  }

  async function signOut(returnPath) {
    const refresh = auth && auth.refresh;
    clearAuth();
    if (refresh && SIGN_IN.authDomain) {
      try {
        await fetch(`https://${SIGN_IN.authDomain}/oauth2/revoke`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ token: refresh, client_id: SIGN_IN.clientId }).toString() });
      } catch { /* the token expires on its own */ }
    }
    if (SIGN_IN.authDomain) {
      location.assign(`https://${SIGN_IN.authDomain}/logout?` + new URLSearchParams({ client_id: SIGN_IN.clientId, logout_uri: location.origin + (returnPath || "/") }));
    } else location.assign(returnPath || "/");
  }

  // JSON API call. needsAuth sends the ID token (refreshing once on 401).
  async function api(path, opts = {}, needsAuth = false, retried = false) {
    const headers = { "Content-Type": "application/json" };
    if (needsAuth) {
      const token = await idToken(retried);
      if (!token) { const e = new Error("Your sign-in expired. Sign in again."); e.signIn = true; throw e; }
      headers.Authorization = `Bearer ${token}`;
    }
    let r;
    try { r = await fetch(path, { ...opts, headers }); } catch { throw new Error("Couldn't reach the server. Check your connection and try again."); }
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 && needsAuth && !retried) return api(path, opts, needsAuth, true);
    if (r.status === 401) { clearAuth(); const e = new Error("Your sign-in expired. Sign in again."); e.signIn = true; throw e; }
    if (!r.ok) { const e = new Error(j.error || `Request failed (${r.status}).`); e.fields = j.fields; e.status = r.status; throw e; }
    return j;
  }

  const me = () => (auth ? claimsOf(auth.id) : null);   // { sub, email, name } of the signed-in person

  // "Dec 2, 2026" and "10:42 AM EST" in the viewer's own time zone.
  function when(iso) {
    const d = new Date(iso);
    return {
      date: d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }),
      time: d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", timeZoneName: "short" }),
      full: d.toLocaleString(undefined, { dateStyle: "full", timeStyle: "long" }),
    };
  }

  // $187.25, keeping up to 4 decimals for small prices like $0.0525.
  const money = (n) => "$" + Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: Math.abs(n) < 1 ? 4 : 2 });

  const qtyText = (p) => {
    const n = Number(p.quantity).toLocaleString(undefined, { maximumFractionDigits: 4 });
    const unit = p.asset === "option" ? (Number(p.quantity) === 1 ? "contract" : "contracts") : (Number(p.quantity) === 1 ? "share" : "shares");
    return `${n} ${unit}`;
  };

  // Build elements without innerHTML, so post text is always plain text.
  function el(tag, props = {}, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("data-") || k.startsWith("aria-") || k === "datetime" || k === "title" || k === "href" || k === "type") n.setAttribute(k, v);
      else n[k] = v;
    }
    for (const kid of kids.flat()) if (kid != null) n.append(kid);
    return n;
  }

  window.ST = { api, idToken, startGoogle, finishGoogle, signOut, me, when, qtyText, money, el, isSignedIn: () => !!auth };
})();
