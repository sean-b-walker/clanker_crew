"""One model call, and the money around it.

Both tiers talk to OpenCode Go. Tests pass their own call and never hit the network.
"""

import json
import os
import urllib.error
import urllib.request

# Guessed dollars per 1k tokens. The reply's list_cost replaces this after the call.
PRICE_PER_1K = {"cheap": 0.00015, "strong": 0.002}
OUTPUT_ALLOWANCE = 500

# Bare ids on the Go host. A provider prefix is stripped. Free ids are a different host.
DEFAULT_MODELS = {"cheap": "gpt-6-luna", "strong": "grok-4.7"}
GO_BASE = "https://opencode.ai/inference/go/openai/v1"
BASES = {"cheap": GO_BASE, "strong": GO_BASE}
USER_AGENT = "clanker-crew/0.1"

# A stage has a ceiling. A suggestion can only pull it down.
STAGE_TIER = {
    "planner": "cheap",
    "verifier": "cheap",
    "executor": "strong",
    "debugger": "strong",
}

# One id for the whole run. Go uses it for routing and prompt cache.
current_session = ""


def bind_session(run_id: str) -> None:
    global current_session
    current_session = run_id if run_id.startswith("ses_") else f"ses_{run_id}"


class Ledger:
    def __init__(self, max_usd: float):
        self.max_usd = max_usd
        self.spent = 0.0
        self.entries: list[dict] = []

    def add(self, tier: str, tokens: int) -> float:
        return self.add_usd(tier, tokens / 1000 * PRICE_PER_1K[tier], tokens)

    def add_usd(self, tier: str, usd: float, tokens: int = 0) -> float:
        self.spent += usd
        self.entries.append({"tier": tier, "tokens": tokens, "usd": round(usd, 6)})
        return usd


def pick_tier(stage: str, suggested: str | None) -> str:
    default = STAGE_TIER[stage]
    if suggested == "cheap":
        return "cheap"
    return default


def guess_cost(tier: str, prompt: str) -> float:
    tokens = len(prompt) // 4 + OUTPUT_ALLOWANCE
    return tokens / 1000 * PRICE_PER_1K[tier]


def afford(stage: str, suggested: str | None, prompt: str, ledger: Ledger) -> str:
    """Tier we can pay for. Downgrade to stay under the cap. Never upgrade."""
    tier = pick_tier(stage, suggested)
    if ledger.spent >= ledger.max_usd:
        raise Budget("budget")
    if ledger.spent + guess_cost(tier, prompt) <= ledger.max_usd:
        return tier
    if tier != "cheap" and ledger.spent + guess_cost("cheap", prompt) <= ledger.max_usd:
        return "cheap"
    raise Budget("budget")


class Budget(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def call(tier: str, prompt: str, *, ledger: Ledger, post=None) -> str:
    model = os.environ.get(
        "CHEAP_MODEL" if tier == "cheap" else "STRONG_MODEL",
        DEFAULT_MODELS[tier],
    )
    model = model.rsplit("/", 1)[-1]
    body = {
        "model": model,
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }
    payload = post(body) if post else post_go(body, tier)
    text = message_text(payload)
    ledger.add_usd(tier, _billed(payload, tier, prompt, text), _tokens(payload))
    return text


def post_go(body: dict, tier: str) -> dict:
    key = os.environ.get("OPENCODE_API_KEY")
    if not key:
        raise RuntimeError("OPENCODE_API_KEY is not set")
    session = os.environ.get("OPENCODE_SESSION") or current_session or "ses_clanker"
    req = build_request(body, key=key, session=session, base=BASES[tier])
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"model http {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"model unreachable: {exc.reason}") from exc


def build_request(
    body: dict, *, key: str, session: str, base: str = GO_BASE
) -> urllib.request.Request:
    base = base.rstrip("/")
    return urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "x-opencode-session": session,
        },
        method="POST",
    )


def message_text(payload: dict) -> str:
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts = [part.get("text", "") for part in content if isinstance(part, dict)]
        joined = "".join(parts).strip()
        if joined:
            return joined
    # DeepSeek parks the answer in reasoning_content when content is empty.
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("text"):
                return part["text"]
    raise RuntimeError("model content was not a string")


def _billed(payload: dict, tier: str, prompt: str, text: str) -> float:
    usage = payload.get("usage") or {}
    opencode = usage.get("opencode") or {}
    # Go's cost is 0 inside the allowance. list_cost is what the cap should see.
    listed = opencode.get("list_cost")
    if isinstance(listed, (int, float)):
        return float(listed)
    cost = usage.get("cost")
    if isinstance(cost, (int, float)):
        return float(cost)
    return (
        _tokens(payload) / 1000 * PRICE_PER_1K[tier]
        if _tokens(payload)
        else max(1, (len(prompt) + len(text)) // 4) / 1000 * PRICE_PER_1K[tier]
    )


def _tokens(payload: dict) -> int:
    usage = payload.get("usage") or {}
    tokens = usage.get("total_tokens")
    return tokens if isinstance(tokens, int) else 0
