"""Model access: one OpenAI-compatible streaming client, with failover.

The agent only sees the `ChatModel` interface:
    stream(messages, tools) -> async iterator of
        TextDelta(text) | ToolCalls(calls) | Usage(cost_usd, model)

Tests replace it with a scripted fake at exactly this boundary.

Failover rule (spec): if the primary errors or times out BEFORE any text has
streamed, the same request is retried on the backup. If text has already
streamed, the error is raised as `Interrupted`, so the run ends with an error
event and the student is offered a retry, instead of getting half an answer
from one model glued to a different answer from another.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import AsyncIterator, Protocol, Union

from .config import ModelConfig

log = logging.getLogger('advisor.llm')


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCalls:
    # [{'id': str, 'name': str, 'arguments': str (JSON)}]
    calls: list[dict]


@dataclass(frozen=True)
class Usage:
    cost_usd: float
    model: str
    failover: bool = False


Chunk = Union[TextDelta, ToolCalls, Usage]


class ModelUnavailable(Exception):
    """No model could answer (all configured models failed before streaming)."""


class Interrupted(Exception):
    """A model failed after it had started streaming text."""


class ChatModel(Protocol):
    def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[Chunk]: ...


class OpenAICompatibleModel:
    def __init__(self, cfg: ModelConfig, timeout: float):
        from openai import AsyncOpenAI  # imported lazily so tests never need it
        self.cfg = cfg
        self._client = AsyncOpenAI(base_url=cfg.base_url, api_key=cfg.api_key,
                                   timeout=timeout, max_retries=0)

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[Chunk]:
        resp = await self._client.chat.completions.create(
            model=self.cfg.model, messages=messages, tools=tools or None,
            temperature=0.3, max_tokens=self.cfg.max_reply_tokens,
            stream=True, stream_options={'include_usage': True},
        )
        calls: dict[int, dict] = {}
        usage = None
        async for chunk in resp:
            if getattr(chunk, 'usage', None):
                usage = chunk.usage
            for choice in chunk.choices or []:
                delta = choice.delta
                if getattr(delta, 'content', None):
                    yield TextDelta(delta.content)
                for tc in getattr(delta, 'tool_calls', None) or []:
                    slot = calls.setdefault(tc.index, {'id': '', 'name': '', 'arguments': ''})
                    if tc.id:
                        slot['id'] = tc.id
                    if tc.function and tc.function.name:
                        slot['name'] += tc.function.name
                    if tc.function and tc.function.arguments:
                        slot['arguments'] += tc.function.arguments
        if calls:
            yield ToolCalls([calls[i] for i in sorted(calls)])
        cost = 0.0
        if usage:
            cost = (usage.prompt_tokens * self.cfg.usd_per_m_input
                    + usage.completion_tokens * self.cfg.usd_per_m_output) / 1_000_000
        yield Usage(cost_usd=cost, model=self.cfg.model)


class FailoverModel:
    def __init__(self, primary: ChatModel, backup: ChatModel | None):
        self.primary = primary
        self.backup = backup

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[Chunk]:
        chain = [(self.primary, False)] + ([(self.backup, True)] if self.backup else [])
        last_err: Exception | None = None
        for model, is_backup in chain:
            streamed_text = False
            try:
                async for chunk in model.stream(messages, tools):
                    if isinstance(chunk, TextDelta):
                        streamed_text = True
                    if isinstance(chunk, Usage) and is_backup:
                        chunk = Usage(chunk.cost_usd, chunk.model, failover=True)
                    yield chunk
                return
            except Exception as err:
                if streamed_text:
                    log.warning('model failed mid-stream: %s', type(err).__name__)
                    raise Interrupted() from err
                log.warning('model failed before streaming (%s), %s', type(err).__name__,
                            'no backup left' if is_backup or not self.backup else 'trying backup')
                last_err = err
        raise ModelUnavailable() from last_err


def build_model(primary: ModelConfig, backup: ModelConfig, timeout: float) -> ChatModel:
    p = OpenAICompatibleModel(primary, timeout) if primary.configured else None
    b = OpenAICompatibleModel(backup, timeout) if backup.configured else None
    if p is None and b is None:
        raise RuntimeError('no model configured: set PRIMARY_API_KEY')
    return FailoverModel(p or b, b if p else None)


def parse_args(raw: str) -> dict:
    try:
        v = json.loads(raw or '{}')
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        return {}
