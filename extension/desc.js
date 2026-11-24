// Runs inside eBay's description iframe (ebaydesc.com) and hands its markup
// to the background page, keyed by item id, for the item page to pick up.
const m = location.pathname.match(/itmdesc\/(\d+)/);
if (m) {
  browser.runtime.sendMessage({
    type: "desc",
    itemId: m[1],
    html: document.documentElement.outerHTML,
  });
}
