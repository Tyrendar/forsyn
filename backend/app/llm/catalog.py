"""Free LLM providers and candidate models.

Source: https://github.com/mnfst/awesome-free-llm-apis (fetched 2026-10-17) plus provider docs.
Model IDs and limits here are CANDIDATES: a model is only used after the provider's live model
list confirms it (`verified`). Reachability probed from the dev machine on 2026-10-17 without
VPN: Mistral and Cloudflare reachable; Groq, OpenRouter, NVIDIA, Cerebras returned 403 (likely
geo-blocking); Gemini needs a key to tell. All providers below expose OpenAI-compatible chat APIs.
"""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, ValidationError


@dataclass(frozen=True)
class ModelDef:
    id: str
    tier: str  # strong (board / synthesis) | fast (routine analysis)
    quality: int  # routing preference within a tier; higher = better answers (our judgement)
    context: int  # tokens
    max_output: int
    rpm: int | None = None  # documented free-tier limits (unverified until observed)
    rpd: int | None = None
    json_mode: bool = True  # supports response_format={"type": "json_object"}
    paid: bool = False  # billed per token: only used after explicit opt-in (never by default)
    # False: the provider omits it from /models, so it is confirmed by a 1-token test call
    # instead (only ever done for FREE models).
    listed: bool = True
    extra_body: tuple[tuple[str, object], ...] = ()  # provider-specific request options


@dataclass(frozen=True)
class ProviderDef:
    code: str
    name: str
    base_url: str  # OpenAI-compatible base ("{account_id}" placeholder for Cloudflare)
    key_env: str
    models: tuple[ModelDef, ...]
    account_rpm: int | None = None  # provider-wide limit shared by all its models
    extra_env: tuple[str, ...] = ()
    data_use: str = ""
    free_note: str = ""
    keys_url: str = ""
    enabled_default: bool = True
    timeout_s: float = 90.0  # per request; slow free tiers need more
    tags: tuple[str, ...] = field(default_factory=tuple)


K = 1000
PROVIDERS: dict[str, ProviderDef] = {
    "gemini": ProviderDef(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "GEMINI_API_KEY",
        (
            ModelDef("gemini-2.5-pro", "strong", 95, 1_000 * K, 65 * K, rpm=5, rpd=50),
            ModelDef("gemini-2.5-flash", "fast", 85, 1_000 * K, 65 * K, rpm=15, rpd=1500),
            ModelDef("gemini-2.5-flash-lite", "fast", 70, 1_000 * K, 65 * K, rpm=30, rpd=1500),
        ),
        data_use="Free-tier prompts may be used by Google to improve products.",
        free_note="Free tier, no card. Location-restricted.",
        keys_url="https://aistudio.google.com/app/apikey",
    ),
    "groq": ProviderDef(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        "GROQ_API_KEY",
        (
            ModelDef("openai/gpt-oss-120b", "strong", 88, 131 * K, 65 * K, rpm=30, rpd=1000),
            ModelDef("openai/gpt-oss-20b", "fast", 75, 131 * K, 65 * K, rpm=30, rpd=1000),
            ModelDef("qwen/qwen3.8-27b", "fast", 72, 131 * K, 16 * K, rpm=30, rpd=1000),
        ),
        free_note="Free tier, no card. Blocked from Iran without VPN (403 on 2026-10-17).",
        keys_url="https://console.groq.com/keys",
    ),
    "mistral": ProviderDef(
        "mistral",
        "Mistral AI",
        "https://api.mistral.ai/v1",
        "MISTRAL_API_KEY",
        (
            ModelDef("mistral-large-latest", "strong", 86, 256 * K, 32 * K),
            ModelDef("mistral-medium-latest", "strong", 84, 256 * K, 32 * K),
            ModelDef("mistral-small-latest", "fast", 74, 256 * K, 32 * K),
        ),
        account_rpm=60,  # ~1 request/second for the whole account
        data_use="Free-mode prompts may be used for training unless you opt out.",
        free_note="Free mode, no card. Reachable without VPN.",
        keys_url="https://console.mistral.ai/api-keys",
    ),
    "cloudflare": ProviderDef(
        "cloudflare",
        "Cloudflare Workers AI",
        "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        "CLOUDFLARE_API_TOKEN",
        (
            ModelDef(
                "@cf/openai/gpt-oss-120b",
                "strong",
                80,
                128 * K,
                16 * K,
                json_mode=False,
                # Reasoning model: at default effort its hidden reasoning used the whole output
                # budget on analyst prompts and the JSON was cut off (seen live 2026-10-18).
                extra_body=(("reasoning_effort", "low"),),
            ),
            ModelDef(
                "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                "fast",
                68,
                24 * K,
                8 * K,
                json_mode=False,
            ),
        ),
        extra_env=("CLOUDFLARE_ACCOUNT_ID",),
        free_note="10,000 neurons/day free (shared by all models). Reachable without VPN.",
        keys_url="https://dash.cloudflare.com/profile/api-tokens",
    ),
    "github": ProviderDef(
        "github",
        "GitHub Models",
        "https://models.github.ai/inference",
        "GITHUB_MODELS_TOKEN",
        (
            ModelDef("openai/gpt-4.1", "strong", 87, 128 * K, 16 * K, rpm=10, rpd=50),
            ModelDef("openai/gpt-4.1-mini", "fast", 76, 128 * K, 16 * K, rpm=15, rpd=150),
        ),
        free_note="Free with a GitHub token; small daily limits.",
        keys_url="https://github.com/settings/tokens",
    ),
    "openrouter": ProviderDef(
        "openrouter",
        "OpenRouter (free models only)",
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
        (ModelDef("openai/gpt-oss-120b:free", "strong", 82, 131 * K, 32 * K, rpm=20, rpd=50),),
        free_note="Only ':free' model variants are ever used. Blocked without VPN (403).",
        keys_url="https://openrouter.ai/keys",
    ),
    "zai": ProviderDef(
        "zai",
        "Z.ai (Zhipu GLM)",
        "https://api.z.ai/api/paas/v4",
        "ZAI_API_KEY",
        (
            ModelDef("glm-5.3", "strong", 89, 200 * K, 128 * K, paid=True),
            # Free per docs.z.ai/guides/overview/pricing (checked 2026-10-17), but absent from
            # the live /models list: confirmed by a 1-token call.
            # Thinking disabled: measured 2.6x faster, 6x fewer tokens on the same prompt
            # (2026-10-17); evidence is pre-computed, so long reasoning chains add little.
            ModelDef(
                "glm-4.7-flash",
                "fast",
                78,
                200 * K,
                128 * K,
                listed=False,
                extra_body=(("thinking", {"type": "disabled"}),),
            ),
            ModelDef(
                "glm-4.5-flash",
                "fast",
                70,
                128 * K,
                96 * K,
                listed=False,
                extra_body=(("thinking", {"type": "disabled"}),),
            ),
        ),
        data_use="Check Z.ai's terms for prompt retention.",
        free_note="GLM-4.7-Flash and GLM-4.5-Flash are free (1 concurrent request); other GLM "
        "models are paid (e.g. GLM-5.3 $1.40/M input). Reachable without VPN (2026-10-17).",
        keys_url="https://z.ai/manage-apikey/apikey-list",
        timeout_s=180.0,
    ),
    "deepseek": ProviderDef(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com",
        "DEEPSEEK_API_KEY",
        (
            ModelDef("deepseek-reasoner", "strong", 90, 128 * K, 64 * K, paid=True),
            ModelDef("deepseek-chat", "fast", 82, 128 * K, 8 * K, paid=True),
        ),
        free_note="Paid (pay-as-you-go, no free tier). Reachable without VPN (2026-10-17).",
        keys_url="https://platform.deepseek.com/api_keys",
    ),
    "moonshot": ProviderDef(
        "moonshot",
        "Moonshot AI (Kimi)",
        "https://api.moonshot.ai/v1",
        "MOONSHOT_API_KEY",
        (
            ModelDef("kimi-k3", "strong", 90, 1_000 * K, 32 * K, paid=True),
            ModelDef("kimi-latest", "fast", 80, 128 * K, 16 * K, paid=True),
        ),
        free_note="Paid. International endpoint blocked without VPN (403 on 2026-10-17).",
        keys_url="https://platform.moonshot.ai/console/api-keys",
    ),
    "ollama": ProviderDef(
        "ollama",
        "Ollama (local)",
        "http://127.0.0.1:11434/v1",
        "OLLAMA_ENABLED",
        (),
        free_note="Local, offline, no quota. No model downloaded yet.",
        enabled_default=False,
        tags=("local",),
    ),
}


