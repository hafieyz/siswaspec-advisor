"""Every model call carries an output limit, so a student who talks the model
into an off-topic essay can't run up the bill with one long reply."""
import asyncio

from advisor.config import ModelConfig, load_settings
from advisor.llm import OpenAICompatibleModel


class FakeCompletions:
    def __init__(self):
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs

        async def empty():
            if False:
                yield None
        return empty()


def call_with(cfg):
    model = OpenAICompatibleModel.__new__(OpenAICompatibleModel)  # skip the real client
    model.cfg = cfg
    completions = FakeCompletions()
    model._client = type('C', (), {'chat': type('Ch', (), {'completions': completions})()})()

    async def drain():
        async for _ in model.stream([{'role': 'user', 'content': 'hi'}], []):
            pass
    asyncio.run(drain())
    return completions.kwargs


def cfg(**kw):
    return ModelConfig(base_url='http://x', model='m', api_key='k', usd_per_m_input=0, usd_per_m_output=0, **kw)


def test_every_call_has_an_output_limit():
    assert call_with(cfg())['max_tokens'] == 600


def test_output_limit_comes_from_config(monkeypatch):
    monkeypatch.setenv('MAX_REPLY_TOKENS', '350')
    s = load_settings()
    assert s.primary.max_reply_tokens == 350 and s.backup.max_reply_tokens == 350
    assert call_with(s.primary)['max_tokens'] == 350
