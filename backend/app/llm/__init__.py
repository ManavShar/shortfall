"""LLM access for Shortfall: Colab vLLM endpoint first, Hugging Face router as fallback."""

from .client import (
    ChatResult,
    LLMClient,
    LLMError,
    LLMOutputError,
    ToolCall,
    chat,
    chat_json,
    get_client,
    health,
    reset_client,
    set_primary,
)

__all__ = [
    "ChatResult",
    "LLMClient",
    "LLMError",
    "LLMOutputError",
    "ToolCall",
    "chat",
    "chat_json",
    "get_client",
    "health",
    "reset_client",
    "set_primary",
]
