// Shared by the item and search content scripts. Everything is built with
// DOM calls and textContent; nothing from the service is parsed as HTML.

const lowball = (() => {
  const money = (v) => (v == null ? "—" : `$${Math.round(v).toLocaleString()}`);
  const num = (v, d = 2) => (v == null ? "—" : v.toFixed(d));
  const BUYS = ["buy", "risky"];
  // A slot's speed against one of the fleet's own: ×1.00 is a 5700G node's slot.
  const speed = (a) => {
    const v = a.slot_speed && typeof a.slot_speed === "object" ? a.slot_speed.p50
      : a.slot_speed != null ? a.slot_speed
      : a.fne_per_slot != null ? (a.fne_per_slot.p50 != null ? a.fne_per_slot.p50 : a.fne_per_slot) * 8 : null;
    return v == null ? "—" : `×${v.toFixed(2)}`;
  };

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

  // The panel's wording ships with the extension, the numbers with the service:
  // a stale extension shows old text over new numbers, so say so.
  function staleness(result) {
    const mine = browser.runtime.getManifest().version;
    if (!result || !result.extension || result.extension === mine) return null;
    return `This extension is ${mine}; the lowball service expects ${result.extension}. ` +
      "Rebuild and reload the extension (about:debugging) to see this listing as the service means it.";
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
        const stale = staleness(result);
        if (stale) rows.push(el("div", "lowball-starved", stale));
        if (!a.fne) {
          rows.push(el("div", "lowball-status", "Not scored."));
        } else {
          rows.push(el("div", "lowball-fne", `${num(a.fne.p50)} FNE`));
          rows.push(el("div", "lowball-sub", `P10–P90 ${num(a.fne.p10)}–${num(a.fne.p90)} fleet nodes, made whole`));
          if (a.fne_as_listed && a.slots_as_listed && a.cpu_slots && a.slots_as_listed.p50 < a.cpu_slots.p50) {
            const starved = a.slots_as_listed.p50 < a.cpu_slots.p50 / 2;
            rows.push(el("div", starved ? "lowball-starved" : "lowball-sub",
              `${num(a.fne_as_listed.p50)} FNE as listed: its RAM runs ${a.slots_as_listed.p50} of ${a.cpu_slots.p50} slots`));
          }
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
          const vars = result.variations || [];
          if (vars.length) {
            const head = vars.find((x) => x.id === result.headline_variation) || vars[0];
            const under = vars.filter((x) => x.verdict && BUYS.includes(x.verdict.verdict)).length;
            rows.push(el("div", "lowball-sub",
              `${head === vars[0] ? "Best" : "Selected"} of ${vars.length} configurations (${under} under the ceiling): ${head.label}`));
          }
          const v = result.verdict;
          if (v && v.verdict === "slow") {
            const slow = el("div", "lowball-starved", `Slow slots: ${v.reason}. Not a buy at any price.`);
            rows.push(slow);
          } else if (v && BUYS.includes(v.verdict)) {
            const pick = el("div", v.verdict === "buy" ? "lowball-pick" : "lowball-pick lowball-pick-risky",
              `${v.verdict === "buy" ? "Saved to picks" : "Saved to picks as risky"}: ${vars.length ? "the best configuration is " : ""}${money(v.margin_usd)} under the ceiling`);
            pick.title = v.risks.length ? v.risks.join("\n") : "Listed at /picks on the lowball service.";
            rows.push(pick);
          }
          add("TCO / FNE", range(a.tco_per_fne, money));
          const ramLimited = a.slots_as_listed && a.cpu_slots && a.slots_as_listed.p50 < a.cpu_slots.p50;
          if (ramLimited && a.tco_per_fne_as_listed) add("…as listed", range(a.tco_per_fne_as_listed, money));
          if (a.cpu_slots) {
            const listed = a.slots_as_listed && a.slots_as_listed.p50 < a.cpu_slots.p50 ? `${a.slots_as_listed.p50} of ` : "";
            const sp = a.slot_speed;
            add("slots", `${listed}${a.cpu_slots.p50}, each ${speed(a)} a fleet slot` +
              (sp && sp.p10 != null && sp.p10 !== sp.p90 ? ` (${num(sp.p10)}–${num(sp.p90)})` : ""));
          }
          add("$ / slot", range(a.usd_per_slot, money));
          add("W / FNE", range(a.watts_per_fne, (v) => num(v, 0)));
          add("power / yr", range(a.annual_power_usd, money));
          add("made whole", range(a.capex_usd, money));
          const ref = a.reference || {};
          if (ref.watts_load) add("fleet node", `${ref.watts_load} W, ${money(ref.annual_power_usd)}/yr`);
          rows.push(dl);
        }
        const vars = result.variations || [];
        if (vars.length > 1) {
          const table = el("table", "lowball-vars");
          for (const x of vars.slice(0, 8)) {
            const ok = x.verdict && BUYS.includes(x.verdict.verdict);
            const tr = el("tr", x.id === result.headline_variation ? "lowball-head-var" : null);
            const m = x.verdict && x.verdict.margin_usd;
            const margin = el("td", x.verdict ? (ok ? "lowball-under" : "lowball-over") : null,
              m == null ? "—" : `${m < 0 ? "−" : "+"}${money(Math.abs(m))}${ok ? " ✓" : " ✗"}`);
            if (x.ceiling != null) margin.title = `ceiling ${money(x.ceiling)}`;
            tr.append(el("td", null, x.label), el("td", null, money(x.price)), margin);
            table.append(tr);
          }
          rows.push(table);
          if (vars.length > 8) rows.push(el("div", "lowball-sub", `…and ${vars.length - 8} more, each with less margin`));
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
  const RISK = /^(low seller feedback|seller positive|sold |RAM-starved)/;

  // A compact badge for one search-results card.
  const signed = (v) => `${v < 0 ? "−" : "+"}${money(Math.abs(v))}`;

  // What opening the item page concluded: it outranks the title-only guess.
  function seenLine(s, price) {
    const day = (s.at || "").slice(0, 10);
    const verdict = s.verdict || "seen";
    let text = s.picked ? `on picks · ${verdict}` : `seen ${day} · ${verdict}`;
    if (s.margin_usd != null) text += ` ${signed(s.margin_usd)} vs ${money(s.ceiling)} ceiling`;
    if (s.variation) text += ` (best: ${s.variation})`;
    else if (s.price != null && price != null && Math.abs(s.price - price) >= 1) text += ` (was ${money(s.price)})`;
    const d = el("div", `lowball-seen-line lowball-seen-${verdict}`, text);
    d.title = `Item page opened ${s.times} time${s.times > 1 ? "s" : ""}, last ${day}.`;
    return d;
  }

  function badge(brief) {
    const b = el("div", "lowball-badge");
    const seen = brief.seen;
    if (seen) {
      b.classList.add("lowball-seen", `lowball-seen-${seen.verdict || "seen"}`);
      b.append(seenLine(seen, brief.price));
    }
    if (brief.fne) b.append(
      el("strong", null, `${num(brief.fne && brief.fne.p50)} FNE`),
      el("span", null, ` · ${brief.slots_as_listed != null && brief.slots_as_listed < brief.slots ? `${brief.slots_as_listed} of ` : ""}${brief.slots} slots at ${speed(brief)} · TCO ${money(brief.tco_per_fne)}/FNE · ${num(brief.watts_per_fne, 0)} W/FNE`),
    );
    if (brief.ceiling != null && !(seen && seen.ceiling != null)) {
      const v = brief.verdict;
      const slow = v && v.verdict === "slow";
      const under = !slow && brief.price != null && brief.price <= brief.ceiling;
      const c = el("div", under ? "lowball-under" : "lowball-over",
        slow ? `slow slots ✗ (${v.reason})` : `ceiling ${money(brief.ceiling)}${brief.price == null ? "" : under ? " ✓" : " ✗"}`);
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

  return { el, itemId, panel, badge, staleness };
})();
