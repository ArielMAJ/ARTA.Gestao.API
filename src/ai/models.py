"""
The models, behind one interface. The rest of the system doesn't know which provider
answers: Vercel AI Gateway, or Google straight away, by the Gemini API or Vertex AI.
"""

import asyncio
import base64
import json
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import Unavailable

oidc_token: ContextVar[str] = ContextVar("oidc_token", default="")
"""Each request on Vercel brings one, which opens the gateway without a key"""


@dataclass(frozen=True)
class File:
    mime: str
    data: bytes = field(repr=False)
    seconds: float | None = None
    """Of an audio"""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    signature: str | None = None
    """What Gemini thought before calling it, which has to go back as it came"""


@dataclass(frozen=True)
class Message:
    role: str
    """user, model or tool"""
    text: str = ""
    files: tuple[File, ...] = ()
    calls: tuple[ToolCall, ...] = ()
    answers: ToolCall | None = None
    """Which call this is the answer of"""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class Reply:
    text: str
    calls: tuple[ToolCall, ...]
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    milliseconds: int = 0
    used_fallback: bool = False
    wasted_usd: float = 0
    """Of the answers before this one that were of no use, and are paid too"""


NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}
Hear = Callable[[str | None], None]
"""Gets each piece of the text while it is written. `None` when it begins again"""


class ModelError(Exception):
    def __init__(self, reason: str, can_retry: bool, wasted: Reply | None = None):
        super().__init__(reason)
        self.can_retry = can_retry
        self.wasted = wasted


class NobodyAnswered(Unavailable):
    """With what it cost, for who writes it down. People don't see it."""

    def __init__(self, wasted_usd: float = 0):
        super().__init__(code="AI_UNAVAILABLE")
        self.wasted_usd = wasted_usd


def _finished(reply: Reply, has_ended: bool) -> Reply:
    """An answer that was cut can miss anything, so none of it is used"""
    if not has_ended:
        raise ModelError("too long", can_retry=True, wasted=reply)
    return reply


class Provider(Protocol):
    async def generate(
        self,
        model: str,
        system: str,
        messages: list[Message],
        schema: dict[str, Any] | None,
        tools: list[Tool],
        hear: Hear | None = None,
    ) -> Reply: ...


def estimate(input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * Config.AI_INPUT_PRICE + output_tokens * Config.AI_OUTPUT_PRICE
    ) / 1_000_000


