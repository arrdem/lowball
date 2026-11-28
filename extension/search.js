// lowball on a search page: a quick title-only appraisal badge on each card
// whose CPU the catalog recognises, and on every card whose item page you
// have already opened, with what that page concluded.
(async () => {
  let items, extension;
  try {
    ({ items, extension } = await browser.runtime.sendMessage({
      type: "search",
      url: location.href,
      html: document.documentElement.outerHTML,
    }));
  } catch (e) {
    console.warn("lowball: service unreachable", e);
    return;
  }
  if (!items) return;
  const stale = lowball.staleness({ extension: extension });
  if (stale) console.warn(`lowball: ${stale}`);
  const done = new Set();
  for (const a of document.querySelectorAll("a[href*='/itm/']")) {
    const id = lowball.itemId(a.href);
    const card = a.closest("li.s-item, li.s-card");
    if (!id || !items[id] || !card || done.has(id)) continue;
    done.add(id);
    const anchor = card.querySelector(".s-item__price, .s-card__price") || a;
    anchor.after(lowball.badge(items[id]));
    // A listing you opened and passed on fades, so the eye skips it.
    const seen = items[id].seen;
    if (seen && (seen.verdict === "pass" || seen.verdict === "slow") && !seen.picked) card.classList.add("lowball-passed");
  }
})();
