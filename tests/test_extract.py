import asyncio
import json

import httpx

from lowball.extract import SCHEMA, LlmConfig, extract, ground

SOURCE = """TITLE: Dell R730 2x E5-2680 V4 128GB
ITEM SPECIFICS:
Number of Processors: 2
DESCRIPTION:
Tested and working. No rails."""


def _answer(**kw):
    base = {k: None for k in SCHEMA["required"]}
    base.update(drives=[], missing=[], evidence={k: None for k in SCHEMA["properties"]["evidence"]["required"]})
    base.update(kw)
    return base


def test_ground_keeps_quoted_fields_case_insensitively():
    data = _answer(
        cpu="Intel Xeon E5-2680 v4",
        cpu_count=2,
        condition="tested",
        missing=["rails"],
        evidence={
            "cpu": "e5-2680 v4",
            "cpu_count": "Number of Processors 2",
            "condition": "Tested and working",
            "missing": "No rails.",
        },
    )
    sheet, warnings = ground(data, SOURCE)
    assert warnings == []
    assert (sheet.cpu, sheet.cpu_count, sheet.condition, sheet.missing) == (
        "Intel Xeon E5-2680 v4",
        2,
        "tested",
        ["rails"],
    )


def test_ground_drops_invented_fields():
    data = _answer(
        cpu="Intel Xeon E5-2680 v4",
        ram_gb=256,
        nic_gbps=10,
        evidence={"cpu": "E5-2680 V4", "ram_gb": "256GB RAM", "nic_gbps": None},
    )
    sheet, warnings = ground(data, SOURCE)
    assert sheet.cpu == "Intel Xeon E5-2680 v4"
    assert sheet.ram_gb is None and sheet.nic_gbps is None
    assert len(warnings) == 2 and all(w.startswith("dropped ") for w in warnings)


def test_extract_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        content = json.dumps(_answer(cpu_count=2, evidence={"cpu_count": "Number of Processors: 2"}))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await extract(SOURCE, LlmConfig(base_url="http://llm/v1/", api_key="tok"), client)

    sheet, warnings = asyncio.run(run())
    assert sheet.cpu_count == 2 and warnings == []
    assert seen["url"] == "http://llm/v1/chat/completions"
    assert seen["auth"] == "Bearer tok"
    body = seen["body"]
    assert body["reasoning_budget_tokens"] == 0
    assert body["response_format"]["json_schema"]["strict"] is True
    assert "transcriber" in body["messages"][0]["content"]
    assert body["messages"][1]["content"] == SOURCE
