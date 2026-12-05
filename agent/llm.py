"""
LLM layer for the LangGraph agent (Week 3): Groq free tier  ->  local Ollama  ->  deterministic offline.

Design rule ("LLM advises, code decides"):
  * The LLM only drafts the Plan-and-Solve plan and the human-readable explanation.
  * Quota / policy / ZK decisions are taken by deterministic Python (policy gate + smart contract).
  * Every LLM answer is validated with Pydantic; any network/JSON/validation error silently falls back to the
    deterministic provider, so the graph never fails because a free API is rate-limited or offline.

Env: LLM_PROVIDER=auto|groq|ollama|offline  GROQ_API_KEY  GROQ_MODEL  OLLAMA_BASE_URL  OLLAMA_MODEL
"""
from __future__ import annotations

import json
import logging
import os
from typing import List, Optional

import requests
from pydantic import BaseModel, Field, ValidationError

try:
    import env_loader  # noqa: F401  (loads .env / .env.local from the project root)
except ImportError:  # pragma: no cover
    pass

log = logging.getLogger("tunisovereign.llm")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# llama-3.3-70b-versatile was shut down on Groq on 2026-08-16 (-> 404). See https://console.groq.com/docs/deprecations
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_OLLAMA_MODEL = "llama3.2"


class AgentPlan(BaseModel):
    """Plan-and-Solve output, validated before it is trusted."""
    steps: List[str] = Field(min_length=1, max_length=8)
    risk_level: str = Field(pattern="^(LOW|MEDIUM|CRITICAL)$")
    rationale: str = Field(max_length=600)


class LLMProvider:
    name = "base"

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:  # pragma: no cover
        raise NotImplementedError


class GroqProvider(LLMProvider):
    name = "groq"

    def __init__(self, api_key: str, model: Optional[str] = None, timeout: float = 20.0):
        self.api_key, self.timeout = api_key, timeout
        self.model = model or os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        body = {"model": self.model, "temperature": 0.1,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = "low"     # reasoning models: keep latency / free-tier tokens low
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = requests.post(GROQ_URL, json=body, timeout=self.timeout,
                          headers={"Authorization": f"Bearer {self.api_key}"})
        if not r.ok:  # show Groq's own message (e.g. "model decommissioned", "invalid api key", rate limit)
            raise requests.HTTPError(f"Groq HTTP {r.status_code} (model={self.model}): {r.text[:300]}", response=r)
        return r.json()["choices"][0]["message"]["content"]


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, base_url: str, model: Optional[str] = None, timeout: float = 60.0):
        self.base_url, self.timeout = base_url.rstrip("/"), timeout
        self.model = model or os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        body = {"model": self.model, "stream": False, "options": {"temperature": 0.1},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if json_mode:
            body["format"] = "json"
        r = requests.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        r.raise_for_status()
        return r.json()["message"]["content"]


class DeterministicProvider(LLMProvider):
    """Zero-dependency fallback: produces the same structure with templates (also used by the tests)."""
    name = "deterministic-offline"

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        if json_mode:
            ctx = json.loads(user)
            sev = ctx.get("severity", "LOW")
            steps = ["Verify GS1 GTIN checksum and custody zone",
                     "Query PCT policy (MCP) and quantify the thermal excursion"]
            steps.append("Compute emergency rebalancing via MCP tool" if sev == "CRITICAL"
                         else "Compute quota allocation via MCP tool")
            steps += ["Gate the allocation against the authorized quota",
                      "Commit (salted SHA-256) and anchor on TuniSovereignLedger"]
            return json.dumps({"steps": steps, "risk_level": sev if sev in ("LOW", "MEDIUM", "CRITICAL") else "LOW",
                               "rationale": f"Rule-based plan for a {sev} case ({ctx.get('anomaly_type', 'n/a')})."})
        return user


def _placeholder(key: str) -> bool:
    return (not key) or "your_free_groq" in key or key.endswith("_here")


def get_llm(preferred: Optional[str] = None) -> LLMProvider:
    mode = (preferred or os.getenv("LLM_PROVIDER", "auto")).lower()
    groq_key = os.getenv("GROQ_API_KEY", "")
    if mode in ("groq", "auto") and not _placeholder(groq_key):
        return GroqProvider(groq_key)
    if mode == "ollama" or (mode == "auto" and os.getenv("OLLAMA_BASE_URL") and _ollama_up()):
        return OllamaProvider(os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
    return DeterministicProvider()


def _ollama_up() -> bool:
    try:
        return requests.get(os.environ["OLLAMA_BASE_URL"].rstrip("/") + "/api/tags", timeout=0.7).ok
    except Exception:
        return False


PLAN_SYSTEM = (
    "You are the planning module of PharmaSovereign-TN, an auditor for Tunisian subsidized-medicine cold chains "
    "(PCT). Reply ONLY with JSON: {\"steps\": [<=6 short strings], \"risk_level\": \"LOW|MEDIUM|CRITICAL\", "
    "\"rationale\": \"<=2 sentences\"}. You propose; deterministic code enforces quotas."
)
EXPLAIN_SYSTEM = (
    "You are PharmaSovereign-TN. Write a 2-sentence audit summary in English for a PCT regional auditor. "
    "Use only the facts given; do not invent numbers."
)


def make_plan(llm: LLMProvider, context: dict) -> tuple[AgentPlan, str]:
    """Plan-and-Solve step. Returns (plan, provider_actually_used)."""
    try:
        raw = llm.complete(PLAN_SYSTEM, json.dumps(context, default=str), json_mode=True)
        return AgentPlan.model_validate_json(raw), llm.name
    except (requests.RequestException, ValueError, KeyError, ValidationError) as exc:
        log.warning("LLM plan failed (%s: %s) -> deterministic fallback", type(exc).__name__, exc)
        fb = DeterministicProvider()
        return AgentPlan.model_validate_json(fb.complete(PLAN_SYSTEM, json.dumps(context, default=str), True)), \
            f"{fb.name} (fallback from {llm.name})"


def explain(llm: LLMProvider, facts: dict, template_text: str) -> tuple[str, str]:
    """Short narrative; the deterministic template is the fallback and also the audit-grade record."""
    if isinstance(llm, DeterministicProvider):
        return template_text, llm.name
    try:
        text = llm.complete(EXPLAIN_SYSTEM, json.dumps(facts, default=str)).strip()
        if not text:
            raise ValueError("empty completion")
        return text, llm.name
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.warning("LLM explain failed (%s) -> template", exc)
        return template_text, f"deterministic-offline (fallback from {llm.name})"