class Gateway:
    """Vercel AI Gateway, with the format of OpenAI."""

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(timeout=Config.AI_TIMEOUT_SECONDS)

    @property
    def is_ready(self) -> bool:
        return bool(Config.AI_GATEWAY_API_KEY or oidc_token.get())

    async def generate(
        self, model, system, messages, schema, tools, hear=None
    ) -> Reply:
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                *map(self._message, messages),
            ],
            "max_tokens": Config.AI_MAX_OUTPUT_TOKENS,
        }
        if schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": schema},
            }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.schema,
                    },
                }
                for tool in tools
            ]
        if hear:
            body |= {"stream": True, "stream_options": {"include_usage": True}}
        key = Config.AI_GATEWAY_API_KEY or oidc_token.get()
        request = self._client.build_request(
            "POST",
            f"{Config.AI_GATEWAY_URL}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
        )
        try:
            response = await self._client.send(request, stream=bool(hear))
            try:
                if not response.is_success:
                    status = response.status_code
                    raise ModelError(
                        f"status {status}", status in (404, 408, 429) or status > 499
                    )
                written = (
                    await self._listen(response, hear) if hear else response.json()
                )
            finally:
                await response.aclose()
            return self._reply(model, written)
        except httpx.HTTPError as error:
            raise ModelError(type(error).__name__, can_retry=True) from None
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise ModelError("strange answer", can_retry=True) from None

    @staticmethod
    async def _listen(response: httpx.Response, hear: Hear) -> dict[str, Any]:
        """Puts the pieces together, as the answer that comes at once"""
        text, ended = "", ""
        calls: dict[int, dict[str, Any]] = {}
        whole: dict[str, Any] = {}
        async for line in response.aiter_lines():
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            piece = json.loads(line[5:])
            if "error" in piece:
                raise ModelError("stopped in the middle", can_retry=True)
            whole |= {key: piece[key] for key in ("model", "usage") if piece.get(key)}
            for choice in piece.get("choices") or ():
                ended = choice.get("finish_reason") or ended
                delta = choice.get("delta") or {}
                if said := delta.get("content"):
                    text += said
                    hear(said)
                for part in delta.get("tool_calls") or ():
                    call = calls.setdefault(
                        part.get("index", len(calls)),
                        {"id": "", "function": {"name": "", "arguments": ""}},
                    )
                    call["id"] = part.get("id") or call["id"]
                    if part.get("extra_content"):
                        call["extra_content"] = part["extra_content"]
                    function = part.get("function") or {}
                    call["function"]["name"] += function.get("name") or ""
                    call["function"]["arguments"] += function.get("arguments") or ""
        if not ended:
            raise ModelError("stopped in the middle", can_retry=True)
        if calls:
            # Gemini refuses its own call without what it thought. It has this value for
            # when that was lost on the way
            first = calls[min(calls)]
            first.setdefault("extra_content", NO_SIGNATURE)
        message = {"content": text, "tool_calls": [calls[key] for key in sorted(calls)]}
        return {**whole, "choices": [{"message": message, "finish_reason": ended}]}

    @staticmethod
    def _message(message: Message) -> dict[str, Any]:
        if message.answers:
            return {
                "role": "tool",
                "tool_call_id": message.answers.id,
                "content": message.text,
            }
        if message.role == "model":
            calls = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments),
                    },
                    **(
                        {
                            "extra_content": {
                                "google": {"thought_signature": call.signature}
                            }
                        }
                        if call.signature
                        else {}
                    ),
                }
                for call in message.calls
            ]
            return {
                "role": "assistant",
                "content": message.text or None,
                **({"tool_calls": calls} if calls else {}),
            }
        content: list[dict[str, Any]] = [{"type": "text", "text": message.text}]
        for file in message.files:
            url = f"data:{file.mime};base64,{base64.b64encode(file.data).decode()}"
            content.append(
                {"type": "image_url", "image_url": {"url": url}}
                if file.mime.startswith("image/")
                else {
                    "type": "file",
                    "file": {"filename": "audio", "file_data": url},
                }
            )
        return {"role": "user", "content": content if message.files else message.text}

    @staticmethod
    def _reply(model: str, body: dict[str, Any]) -> Reply:
        choice = body["choices"][0]
        message = choice["message"]
        # What it was writing when it was cut can't be read
        is_whole = choice.get("finish_reason") != "length"
        usage = body.get("usage") or {}
        used = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        cost = usage.get("cost")
        reply = Reply(
            text=message.get("content") or "",
            calls=tuple(
                ToolCall(
                    id=call["id"],
                    name=call["function"]["name"],
                    arguments=json.loads(call["function"]["arguments"] or "{}"),
                    signature=(call.get("extra_content") or {})
                    .get("google", {})
                    .get("thought_signature"),
                )
                for call in (message.get("tool_calls") or () if is_whole else ())
            ),
            model=body.get("model", model),
            input_tokens=used[0],
            output_tokens=used[1],
            cost_usd=float(cost) if cost is not None else estimate(*used),
        )
        return _finished(reply, is_whole)


