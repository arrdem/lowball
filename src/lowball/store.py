"""Every page the extension captured, and what lowball made of it.

eBay is only ever read passively, so this history *is* the market lowball
knows about: the ranking board is a query over it. Raw pages are kept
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
"""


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
    ) -> int:
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO captures (kind, item_id, url, captured_at, html, description_html, text_sha, model,"
                " listing, sheet, warnings, appraisal) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    kind,
                    listing.get("item_id"),
                    listing.get("url"),
                    datetime.now(UTC).isoformat(timespec="seconds"),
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
            return cur.lastrowid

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

    def page(self, item_id: str) -> tuple[str, str | None, str | None] | None:
        """(html, description_html, url) of the latest full capture of an item."""
        with self._lock:
            row = self._db.execute(
                "SELECT html, description_html, url FROM captures WHERE item_id = ? AND kind = 'item'"
                " AND html IS NOT NULL ORDER BY id DESC LIMIT 1",
                (item_id,),
            ).fetchone()
        return (_unz(row["html"]), _unz(row["description_html"]), row["url"]) if row else None
