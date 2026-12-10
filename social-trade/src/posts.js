// Draws one trade post. Shared by the public feed (read-only) and the owner's page (with Close trade,
// Reopen and Delete on the owner's own posts).
(() => {
  "use strict";
  const { api, me, when, qtyText, money, el } = window.ST;

  const mult = (p) => (p.asset === "option" ? 100 : 1);
  // Trade value: quantity × price, and options are 100 shares per contract.
  const total = (p) => Number(p.quantity) * Number(p.price) * mult(p);
  // Profit or loss once closed: a Buy gains when the close is higher, a Sell (short) when it is lower.
  function result(p) {
    const per = p.side === "sell" ? p.price - p.close_price : p.close_price - p.price;
    return { pnl: per * Number(p.quantity) * mult(p), pct: (per / p.price) * 100 };
  }
  const sign = (n) => (n > 0 ? "+" : n < 0 ? "−" : "");
  const signedMoney = (n) => sign(n) + money(Math.abs(n));

  // A confirm-twice link button for Reopen and Delete.
  function twoTap(text, confirmText, label, action, onError) {
    const b = el("button", { class: "link", type: "button", text, "aria-label": label });
    b.addEventListener("click", async () => {
      if (!b.classList.contains("confirm")) { b.classList.add("confirm"); b.textContent = confirmText; return; }
      b.disabled = true;
      try { await action(); } catch (e) { b.disabled = false; onError(e.message); }
    });
    return b;
  }

  // Closing price and an optional note, shown in place under the post.
  function closeForm(p, li, btn, opts) {
    const price = el("input", { inputMode: "decimal", autocomplete: "off", placeholder: p.price != null ? String(p.price) : "0.00", "aria-label": "Closing price per share" });
    const note = el("input", { type: "text", maxLength: 500, placeholder: "Why you closed (optional)", "aria-label": "Closing note" });
    const err = el("p", { class: "err", role: "alert" });
    const save = el("button", { class: "btn small", type: "submit", text: "Close trade" });
    const cancel = el("button", { class: "link", type: "button", text: "Cancel" });
    const form = el("form", { class: "close-form", noValidate: true },
      el("label", {}, el("span", { text: p.asset === "option" ? "Closing premium ($/share)" : "Closing price ($/share)" }), price),
      el("label", { class: "grow" }, el("span", { text: "Note" }), note),
      el("div", { class: "close-actions" }, save, cancel), err);
    cancel.addEventListener("click", () => { form.remove(); btn.hidden = false; btn.focus(); });
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      err.textContent = "";
      const v = price.value.trim().replace(/^\$/, "");
      const n = Number(v.replace(/,/g, ""));
      if (!v || !Number.isFinite(n) || n <= 0) { err.textContent = "Enter the closing price."; price.focus(); return; }
      save.disabled = true; save.textContent = "Closing…";
      try {
        const updated = await api(`/api/posts/${p.id}/close`, { method: "POST", body: JSON.stringify({ close_price: v, close_note: note.value }) }, true);
        li.replaceWith(postItem(updated, opts));
      } catch (e) {
        err.textContent = e.fields ? Object.values(e.fields).join(" ") : e.message;
        save.disabled = false; save.textContent = "Close trade";
      }
    });
    return { form, focus: () => price.focus() };
  }

  // opts: { manage: show owner actions, fresh: id to highlight, onRemoved(), onError(text) }
  function postItem(p, opts = {}) {
    const t = when(p.created_at);
    const viewer = me();
    const mine = !!(opts.manage && viewer && viewer.sub === p.author_id);
    const closed = !!p.closed_at && p.close_price != null;
    const onError = opts.onError || (() => {});
    let li;

    const actions = [];
    if (mine && !closed) {
      const btn = el("button", { class: "link", type: "button", text: "Close trade", "aria-label": `Close your ${p.ticker} trade` });
      btn.addEventListener("click", () => { const f = closeForm(p, li, btn, opts); btn.hidden = true; li.querySelector(".post-body").append(f.form); f.focus(); });
      actions.push(btn);
    }
    if (mine && closed) {
      actions.push(twoTap("Reopen", "Tap again to reopen", `Reopen your ${p.ticker} trade`,
        async () => li.replaceWith(postItem(await api(`/api/posts/${p.id}/close`, { method: "DELETE" }, true), opts)), onError));
    }
    if (mine) {
      actions.push(twoTap("Delete", "Tap again to delete", `Delete your ${p.ticker} post`, async () => {
        await api(`/api/posts/${p.id}`, { method: "DELETE" }, true);
        li.remove();
        if (opts.onRemoved) opts.onRemoved();
      }, onError));
    }

    let closedLine = null;
    if (closed) {
      const c = when(p.closed_at), r = p.price != null ? result(p) : null;
      const cls = r ? (r.pnl > 0 ? "gain" : r.pnl < 0 ? "loss" : "") : "";
      closedLine = el("div", { class: "closed-line" },
        el("span", { class: "tag closed", text: "Closed" }),
        el("span", {}, el("time", { datetime: p.closed_at, title: c.full, text: `${c.date}, ${c.time}` }), ` at ${money(p.close_price)}`),
        r ? el("span", { class: `pnl ${cls}`, text: `${signedMoney(r.pnl)} (${sign(r.pct)}${Math.abs(r.pct).toFixed(2)}%)` }) : null);
    }

    li = el("li", { class: "post" + (closed ? " is-closed" : "") + (p.id === opts.fresh ? " fresh" : ""), id: `p-${p.id}` },
      el("div", { class: "when" },
        el("time", { datetime: p.created_at, title: t.full, text: t.date }),
        el("span", { text: t.time })),
      el("div", { class: "post-body" },
        el("div", { class: "trade" },
          el("span", { class: `side ${p.side}`, text: p.side === "buy" ? "Buy" : "Sell" }),
          el("span", { class: "tk", text: p.ticker }),
          el("span", { class: "qty", text: p.price != null ? `${qtyText(p)} at ${money(p.price)}` : qtyText(p) }),
          p.asset === "option" ? el("span", { class: "tag", text: "Option" }) : null,
          p.price != null ? el("span", { class: "total", text: `${money(total(p))} total` }) : null),
        el("p", { class: "why", text: p.comment }),
        closedLine,
        closed && p.close_note ? el("p", { class: "why close-note", text: p.close_note }) : null,
        el("div", { class: "by" }, el("span", {}, "Posted by ", el("b", { text: p.author })), ...actions)));
    return li;
  }

  window.STPosts = { postItem };
})();
