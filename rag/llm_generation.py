"""OpenAI-compatible and Gemini backends for RAG / Clinical Copilot text generation."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class LLMGenerationClient:
    """Generate text via Groq (gsk_ keys) or Google Gemini."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.provider = (config.get("generation_provider") or "gemini").lower()
        self.model = config.get("generation_model") or (
            DEFAULT_GROQ_MODEL if self.provider == "groq" else "gemini-3.1-flash-lite"
        )
        self._groq_api_key: Optional[str] = config.get("groq_api_key")
        self._groq_base_url: str = (
            config.get("groq_base_url") or DEFAULT_GROQ_BASE_URL
        ).rstrip("/")
        self._gemini_client: Any = None

        if self.provider == "gemini" and config.get("gemini_api_key"):
            try:
                from google import genai

                self._gemini_client = genai.Client(api_key=config["gemini_api_key"])
            except Exception as exc:
                logger.warning("Gemini client init failed: %s", exc)

    @classmethod
    def from_config(cls, config: Dict[str, Any]) -> "LLMGenerationClient":
        return cls(config)

    @property
    def is_ready(self) -> bool:
        if self.provider == "groq":
            return bool(self._groq_api_key)
        return self._gemini_client is not None

    async def generate(self, prompt: str, timeout: float = 25.0) -> str:
        if self.provider == "groq":
            return await self._generate_groq(prompt, timeout)
        if not self._gemini_client:
            raise RuntimeError("Gemini generation client is not configured")
        return await self._generate_gemini(prompt, timeout)

    async def _generate_gemini(self, prompt: str, timeout: float) -> str:
        async def _invoke() -> str:
            response = await self._gemini_client.aio.models.generate_content(
                model=self.model,
                contents=prompt,
            )
            return getattr(response, "text", "") or ""

        return await asyncio.wait_for(_invoke(), timeout=timeout)

    async def _generate_groq(self, prompt: str, timeout: float) -> str:
        if not self._groq_api_key:
            raise RuntimeError("Groq API key is not configured")

        url = f"{self._groq_base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._groq_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }

        def _post() -> str:
            resp = requests.post(
                url, headers=headers, json=payload, timeout=max(timeout, 5.0)
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Groq API error {resp.status_code}: {resp.text[:500]}"
                )
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise RuntimeError("Groq API returned no choices")
            message = choices[0].get("message") or {}
            return (message.get("content") or "").strip()

        return await asyncio.wait_for(asyncio.to_thread(_post), timeout=timeout)
