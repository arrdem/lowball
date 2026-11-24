// lowball on an item page: capture it, show the appraisal in a panel.
(async () => {
  const panel = lowball.panel();
  panel.status("Extracting build sheet…");
  const url = location.href.split(/[?#]/)[0];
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
})();