class Gemini:
    """Google GenAI: the Gemini API with a key, or Vertex AI with the credentials of
    Google Cloud."""

    is_ready = True

    def __init__(self) -> None:
        from google import genai

        # Without a key, the library reads the settings of Vertex AI by itself
        self._client = genai.Client(
            **({"api_key": Config.GEMINI_API_KEY} if Config.GEMINI_API_KEY else {})
        )

    async def generate(
        self, model, system, messages, schema, tools, hear=None
    ) -> Reply:
        from google.genai import errors, types

        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=Config.AI_MAX_OUTPUT_TOKENS,
            response_mime_type="application/json" if schema else None,
            response_json_schema=schema,
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=tool.name,
                            description=tool.description,
                            parameters_json_schema=tool.schema,
                        )
                        for tool in tools
                    ]
                )
            ]
            if tools
            else None,
        )
        try:
            response = await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=model.removeprefix("google/"),
                    contents=[self._content(message) for message in messages],
                    config=config,
                ),
                Config.AI_TIMEOUT_SECONDS,
            )
        except errors.APIError as error:
            code = error.code or 500
            can_retry = code in (404, 408, 429) or code > 499
            raise ModelError(f"status {code}", can_retry) from None
        except (TimeoutError, httpx.HTTPError) as error:
            raise ModelError(type(error).__name__, can_retry=True) from None
        reply = self._reply(model, response)
        if hear and reply.text:
            hear(reply.text)
        return reply

    @staticmethod
    def _content(message: Message):
        from google.genai import types

        if message.answers:
            part = types.Part.from_function_response(
                name=message.answers.name, response={"result": message.text}
            )
            return types.Content(role="user", parts=[part])
        parts = [types.Part(text=message.text)] if message.text else []
        parts += [
            types.Part.from_bytes(data=file.data, mime_type=file.mime)
            for file in message.files
        ]
        parts += [
            types.Part(
                function_call=types.FunctionCall(name=call.name, args=call.arguments),
                thought_signature=base64.b64decode(call.signature)
                if call.signature
                else None,
            )
            for call in message.calls
        ]
        return types.Content(
            role="model" if message.role == "model" else "user", parts=parts
        )

    @staticmethod
    def _reply(model: str, response) -> Reply:
        candidates = response.candidates or []
        content = candidates[0].content if candidates else None
        parts = (content.parts if content else None) or []
        usage = response.usage_metadata
        used = (
            (usage.prompt_token_count or 0) if usage else 0,
            (
                (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
                if usage
                else 0
            ),
        )
        reply = Reply(
            text="".join(p.text for p in parts if p.text and not p.thought),
            calls=tuple(
                ToolCall(
                    id=part.function_call.id or f"call-{index}",
                    name=part.function_call.name,
                    arguments=dict(part.function_call.args or {}),
                    signature=base64.b64encode(part.thought_signature).decode()
                    if part.thought_signature
                    else None,
                )
                for index, part in enumerate(parts)
                if part.function_call
            ),
            model=model,
            input_tokens=used[0],
            output_tokens=used[1],
            cost_usd=estimate(*used),
        )
        reason = candidates[0].finish_reason if candidates else None
        return _finished(reply, getattr(reason, "name", reason) != "MAX_TOKENS")


_provider: Provider | None = None


def provider():
    global _provider
    if not _provider:
        _provider = Gemini() if Config.AI_PROVIDER == "gemini" else Gateway()
    return _provider


async def generate(
    system: str,
    messages: list[Message],
    *,
    schema: dict[str, Any] | None = None,
    tools: list[Tool] | None = None,
    model: str = "",
    hear: Hear | None = None,
) -> Reply:
    """Asks the model, and another one when the first can't answer now."""
    if not provider().is_ready:
        raise Unavailable(code="AI_UNAVAILABLE")
    began = time.monotonic()
    wasted = 0.0
    names = [model or Config.AI_MODEL]
    if not model and Config.AI_FALLBACK_MODEL:
        names.append(Config.AI_FALLBACK_MODEL)
    for index, name in enumerate(names):
        try:
            reply = await provider().generate(
                name, system, messages, schema, tools or [], hear
            )
        except ModelError as error:
            logger.error(f"Model {name} failed: {error}")
            wasted += error.wasted.cost_usd if error.wasted else 0
            if not error.can_retry:
                break
            if hear:
                hear(None)
            continue
        return Reply(
            **{
                **reply.__dict__,
                "milliseconds": round((time.monotonic() - began) * 1000),
                "used_fallback": index > 0,
                "wasted_usd": wasted,
            }
        )
    raise NobodyAnswered(wasted)
