"""`llm_selftest`: verifies routing, failover, structured output and durable state end to end."""

from pydantic import BaseModel, Field

from app.workflow.engine import Ctx, register


class SelfTestAnswer(BaseModel):
    sum: int = Field(description="17 + 25")
    capital_of_iran: str
    confidence: float = Field(ge=0, le=1)


def probe(ctx: Ctx) -> dict:
    return {code: ctx.gateway.probe(code, force=True).status for code in ctx.gateway.providers}


def _check(ctx: Ctx, tier: str) -> dict:
    ans, out = ctx.gateway.structured(
        f"selftest.{tier}",
        tier,
        [
            {
                "role": "user",
                "content": "What is 17 + 25, and what is the capital of Iran? "
                "Give your confidence from 0 to 1.",
            }
        ],
        SelfTestAnswer,
        max_tokens=300,
        workflow_task_id=ctx.task_id,
    )
    # Deterministic check of the model's answer; a wrong sum is reported, not hidden.
    return {
        "answer": ans.model_dump(),
        "sum_correct": ans.sum == 42,
        "capital_correct": "tehran" in ans.capital_of_iran.lower(),
        "attempts": out.attempts,
        "_provider": out.result.provider,
        "_model": out.result.model,
    }


register(
    "llm_selftest",
    [
        ("probe", [], probe),
        ("fast_check", ["probe"], lambda c: _check(c, "fast")),
        ("strong_check", ["probe"], lambda c: _check(c, "strong")),
    ],
)
