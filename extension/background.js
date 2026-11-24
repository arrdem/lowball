// lowball background: relays captures from content scripts to the local
// lowball service. It never requests anything from eBay itself: listing pages
// and their description frames are read only as the browser loads them.

const DEFAULT_SERVICE = "http://localhost:8790";
// How long an item page waits for its description frame to report in.
const DESC_WAIT_MS = 5000;

async function service() {
  const { service } = await browser.storage.local.get("service");
  return (service || DEFAULT_SERVICE).replace(/\/+$/, "");
}

async function post(path, body) {
  const resp = await fetch(`${await service()}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await resp.json();
  if (!resp.ok) {
    return { error: data.error || `lowball service: HTTP ${resp.status}` };
  }
  return data;
}

// Description frames (ebaydesc.com) and item pages load in either order, so
// each side parks what it has under the item id until the other arrives.
const descriptions = new Map(); // itemId -> html
const waiters = new Map(); // itemId -> resolve

function putDescription(itemId, html) {
  const resolve = waiters.get(itemId);
  if (resolve) {
    waiters.delete(itemId);
    resolve(html);
  } else {
    descriptions.set(itemId, html);
  }
}

function takeDescription(itemId) {
  if (!itemId) return Promise.resolve(null);
  if (descriptions.has(itemId)) {
    const html = descriptions.get(itemId);
    descriptions.delete(itemId);
    return Promise.resolve(html);
  }
  return new Promise((resolve) => {
    waiters.set(itemId, resolve);
    setTimeout(() => {
      if (waiters.get(itemId) === resolve) {
        waiters.delete(itemId);
        resolve(null);
      }
    }, DESC_WAIT_MS);
  });
}

browser.runtime.onMessage.addListener(async (msg) => {
  switch (msg.type) {
    case "desc":
      putDescription(msg.itemId, msg.html);
      return null;
    case "item":
      return post("/capture/item", {
        url: msg.url,
        html: msg.html,
        description_html: await takeDescription(msg.itemId),
      });
    case "search":
      return post("/capture/search", { url: msg.url, html: msg.html });
    case "board":
      return { url: `${await service()}/` };
  }
  return null;
});
