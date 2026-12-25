"""Provider-neutral LLM access through LangChain chat models."""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from backend.app.core.config import Settings

logger = logging.getLogger(__name__)


class LlmUnavailable(RuntimeError):
    """The provider could not answer; the message is safe to show to users."""


def build_chat_model(settings: Settings) -> BaseChatModel:
    """Instantiate the configured provider."""
    if not settings.llm_api_key:
        key = "GEMINI_API_KEY" if settings.llm_provider == "gemini" else "OPENAI_API_KEY"
        raise LlmUnavailable(f"{key} is not set, so LLM mode cannot reach {settings.llm_provider}.")
    if settings.llm_provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.gemini_model,
            google_api_key=settings.gemini_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=2,
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=2,
    )


def classify_error(exc: Exception) -> str:
    """Map provider exceptions to a short, safe explanation."""
    text = f"{type(exc).__name__} {exc}".lower()
    if any(word in text for word in ("429", "rate limit", "ratelimit", "quota", "resource_exhausted")):
        return "The AI provider's rate limit or quota was reached."
    if any(word in text for word in ("401", "403", "api key", "api_key", "permission", "unauthenticated")):
        return "The AI provider rejected the API key."
    if "timeout" in text or "timed out" in text or "deadline" in text:
        return "The AI provider did not answer in time."
    if "404" in text or "not found" in text:
        return "The configured AI model was not found. Check GEMINI_MODEL or OPENAI_MODEL."
    return "The AI provider returned an error."


class LlmClient:
    """Thin wrapper that turns every provider failure into ``LlmUnavailable``."""

    def __init__(self, model: BaseChatModel) -> None:
        self.model = model

    def _call(self, runnable: Any, messages: list[BaseMessage]) -> Any:
        try:
            return runnable.invoke(messages)
        except Exception as exc:  # provider SDKs raise many unrelated types
            logger.warning("LLM call failed: %s", type(exc).__name__)
            raise LlmUnavailable(classify_error(exc)) from exc

    def chat(self, messages: list[BaseMessage], tools: list[BaseTool] | None = None) -> Any:
        """Invoke the model, optionally with native tool calling."""
        return self._call(self.model.bind_tools(tools) if tools else self.model, messages)

    def structured(self, messages: list[BaseMessage], schema: type[BaseModel]) -> BaseModel:
        """Invoke the model and parse the answer into ``schema``."""
        result = self._call(self.model.with_structured_output(schema), messages)
        if not isinstance(result, schema):
            raise LlmUnavailable("The AI provider returned an unreadable answer.")
        return result


def message_text(message: Any) -> str:
    """Plain text of an AI message; content may be a string or a list of blocks."""
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content.strip()
    parts = [b if isinstance(b, str) else b.get("text", "") for b in content if isinstance(b, (str, dict))]
    return "\n".join(p for p in parts if p).strip()
