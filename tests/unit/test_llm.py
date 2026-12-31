import json

import httpx
import pytest

from premura.llm.client import LLMClient, LLMLimitReached, LLMUnavailable
from premura.llm.models import Message


@pytest.mark.asyncio
async def test_malformed_tool_arguments_are_rejected():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": None, "tool_calls": [{"id": "1", "function": {"name": "tool", "arguments": "[]"}}]}}
                ]
            },
        )
    )
    client = httpx.AsyncClient(transport=transport)
    llm = LLMClient("http://llama/v1", "model", 0.2, 100, client=client)
    with pytest.raises(LLMUnavailable):
        await llm.chat([Message(role="user", content="x")], [])

    await client.aclose()


@pytest.mark.parametrize(
    "choice",
    [
        {"message": {"content": "blocked"}, "finish_reason": "content_filter"},
        {},
    ],
)
@pytest.mark.asyncio
async def test_incomplete_model_responses_never_appear_successful(choice):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"choices": [choice]}))
    ) as http:
        client = LLMClient("http://fixture/v1", "fixture", 0, 100, client=http)
        with pytest.raises(LLMUnavailable):
            await client.chat([Message(role="user", content="fixture")], [])


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (
            400,
            {
                "error": {
                    "code": 400,
                    "message": "request (60040 tokens) exceeds the available context size (49152 tokens), try increasing it",
                    "type": "exceed_context_size_error",
                    "n_prompt_tokens": 60040,
                    "n_ctx": 49152,
                }
            },
            "Context size limit",
        ),
        (200, {"choices": [{"message": {"content": "unfinished"}, "finish_reason": "length"}]}, "output limit"),
    ],
)
@pytest.mark.asyncio
async def test_size_limits_of_the_server_are_distinct_from_other_failures(status, body, message):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))) as http:
        client = LLMClient("http://fixture/v1", "fixture", None, 100, client=http)
        with pytest.raises(LLMLimitReached, match=message):
            await client.chat([Message(role="user", content="fixture")], [])


@pytest.mark.parametrize("temperature", [None, 0.0])
@pytest.mark.asyncio
async def test_temperature_is_sent_only_when_configured(temperature):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "reply"}, "finish_reason": "stop"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        await LLMClient("http://fixture/v1", "fixture", temperature, 100, client=http).chat([], [])

    assert requests[0].get("temperature") == temperature
    assert ("temperature" in requests[0]) == (temperature is not None)