def candidates(
    tier: str, providers: dict[str, ProviderDef] | None = None, prefer_free: bool = True
) -> list[tuple[ProviderDef, ModelDef]]:
    """(provider, model) pairs for a tier, best answers first. `strong` tasks may fall back to
    fast models (better a weaker answer than none); fast tasks never escalate. With
    `prefer_free`, every free model is tried before any paid one."""
    tiers = ("strong", "fast") if tier == "strong" else ("fast",)
    pool = (providers or PROVIDERS).values()
    pairs = [(p, m) for p in pool for m in p.models if m.tier in tiers]

    def rank(pm: tuple[ProviderDef, ModelDef]) -> tuple:
        paid = pm[1].paid if prefer_free else False
        return (paid, tiers.index(pm[1].tier), -pm[1].quality)

    return sorted(pairs, key=rank)


class CustomModel(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    tier: Literal["strong", "fast"] = "fast"
    quality: int = Field(60, ge=0, le=100)
    context: int = Field(32_000, gt=0)
    max_output: int = Field(4_096, gt=0)
    rpm: int | None = Field(None, gt=0)
    rpd: int | None = Field(None, gt=0)
    json_mode: bool = False
    paid: bool = True  # unknown pricing is treated as paid until declared free


class CustomProvider(BaseModel):
    """Any OpenAI-compatible endpoint, declared in FORSYN_LLM_CUSTOM_PROVIDERS (JSON list)."""

    code: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,31}$")
    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(pattern=r"^https?://")
    key_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")
    models: list[CustomModel] = Field(min_length=1)
    note: str = ""


def build_providers(custom: list[dict]) -> tuple[dict[str, ProviderDef], list[str]]:
    """Built-in providers plus validated custom ones. Invalid entries are reported, not used."""
    out, errors = dict(PROVIDERS), []
    for i, raw in enumerate(custom or []):
        try:
            c = CustomProvider.model_validate(raw)
        except ValidationError as exc:
            errors.append(f"custom provider #{i + 1}: {exc.errors()[0]['msg']}")
            continue
        if c.code in out:
            errors.append(f"custom provider '{c.code}' clashes with an existing provider")
            continue
        out[c.code] = ProviderDef(
            c.code,
            c.name,
            c.base_url.rstrip("/"),
            c.key_env,
            tuple(ModelDef(**m.model_dump()) for m in c.models),
            free_note=c.note or "Custom provider (configured by you).",
            tags=("custom",),
        )
    return out, errors
