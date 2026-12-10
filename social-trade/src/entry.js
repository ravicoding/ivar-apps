// Owner page: sign in with Google, post a trade, and manage your trades (close, reopen, delete) under
// "Your trades". The public feed (/) only shows trades.
(() => {
  "use strict";
  const { api, idToken, startGoogle, finishGoogle, signOut, me, el, money } = window.ST;
  const { postItem } = window.STPosts;
  const $ = (id) => document.getElementById(id);
  const form = $("entryForm"), btn = $("postBtn");
  const FIELDS = ["ticker", "asset", "quantity", "price", "side", "comment"];
  const TICKER_RE = /^[A-Z][A-Z0-9.\-]{0,9}$/;

  const val = (name) => (form.elements[name] instanceof RadioNodeList ? form.elements[name].value : form.elements[name].value).trim();

  function showLock(text) {
    $("app").hidden = true; $("mine").hidden = true; $("lock").hidden = false;
    $("lockMsg").textContent = text || "";
    $("gBtn").disabled = false;
  }
  // Signed in, but this account isn't allowed to post.
  function showDenied() {
    $("app").hidden = true; $("mine").hidden = true; $("lock").hidden = false;
    $("lockKicker").textContent = "Posting is limited";
    $("lockTitle").textContent = "This account can't post trades";
    $("lockText").textContent = "Posting is limited to the site owner. Anyone can read the feed without signing in.";
    $("gBtn").hidden = true;
    $("otherAccount").hidden = false;
    $("lockMsg").textContent = "";
  }
  function showApp() {
    const who = me() || {};
    $("who").textContent = who.name ? `${who.name} (${who.email})` : who.email || "";
    $("lock").hidden = true; $("app").hidden = false; $("mine").hidden = false;
    $("ticker").focus();
    loadMine(true);
  }

  /* ---------- Your trades: the signed-in owner's posts, with Close trade / Reopen / Delete ---------- */
  const myFeed = $("myFeed"), myMore = $("myMore"), myMsg = $("myMsg"), myEmpty = $("myEmpty");
  let myCursor = null, myLoading = false;
  const manage = (fresh) => ({ manage: true, fresh, onError: (t) => { myMsg.textContent = t; }, onRemoved: () => { myEmpty.hidden = myFeed.children.length > 0; } });

  // The feed API pages through everyone's posts; keep only this person's, fetching a few pages if needed.
  async function loadMine(reset) {
    if (myLoading) return;
    myLoading = true; myMsg.textContent = ""; myMore.disabled = true;
    const sub = (me() || {}).sub;
    try {
      if (reset) { myFeed.replaceChildren(); myCursor = null; }
      let found = 0, pages = 0;
      do {
        const j = await api(`/api/posts${myCursor ? `?cursor=${encodeURIComponent(myCursor)}` : ""}`);
        const mine = j.posts.filter((p) => p.author_id === sub);
        myFeed.append(...mine.map((p) => postItem(p, manage())));
        found += mine.length; pages += 1; myCursor = j.cursor;
      } while (myCursor && found === 0 && pages < 5);
      myMore.hidden = !myCursor;
      myEmpty.hidden = myFeed.children.length > 0;
    } catch (e) {
      myMsg.textContent = e.message;
    } finally {
      myLoading = false; myMore.disabled = false;
    }
  }
  myMore.addEventListener("click", () => loadMine(false));

  // Labels and the one-line preview follow the choices.
  function update() {
    const asset = val("asset"), side = val("side");
    $("qtyLabel").textContent = asset === "option" ? "Quantity (contracts)" : "Quantity (shares)";
    $("quantity").placeholder = asset === "option" ? "5" : "100";
    $("priceLabel").textContent = asset === "option" ? "Premium per share ($)" : "Price per share ($)";
    $("price").placeholder = asset === "option" ? "3.40" : "187.25";
    $("commentLabel").textContent = `Why are you ${side === "sell" ? "selling" : "buying"} this ${asset === "option" ? "option" : "stock"}?`;
    $("count").textContent = `${$("comment").value.length} / 1000`;
    const tk = val("ticker").toUpperCase().replace(/^\$/, ""), q = Number(val("quantity").replace(/,/g, ""));
    const price = Number(val("price").replace(/[$,]/g, ""));
    const pv = $("preview");
    pv.replaceChildren();
    if (tk && q > 0) {
      const unit = asset === "option" ? (q === 1 ? "contract" : "contracts") : (q === 1 ? "share" : "shares");
      pv.append(el("b", { text: side === "sell" ? "Sell" : "Buy" }), ` ${q.toLocaleString(undefined, { maximumFractionDigits: 4 })} ${unit} of `, el("b", { text: tk }), asset === "option" ? " (option)" : "");
      if (price > 0) {
        const total = q * price * (asset === "option" ? 100 : 1);
        pv.append(" at ", el("b", { text: money(price) }), " · ", el("b", { text: `${money(total)} total` }));
      }
    }
  }
  form.addEventListener("input", update);
  form.addEventListener("change", update);

  function setErrors(errors) {
    let first = null;
    for (const f of FIELDS) {
      const box = form.querySelector(`[data-f="${f}"]`), text = errors[f] || "";
      $(`${f}-err`).textContent = text;
      const input = f === "asset" || f === "side" ? form.querySelector(`input[name="${f}"]`) : $(f);
      if (text) { box.setAttribute("data-invalid", ""); input.setAttribute("aria-invalid", "true"); input.setAttribute("aria-describedby", `${f}-err`); first = first || input; }
      else { box.removeAttribute("data-invalid"); input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby"); }
    }
    if (first) first.focus();
    return !first;
  }

  // Same rules as the server, so most mistakes show before sending.
  function check(d) {
    const e = {};
    if (!d.ticker) e.ticker = "Enter a ticker, like AAPL.";
    else if (!TICKER_RE.test(d.ticker)) e.ticker = "Use letters, digits, dot or dash (up to 10), like AAPL or BRK.B.";
    const q = Number(d.quantity.replace(/,/g, ""));
    if (!d.quantity) e.quantity = "Enter the quantity.";
    else if (!Number.isFinite(q) || q <= 0 || q > 1e9) e.quantity = "Enter a quantity greater than 0.";
    else if (d.asset === "option" && !Number.isInteger(q)) e.quantity = "Options are whole contracts.";
    else if (/\.\d{5,}$/.test(d.quantity)) e.quantity = "Use at most 4 decimal places.";
    const p = Number(d.price.replace(/[$,]/g, ""));
    if (!d.price) e.price = "Enter the price.";
    else if (!Number.isFinite(p) || p <= 0 || p > 1e6) e.price = "Enter a price greater than 0.";
    else if (/\.\d{5,}$/.test(d.price)) e.price = "Use at most 4 decimal places.";
    if (d.comment.length < 3) e.comment = "Say why you are making this trade.";
    return e;
  }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("formMsg").textContent = ""; $("formOk").textContent = "";
    const d = { ticker: val("ticker").toUpperCase().replace(/^\$/, ""), asset: val("asset"), quantity: val("quantity"), price: val("price").replace(/^\$/, ""), side: val("side"), comment: val("comment") };
    if (!setErrors(check(d))) return;
    btn.disabled = true; btn.textContent = "Posting…";
    try {
      const post = await api("/api/posts", { method: "POST", body: JSON.stringify(d) }, true);
      // Stay here: add it to the top of Your trades and clear the form for the next one.
      myFeed.prepend(postItem(post, manage(post.id)));
      myEmpty.hidden = true;
      form.reset(); setErrors({}); update();
      $("formOk").textContent = `Posted ${post.ticker}. It's now on the public feed.`;
      btn.disabled = false; btn.textContent = "Post trade";
      $("ticker").focus();
    } catch (e) {
      if (e.signIn) showLock(e.message);
      else if (e.status === 403) showDenied();
      else if (e.fields) setErrors(e.fields);
      else $("formMsg").textContent = e.message;
      btn.disabled = false; btn.textContent = "Post trade";
    }
  });

  $("gBtn").addEventListener("click", () => {
    $("gBtn").disabled = true;
    startGoogle().catch((e) => { $("lockMsg").textContent = e.message; $("gBtn").disabled = false; });
  });
  $("signOut").addEventListener("click", () => signOut("/entry.html"));
  $("otherAccount").addEventListener("click", () => signOut("/entry.html"));

  (async () => {
    let problem = "";
    try { problem = await finishGoogle(); } catch (e) { problem = e.message; }
    if (problem === "redirecting") return;
    if (problem) return showLock(problem);
    const token = await idToken().catch(() => null);
    if (!token) return showLock("");
    // Ask the server whether this account may post before showing the form.
    try {
      const who = await api("/api/me", {}, true);
      if (!who.can_post) return showDenied();
    } catch (e) {
      return showLock(e.message);
    }
    showApp();
    update();
  })();
})();
