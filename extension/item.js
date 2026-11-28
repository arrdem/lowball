// lowball on an item page: capture it, show the appraisal in a panel.
(async () => {
  // The Server Store's product pages live at the site root, so the script runs
  // site-wide: only a page with its add-to-cart form is a product.
  if (location.hostname.endsWith("theserverstore.com") && !document.querySelector("form#add, form[action*='add_cart']")) return;
  // Query parameters are dropped but for the ones that pick what is on
  // screen: eBay's configuration (`var`), Back Market's grade (`l`) and
  // Newegg's seller offer (`Item`).
  const KEEP = ["var", "l", "Item"];
  const pageUrl = () => {
    const u = new URL(location.href);
    const kept = new URLSearchParams();
    for (const k of KEEP) if (u.searchParams.has(k)) kept.set(k, u.searchParams.get(k));
    const q = kept.toString();
    return `${u.origin}${u.pathname}${q ? `?${q}` : ""}`;
  };

  const panel = lowball.panel();
  async function capture() {
    panel.status("Extracting build sheet…");
    const url = pageUrl();
    try {
      const result = await browser.runtime.sendMessage({
        type: "item",
        url,
        itemId: lowball.itemId(url),
        html: document.documentElement.outerHTML,
      });
      if (result && result.error) panel.status(result.error);
      else panel.show(result);
    } catch (e) {
      panel.status(`lowball request failed: ${e.message}. Is \`lowball serve\` running?`);
    }
  }

  await capture();
  // Back Market switches grades and configurations without reloading the
  // page: capture again when the URL settles on a new one.
  if (location.hostname.endsWith("backmarket.com")) {
    let seen = pageUrl();
    setInterval(() => {
      if (pageUrl() !== seen) {
        seen = pageUrl();
        setTimeout(capture, 1500); // let the new grade's price render
      }
    }, 1000);
  }
})();
