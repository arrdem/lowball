const input = document.getElementById("service");
browser.storage.local.get("service").then(({ service }) => {
  input.value = service || "";
});
document.getElementById("save").addEventListener("click", async () => {
  await browser.storage.local.set({ service: input.value.trim() });
  document.getElementById("saved").textContent = "Saved.";
});
