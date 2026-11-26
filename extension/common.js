// Shared by the item and search content scripts. Everything is built with
// DOM calls and textContent; nothing from the service is parsed as HTML.

const lowball = (() => {
  const money = (v) => (v == null ? "—" : `$${Math.round(v).toLocaleString()}`);
  const num = (v, d = 2) => (v == null ? "—" : v.toFixed(d));

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function itemId(url) {
    const m = (url || "").match(/\/itm\/(?:[^/?#]+\/)?(\d{9,})/);
    return m ? m[1] : null;
  }

  function range(iv, fmt) {
    if (!iv) return "—";
    if (fmt(iv.p10) === fmt(iv.p90)) return fmt(iv.p50);
    return `${fmt(iv.p50)} (${fmt(iv.p10)}–${fmt(iv.p90)})`;
  }

  function sheetLine(s) {
    if (!s) return "";
    const parts = [];
    if (s.cpu) parts.push(s.cpu_count > 1 ? `${s.cpu_count}× ${s.cpu}` : s.cpu);
    if (s.ram_gb) parts.push(`${s.ram_gb} GB${s.ram_type ? " " + s.ram_type.toUpperCase() : ""}`);
    if (s.nic_gbps) parts.push(`${s.nic_gbps} GbE`);
    if (s.form_factor) parts.push(s.form_factor.toUpperCase());
    return parts.join(" · ");
  }

  // The floating appraisal panel on an item page.
  function panel() {
    const root = el("aside", "lowball-panel");
    const head = el("div", "lowball-head");
    const title = el("a", "lowball-title", "lowball");
    title.target = "_blank";
    const close = el("button", "lowball-close", "×");
    close.title = "Hide";
    close.addEventListener("click", () => root.remove());
    head.append(title, close);
    const body = el("div", "lowball-body");
    root.append(head, body);
    document.body.append(root);
    browser.runtime.sendMessage({ type: "board" }).then((r) => {
      if (r && r.url) title.href = r.url;
    });

    return {
      status(text) {
        body.replaceChildren(el("div", "lowball-status", text));
      },
      show(result) {
        const a = result.appraisal || {};
        const rows = [];
        if (!a.fne) {
          rows.push(el("div", "lowball-status", "Not scored."));
        } else {
          rows.push(el("div", "lowball-fne", `${num(a.fne.p50)} FNE`));
          rows.push(el("div", "lowball-sub", `P10–P90 ${num(a.fne.p10)}–${num(a.fne.p90)} fleet nodes`));
          const dl = el("dl", "lowball-grid");
          const add = (k, v) => dl.append(el("dt", null, k), el("dd", null, v));
          const bench = result.benchmark;
          const ceiling = bench && a.ceilings && a.ceilings[bench];
          const price = result.listing && result.listing.price_usd;
          if (ceiling) {
            const b = (result.benchmarks || {})[bench] || {};
            const verdict = price == null ? "" : price <= ceiling.usd ? " ✓ under" : " ✗ over";
            const dd = el("dd", price == null ? null : price <= ceiling.usd ? "lowball-under" : "lowball-over",
              `${money(ceiling.usd)}${verdict}`);
            dd.title = `The price at which this ties ${b.label || bench} (${money(b.tco_per_fne)}/FNE over 3 years), ${ceiling.mode}.`;
            dl.append(el("dt", null, "bid ceiling"), dd);
          }
          add("TCO / FNE", range(a.tco_per_fne, money));
          const ramLimited = a.slots_as_listed && a.cpu_slots && a.slots_as_listed.p50 < a.cpu_slots.p50;
          if (ramLimited && a.tco_per_fne_as_listed) add("…as listed", range(a.tco_per_fne_as_listed, money));
          if (a.cpu_slots) {
            const listed = a.slots_as_listed && a.slots_as_listed.p50 < a.cpu_slots.p50 ? `${a.slots_as_listed.p50} of ` : "";
            add("slots", `${listed}${a.cpu_slots.p50} at ${num(a.fne_per_slot && a.fne_per_slot.p50, 3)} FNE each`);
          }
          add("$ / slot", range(a.usd_per_slot, money));
          add("W / FNE", range(a.watts_per_fne, (v) => num(v, 0)));
          add("power / yr", range(a.annual_power_usd, money));
          add("made whole", range(a.capex_usd, money));
          const ref = a.reference || {};
          if (ref.watts_load) add("fleet node", `${ref.watts_load} W, ${money(ref.annual_power_usd)}/yr`);
          rows.push(dl);
        }
        const line = sheetLine(result.sheet);
        if (line) rows.push(el("div", "lowball-sheet", line));
        if ((a.flags || []).length) {
          const ul = el("ul", "lowball-flags");
          for (const f of a.flags) ul.append(el("li", null, f));
          rows.push(ul);
        }
        body.replaceChildren(...rows);
      },
    };
  }

  // Flags about the seller or the goods, as opposed to the estimate. Nearly
  // every card carries estimate flags ("no SSD listed"), so only these tint.
  const RISK = /^(low seller feedback|seller positive|sold )/;

  // A compact badge for one search-results card.
  function badge(brief) {
    const b = el("div", "lowball-badge");
    b.append(
      el("strong", null, `${num(brief.fne && brief.fne.p50)} FNE`),
      el("span", null, ` · ${brief.slots_as_listed != null && brief.slots_as_listed < brief.slots ? `${brief.slots_as_listed} of ` : ""}${brief.slots} slots · TCO ${money(brief.tco_per_fne)}/FNE · ${num(brief.watts_per_fne, 0)} W/FNE`),
    );
    if (brief.ceiling != null) {
      const under = brief.price != null && brief.price <= brief.ceiling;
      const c = el("div", under ? "lowball-under" : "lowball-over", `ceiling ${money(brief.ceiling)}${brief.price == null ? "" : under ? " ✓" : " ✗"}`);
      c.title = `The price at which this ties the ${brief.benchmark} benchmark per FNE over 3 years.`;
      b.append(c);
    }
    const flags = brief.flags || [];
    if (flags.length) {
      b.title = flags.join("\n");
      b.append(el("span", "lowball-nflags", ` · ${flags.length} flag${flags.length > 1 ? "s" : ""}`));
    }
    const risks = flags.filter((f) => RISK.test(f));
    if (risks.length) {
      b.classList.add("lowball-flagged");
      b.append(el("div", "lowball-risk", risks.join("; ")));
    }
    if (brief.cpu && brief.cpu.length) b.append(el("div", "lowball-cpu", brief.cpu.join(" / ")));
    return b;
  }

  return { el, itemId, panel, badge };
})();
