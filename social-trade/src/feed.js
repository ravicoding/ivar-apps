// Public feed: every trade, newest first, with paging. Read-only; posting and managing trades happen on
// the owner's page (/entry.html), which this page doesn't link to.
(() => {
  "use strict";
  const { api } = window.ST;
  const { postItem } = window.STPosts;
  const $ = (id) => document.getElementById(id);
  const feed = $("feed"), more = $("moreBtn"), msg = $("feedMsg"), empty = $("empty");
  let cursor = null, loading = false;

  async function load(reset) {
    if (loading) return;
    loading = true; msg.textContent = ""; more.disabled = true;
    try {
      const q = !reset && cursor ? `?cursor=${encodeURIComponent(cursor)}` : "";
      const j = await api(`/api/posts${q}`);
      if (reset) feed.replaceChildren();
      feed.append(...j.posts.map((p) => postItem(p)));
      cursor = j.cursor;
      more.hidden = !cursor;
      empty.hidden = feed.children.length > 0;
    } catch (e) {
      msg.textContent = e.message;
    } finally {
      loading = false; more.disabled = false;
    }
  }

  more.addEventListener("click", () => load(false));
  $("refresh").addEventListener("click", () => load(true));
  load(true);
})();
