from __future__ import annotations

from typing import Any

from flows.context import AppContext
from flows.modules.llamacpp_client import LlamaCppClient, LlamaCppConfig


def run(
    ctx: AppContext,
    prompt: str,
    chat: bool = True,
    max_tokens: int = 128,
) -> dict[str, Any]:
    llama_config = LlamaCppConfig.from_config(ctx.config, ctx.project_root)
    client = LlamaCppClient(llama_config)

    result: dict[str, Any] = {"local_ai": {"service_available": False, "model_available": False}}

    _health, models = client.ensure_server()
    client.assert_model_available(models)
    result["local_ai"]["service_available"] = True
    result["local_ai"]["model_available"] = True

    if chat:
        result["answer"] = client.chat(prompt, max_tokens=max_tokens)

    return result
