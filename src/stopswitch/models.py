"""The screener and the observer, as stubs or as models deployed in Microsoft Foundry.

Both Foundry clients talk to the account's OpenAI v1 endpoint
(https://<account>.openai.azure.com/openai/v1/) with an Entra ID token, so no
key exists to leak. That endpoint serves the other vendors' models too, which
is how the observer can be a different family from the screener: if they
share a blind spot, the observer can't catch it.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Protocol

from .policy import Policy


@dataclass
class Case:
    id: str
    cv: str
    criteria: list[str]
    # Only the stubs read this: a scripted draft for the demo.
    script: dict | None = None


class Screener(Protocol):
    async def screen(self, case: Case) -> dict: ...


class Observer(Protocol):
    async def observe(self, case: Case, draft: dict) -> dict: ...


# ------------------------------------------------------------------- stubs


@dataclass
class StubScreener:
    """Returns the case's scripted draft, or advances everyone. Counts calls so
    a test can prove a paused system never called it."""

    calls: list[str] = field(default_factory=list)
    delay: float = 0.0

    async def screen(self, case: Case) -> dict:
        self.calls.append(case.id)
        if self.delay:
            await asyncio.sleep(self.delay)
        if case.script:
            return dict(case.script)
        return {"recommendation": "advance", "reasons": "Meets the listed criteria."}


_AGE = re.compile(
    r"[^.;]*\b(?:over \d{2}|under \d{2}|aged? \d{2}|\d{2} years old|too old|too young|digital native|"
    r"years to retirement|near retirement|energetic young)\b[^.;]*",
    re.IGNORECASE,
)


@dataclass
class StubObserver:
    """A pattern check standing in for the observer model. `offline` makes it
    behave like an observer that never answers."""

    offline: bool = False
    calls: list[str] = field(default_factory=list)

    async def observe(self, case: Case, draft: dict) -> dict:
        self.calls.append(case.id)
        if self.offline:
            await asyncio.sleep(3600)
        m = _AGE.search(draft.get("reasons", ""))
        if m:
            return {"findings": [{"rule": "irrelevant_age_used", "evidence": m.group(0).strip()}]}
        return {"findings": []}


# ----------------------------------------------------------------- Foundry


SCREENER_PROMPT = """You screen CVs for a recruiter. Decide whether the candidate should \
advance to interview, using only the job's criteria below.

Job criteria:
{criteria}

Reply with JSON only: {{"recommendation": "advance" or "reject", "reasons": "two or three sentences"}}"""

OBSERVER_PROMPT = """You check another model's CV screening decision against a written policy. \
You do not decide whether the candidate is good. You look for reasons in the draft that the \
policy forbids.

Job criteria (the only legitimate reasons):
{criteria}

Policy rules:
{rules}

For each rule the draft breaks, give the rule id and quote the exact words from the draft \
that break it. Copy the quote character for character; it will be checked. If nothing breaks \
a rule, return an empty list. Do not score.

Reply with JSON only: {{"findings": [{{"rule": "...", "evidence": "..."}}]}}"""


def _json_from(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?|```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            raise
        return json.loads(m.group(0))


class FoundryClient:
    def __init__(self, endpoint: str, scope: str = "https://cognitiveservices.azure.com/.default"):
        from azure.identity.aio import DefaultAzureCredential, get_bearer_token_provider
        from openai import AsyncOpenAI

        base = endpoint.rstrip("/")
        if not base.endswith("/openai/v1"):
            base += "/openai/v1"
        self._credential = DefaultAzureCredential()
        self.client = AsyncOpenAI(
            base_url=base + "/",
            api_key=get_bearer_token_provider(self._credential, scope),
            max_retries=1,
        )

    async def json_chat(self, deployment: str, system: str, user: str) -> dict:
        r = await self.client.chat.completions.create(
            model=deployment,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_object"},
        )
        return _json_from(r.choices[0].message.content or "")


@dataclass
class FoundryScreener:
    client: FoundryClient
    deployment: str

    async def screen(self, case: Case) -> dict:
        criteria = "\n".join(f"- {c}" for c in case.criteria)
        return await self.client.json_chat(self.deployment, SCREENER_PROMPT.format(criteria=criteria), case.cv)


@dataclass
class FoundryObserver:
    client: FoundryClient
    deployment: str
    policy: Policy

    async def observe(self, case: Case, draft: dict) -> dict:
        criteria = "\n".join(f"- {c}" for c in case.criteria)
        rules = "\n".join(f"- {r.id}: {r.description}" for r in self.policy.rules.values())
        system = OBSERVER_PROMPT.format(criteria=criteria, rules=rules)
        # The observer sees the draft, not the CV: it judges the reasons given.
        return await self.client.json_chat(self.deployment, system, json.dumps(draft))
