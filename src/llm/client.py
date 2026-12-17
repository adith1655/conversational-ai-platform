"""LLM client: supports Gemini, Ollama, and OpenAI-compatible APIs."""
import asyncio
import logging
import httpx
from typing import Any
from src.config import get_settings

logger = logging.getLogger(__name__)

# Errors worth retrying: rate limit, server errors, overload
_TRANSIENT_CODES = {408, 429, 500, 502, 503, 504}
_RETRIES_PER_MODEL = 3          # attempts on each model
_BACKOFF_SECONDS = (1.0, 2.5)   # waits between attempts


class LLMClient:
    """
    Multi-provider LLM client:
    - Gemini: Google's free tier (up-to-date, generous quota)
    - Ollama: Local, open-source (free, no API key)
    - OpenAI: Paid API (or compatible endpoints)
    """

    def __init__(self):
        settings = get_settings()
        self._provider = settings.llm_provider.lower()
        self._api_key = settings.llm_api_key
        self._base_url = settings.llm_base_url
        self._model = settings.llm_model
        self._fallback_models = [
            m.strip() for m in settings.llm_fallback_models.split(",")
            if m.strip() and m.strip() != settings.llm_model
        ]

        # Lazy-load Gemini SDK only if needed
        self._gemini_client = None
        if self._provider == "gemini":
            try:
                from google import genai
                if self._api_key:
                    self._gemini_client = genai.Client(api_key=self._api_key)
            except ImportError:
                raise ImportError(
                    "google-genai not installed. Run: pip install google-genai"
                )

    async def chat(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> str:
        """Send messages and return the assistant reply text."""
        if self._provider == "gemini":
            return await self._chat_gemini(messages, max_tokens, temperature)
        else:
            # OpenAI-compatible (Ollama, OpenAI, Azure, etc.)
            return await self._chat_openai_compatible(messages, max_tokens, temperature)

    async def _chat_gemini(
        self, messages: list[dict[str, str]], max_tokens: int, temperature: float
    ) -> str:
        """Call Gemini API using the new google-genai SDK."""
        if not self._gemini_client:
            raise ValueError("Gemini client not initialized. Set LLM_API_KEY in .env")

        from google.genai import types

        # Convert OpenAI-style messages to Gemini format
        gemini_contents = []
        system_instruction = None
        
        for msg in messages:
            role = msg["role"]
            if role == "system":
                system_instruction = msg["content"]
                continue
            gemini_role = "model" if role == "assistant" else "user"
            gemini_contents.append(
                types.Content(role=gemini_role, parts=[types.Part(text=msg["content"])])
            )

        # Use asyncio to run sync Gemini SDK
        import asyncio
        loop = asyncio.get_event_loop()

        def _generate(model: str):
            # Ensure model name has correct format (models/model-name)
            model_name = model if model.startswith("models/") else f"models/{model}"

            response = self._gemini_client.models.generate_content(
                model=model_name,
                contents=gemini_contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    max_output_tokens=max_tokens,
                    temperature=temperature,
                ),
            )
            return response.text

        last_error: Exception | None = None
        for model in [self._model, *self._fallback_models]:
            for attempt in range(_RETRIES_PER_MODEL):
                try:
                    return await loop.run_in_executor(None, _generate, model)
                except Exception as e:
                    last_error = e
                    code = getattr(e, "code", None)
                    if code in (401, 403):
                        raise  # bad/missing key: other models will not help
                    if code in _TRANSIENT_CODES and attempt < _RETRIES_PER_MODEL - 1:
                        wait = _BACKOFF_SECONDS[min(attempt, len(_BACKOFF_SECONDS) - 1)]
                        logger.warning("Gemini %s error on %s, retrying in %.1fs", code, model, wait)
                        await asyncio.sleep(wait)
                        continue
                    logger.warning("Gemini model %s failed (%s), trying next model", model, code)
                    break  # model gone (404) or retries used up: move to the next model
        raise last_error  # type: ignore[misc]

    async def _chat_openai_compatible(
        self, messages: list[dict[str, str]], max_tokens: int, temperature: float
    ) -> str:
        """Call OpenAI-compatible API (Ollama, OpenAI, Azure, etc.)."""
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{self._base_url.rstrip('/')}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            choice = data.get("choices", [{}])[0]
            return (choice.get("message", {}) or {}).get("content", "")
