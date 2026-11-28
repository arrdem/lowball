"""Listing text -> build sheet, via any OpenAI-compatible chat endpoint.

llama-server, Ollama's /v1 and vLLM all accept `response_format` with a
JSON schema, so the model's output is constrained to a build sheet plus an
`evidence` quote per field. `ground()` then drops any field whose quote is not
actually in the listing: the model may transcribe, never invent.
"""

import json
import re
from dataclasses import dataclass
from importlib.resources import files

import httpx

from lowball.buildsheet import BuildSheet, Drive


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


_EVIDENCED = [
    "cpu",
    "cpu_count",
    "ram_gb",
    "ram_type",
    "ram_registered",
    "nic_gbps",
    "drives",
    "psu_count",
    "form_factor",
    "condition",
    "missing",
]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [*_EVIDENCED, "evidence"],
    "properties": {
        "cpu": _nullable({"type": "string"}),
        "cpu_count": _nullable({"type": "integer"}),
        "ram_gb": _nullable({"type": "number"}),
        "ram_type": _nullable({"enum": ["ddr2", "ddr3", "ddr4", "ddr5"]}),
        "ram_registered": _nullable({"type": "boolean"}),
        "nic_gbps": _nullable({"type": "number"}),
        "drives": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "size_gb", "count"],
                "properties": {
                    "kind": {"enum": ["nvme", "ssd", "hdd", "unknown"]},
                    "size_gb": _nullable({"type": "number"}),
                    "count": {"type": "integer"},
                },
            },
        },
        "psu_count": _nullable({"type": "integer"}),
        "form_factor": _nullable({"enum": ["1u", "2u", "4u", "tower", "sff", "mini", "blade"]}),
        "condition": _nullable({"enum": ["tested", "untested", "as-is", "parts"]}),
        "missing": {"type": "array", "items": {"type": "string"}},
        "evidence": {
            "type": "object",
            "additionalProperties": False,
            "required": _EVIDENCED,
            "properties": {k: _nullable({"type": "string"}) for k in _EVIDENCED},
        },
    },
}


@dataclass
class LlmConfig:
    base_url: str = "http://localhost:11434/v1"
    model: str = "qwen3.8:27b"
    api_key: str | None = None
    # Extraction is transcription, not reasoning. On qwen3.8 a zero budget
    # took 3s against 20s at 512 and 131s uncapped, with equal output; the
    # grounding check, not the model's deliberation, is what keeps it honest.
    reasoning_budget: int | None = 0
    timeout_s: float = 180.0


def _fold(s: str) -> str:
    return " ".join(re.sub(r"[^\w.%/+-]+", " ", s.casefold()).split())


def _quoted(quote: str, hay: str) -> bool:
    """Whether a quote is verbatim in the folded listing text.

    Models elide ("no RAM included. ... outer rails not included."): a quote
    split on "..." or "…" counts when every piece appears, in order.
    """
    pos = 0
    for piece in re.split(r"\s*(?:\.\.\.|…)\s*", quote):
        folded = _fold(piece)
        if not folded:
            continue
        at = hay.find(folded, pos)
        if at < 0:
            return False
        pos = at + len(folded)
    return pos > 0


def _empty(v) -> bool:
    return v is None or v == [] or v == ""


def ground(data: dict, source: str) -> tuple[BuildSheet, list[str]]:
    """Keep only fields whose evidence quote appears in the listing text.

    Matching is case- and punctuation-insensitive: models re-case "V4" and
    drop a colon, which is transcription, not invention.
    """
    hay = _fold(source)
    evidence = data.get("evidence") or {}
    kept, warnings = {"evidence": {}}, []
    for k in _EVIDENCED:
        v = data.get(k)
        if _empty(v):
            continue
        quote = evidence.get(k)
        if not quote or not _quoted(quote, hay):
            why = "no quote given" if not quote else f"quote {quote!r} is not in the listing"
            warnings.append(f"ignored {k}={v!r} from the model: {why}")
            continue
        kept[k] = v
        kept["evidence"][k] = quote
    kept["drives"] = [Drive(**d) for d in kept.get("drives", [])]
    return BuildSheet(**kept), warnings


def _request(text: str, cfg: LlmConfig) -> dict:
    body = {
        "model": cfg.model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": (files("lowball") / "prompts" / "extract.md").read_text()},
            {"role": "user", "content": text},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "build_sheet", "strict": True, "schema": SCHEMA},
        },
    }
    if cfg.reasoning_budget is not None:
        body["reasoning_budget_tokens"] = cfg.reasoning_budget
    return body


def _parse(resp: httpx.Response) -> dict:
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    return json.loads(content)


def _headers(cfg: LlmConfig) -> dict:
    return {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}


async def extract(text: str, cfg: LlmConfig, client: httpx.AsyncClient) -> tuple[BuildSheet, list[str]]:
    resp = await client.post(
        f"{cfg.base_url.rstrip('/')}/chat/completions",
        json=_request(text, cfg),
        headers=_headers(cfg),
        timeout=cfg.timeout_s,
    )
    return ground(_parse(resp), text)
