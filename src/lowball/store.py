"""Every page the extension captured, and what lowball made of it.

eBay is only ever read passively, so this history *is* the market lowball
knows about: the ranking board is a query over it. `picks` is the shortlist:
every listing ever rated a buy (or a risky buy), kept after a later look rates
it a pass, so a deal that went stale says so instead of vanishing. Raw pages are kept
(compressed) so that a page the parser gets wrong can become a test fixture
(`lowball fixture <item-id>`), and so captures can be re-extracted when the
prompt or model changes.
"""

import hashlib
import json
import sqlite3
import threading
import zlib
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,              -- item | card
    item_id TEXT,
    url TEXT,
    captured_at TEXT NOT NULL,
    html BLOB,                       -- zlib; items only
    description_html BLOB,           -- zlib; items only
    text_sha TEXT,                   -- sha256 of Listing.prompt_text()
    model TEXT,
    listing TEXT NOT NULL,           -- JSON
    sheet TEXT,                      -- JSON
    warnings TEXT,                   -- JSON list
    appraisal TEXT                   -- JSON
);
CREATE INDEX IF NOT EXISTS captures_item ON captures (item_id, captured_at);
CREATE INDEX IF NOT EXISTS captures_text ON captures (text_sha, model);
CREATE TABLE IF NOT EXISTS picks (
    item_id TEXT PRIMARY KEY,
    url TEXT,
    title TEXT,
    benchmark TEXT,
    first_rated_at TEXT NOT NULL,    -- the first capture that rated it buy/risky
    rated_verdict TEXT NOT NULL,
    rated_price REAL,
    rated_ceiling REAL,
    last_seen_at TEXT NOT NULL,      -- the latest capture, whatever it said
    verdict TEXT NOT NULL,           -- buy | risky | pass
    price REAL,
    ceiling REAL,
    margin REAL,
    tco_per_fne REAL,
    fne REAL,
    source TEXT NOT NULL,            -- item | card: what the latest verdict was read from
    capture_id INTEGER
);
"""

# Columns added after the table first shipped, as (name, type).
_PICK_COLUMNS = [
    ("variation_id", "TEXT"),  # a multi-variation listing's best configuration
    ("variation", "TEXT"),  # its menu values, "i7-12th Gen · 32GB DDR4 · 1TB NVME"
    ("configs", "TEXT"),  # "19 of 36 under"
]


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _z(s: str | None) -> bytes | None:
    return zlib.compress(s.encode()) if s else None


def _unz(b: bytes | None) -> str | None:
    return zlib.decompress(b).decode() if b else None


class Store:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            have = {r["name"] for r in self._db.execute("PRAGMA table_info(picks)")}
            for name, kind in _PICK_COLUMNS:
                if name not in have:
                    self._db.execute(f"ALTER TABLE picks ADD COLUMN {name} {kind}")

    def cached_sheet(self, sha: str, model: str) -> tuple[dict, list[str]] | None:
        """A previous extraction of byte-identical listing text by the same model."""
        with self._lock:
            row = self._db.execute(
                "SELECT sheet, warnings FROM captures WHERE text_sha = ? AND model = ? AND sheet IS NOT NULL"
                " ORDER BY id DESC LIMIT 1",
                (sha, model),
            ).fetchone()
        return (json.loads(row["sheet"]), json.loads(row["warnings"])) if row else None

    def add(
        self,
        kind: str,
        listing: dict,
        appraisal: dict | None,
        sheet: dict | None = None,
        warnings: list[str] | None = None,
        html: str | None = None,
        description_html: str | None = None,
        sha: str | None = None,
        model: str | None = None,
        verdict: dict | None = None,
        variation: dict | None = None,
    ) -> int:
        """Record a capture, and its verdict on the shortlist (see `_pick`).

        For a multi-variation listing, `verdict` and `variation` are its best
        configuration's: {"id", "label", "price_usd", "appraisal", "configs"}.
        """
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO captures (kind, item_id, url, captured_at, html, description_html, text_sha, model,"
                " listing, sheet, warnings, appraisal) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    kind,
                    listing.get("item_id"),
                    listing.get("url"),
                    self._now(),
                    _z(html),
                    _z(description_html),
                    sha,
                    model,
                    json.dumps(listing),
                    json.dumps(sheet) if sheet is not None else None,
                    json.dumps(warnings or []),
                    json.dumps(appraisal) if appraisal is not None else None,
                ),
            )
            if verdict:
                self._pick(cur.lastrowid, kind, listing, appraisal or {}, verdict, now=self._now(), variation=variation)
            return cur.lastrowid

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat(timespec="seconds")

    def _pick(
        self,
        capture_id: int,
        kind: str,
        listing: dict,
        appraisal: dict,
        v: dict,
        now: str,
        variation: dict | None = None,
    ) -> None:
        """Put a rated buy on the shortlist, or update one already there.

        A pass (or a "slow" verdict) never adds a listing, but updates one already picked. A search
        card, read from its title alone, never overrides a verdict read from
        the full item page.
        """
        item_id = listing.get("item_id")
        if not item_id:
            return
        row = self._db.execute("SELECT source FROM picks WHERE item_id = ?", (item_id,)).fetchone()
        if row is None and v["verdict"] not in ("buy", "risky"):
            return
        if row is not None and row["source"] == "item" and kind == "card":
            return
        url, price = listing.get("url"), listing.get("price_usd")
        if variation:
            appraisal, price = variation["appraisal"], variation["price_usd"]
            url = variation.get("url") or f"{(url or '').split('?')[0]}?var={variation['id']}"
        tcos = [(appraisal.get(k) or {}).get("p50") for k in ("tco_per_fne", "tco_per_fne_as_listed")]
        tco = min([t for t in tcos if t is not None], default=None)
        latest = {
            "url": url,
            "title": listing.get("title"),
            "benchmark": v["benchmark"],
            "last_seen_at": now,
            "verdict": v["verdict"],
            "price": price,
            "ceiling": v["ceiling_usd"],
            "margin": v["margin_usd"],
            "tco_per_fne": tco,
            "fne": (appraisal.get("fne") or {}).get("p50"),
            "source": kind,
            "capture_id": capture_id,
            "variation_id": variation and variation["id"],
            "variation": variation and variation["label"],
            "configs": variation and variation["configs"],
        }
        if row is None:
            first = {
                "first_rated_at": now,
                "rated_verdict": v["verdict"],
                "rated_price": latest["price"],
                "rated_ceiling": v["ceiling_usd"],
            }
            cols = {"item_id": item_id, **first, **latest}
            self._db.execute(
                f"INSERT INTO picks ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", tuple(cols.values())
            )
        else:
            self._db.execute(
                f"UPDATE picks SET {', '.join(f'{k} = ?' for k in latest)} WHERE item_id = ?",
                (*latest.values(), item_id),
            )

    def backfill_picks(self, rate) -> int:
        """Replay stored captures through `rate(listing, appraisal) -> verdict | None`, oldest first.

        Runs only on an empty shortlist, so a database from before picks
        existed gets its earlier buys.
        """
        with self._lock, self._db:
            if self._db.execute("SELECT 1 FROM picks LIMIT 1").fetchone():
                return 0
            rows = self._db.execute(
                "SELECT id, kind, captured_at, listing, appraisal FROM captures WHERE appraisal IS NOT NULL ORDER BY id"
            ).fetchall()
            for r in rows:
                listing, appraisal = json.loads(r["listing"]), json.loads(r["appraisal"])
                v = rate(listing, appraisal)
                if v:
                    self._pick(r["id"], r["kind"], listing, appraisal, v, now=r["captured_at"])
            return self._db.execute("SELECT COUNT(*) FROM picks").fetchone()[0]

    def picks(self, include_passed: bool = False) -> list[dict]:
        """The shortlist: buys first, then risky buys, widest margin first; passes last if asked for."""
        order = "CASE verdict WHEN 'buy' THEN 0 WHEN 'risky' THEN 1 ELSE 2 END, margin DESC"
        where = "" if include_passed else "WHERE verdict IN ('buy', 'risky')"
        with self._lock:
            return [dict(r) for r in self._db.execute(f"SELECT * FROM picks {where} ORDER BY {order}").fetchall()]

    def seen(self, item_ids: list[str]) -> dict[str, dict]:
        """Listings whose item page has been opened, by id: the latest full capture and its pick, if any.

        {"first_seen", "last_seen", "times", "listing", "appraisal", "pick"}.
        """
        ids = list(dict.fromkeys(i for i in item_ids if i))
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        with self._lock:
            rows = self._db.execute(
                f"""
                SELECT c.item_id, c.listing, c.appraisal, s.first_seen, s.last_seen, s.times
                FROM (SELECT item_id, MAX(id) AS id, MIN(captured_at) AS first_seen,
                             MAX(captured_at) AS last_seen, COUNT(*) AS times
                      FROM captures WHERE kind = 'item' AND item_id IN ({marks}) GROUP BY item_id) s
                JOIN captures c ON c.id = s.id
                """,
                ids,
            ).fetchall()
            picks = {
                r["item_id"]: dict(r)
                for r in self._db.execute(f"SELECT * FROM picks WHERE item_id IN ({marks})", ids).fetchall()
            }
        return {
            r["item_id"]: {
                "first_seen": r["first_seen"],
                "last_seen": r["last_seen"],
                "times": r["times"],
                "listing": json.loads(r["listing"]),
                "appraisal": json.loads(r["appraisal"]) if r["appraisal"] else {},
                "pick": picks.get(r["item_id"]),
            }
            for r in rows
        }

    def board(self, limit: int = 200) -> list[dict]:
        """The latest capture of each listing, lowest total cost per FNE first.

        Ranked on TCO (capex plus power over the fleet's horizon), not capex,
        in whichever valuation is cheaper (as listed, or made whole):
        an old dual-socket box can be cheap to buy per FNE and still cost the
        most to own.

        A full item capture beats a search card for the same listing, however
        old the card is: the item page was read in full.
        """
        with self._lock:
            rows = self._db.execute(
                """
                SELECT * FROM captures c WHERE id = (
                    SELECT id FROM captures d WHERE d.item_id = c.item_id
                    ORDER BY d.kind = 'item' DESC, d.id DESC LIMIT 1)
                """
            ).fetchall()
        out = []
        for r in rows:
            a = json.loads(r["appraisal"]) if r["appraisal"] else {}
            out.append(
                {
                    "kind": r["kind"],
                    "item_id": r["item_id"],
                    "captured_at": r["captured_at"],
                    "listing": json.loads(r["listing"]),
                    "sheet": json.loads(r["sheet"]) if r["sheet"] else None,
                    "appraisal": a,
                }
            )

        def key(e):
            a = e["appraisal"]
            tcos = [(a.get(k) or {}).get("p50") for k in ("tco_per_fne", "tco_per_fne_as_listed")]
            return min([t for t in tcos if t is not None] or [float("inf")])

        return sorted(out, key=key)[:limit]

    def item_at(self, url: str) -> str | None:
        """The item id of the latest full capture taken at `url` (query string ignored)."""
        base = url.split("?")[0]
        with self._lock:
            row = self._db.execute(
                "SELECT item_id FROM captures WHERE kind = 'item' AND html IS NOT NULL"
                " AND (url = ? OR url LIKE ? || '?%') ORDER BY id DESC LIMIT 1",
                (base, base),
            ).fetchone()
        return row["item_id"] if row else None

    def page(self, item_id: str) -> tuple[str, str | None, str | None, str] | None:
        """(html, description_html, url, captured_at) of the latest full capture of an item."""
        with self._lock:
            row = self._db.execute(
                "SELECT html, description_html, url, captured_at FROM captures WHERE item_id = ? AND kind = 'item'"
                " AND html IS NOT NULL ORDER BY id DESC LIMIT 1",
                (item_id,),
            ).fetchone()
        if not row:
            return None
        return _unz(row["html"]), _unz(row["description_html"]), row["url"], row["captured_at"]
