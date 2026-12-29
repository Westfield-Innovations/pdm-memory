# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
Auto-Signature Generator — Task 3.2

Uses an LLM to auto-generate:
  1. compressed_fact   — ≤500 char compressed memory from raw text
  2. intent_tags       — exactly 3 mandatory tags (+ up to 2 optional)
  3. p_magnitude       — suggested importance score (0–100)

Works with both OpenAI and Anthropic clients (duck-typed).

Usage:
    from pdm_memory.ingest.auto_signature import AutoSignatureGenerator
    gen = AutoSignatureGenerator(openai_client)
    result = gen.generate("User said they prefer dark mode and smaller fonts.")
    print(result.compressed_fact)
    print(result.intent_tags)
    print(result.p_magnitude)
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from pdm_memory.core.text_limit import MAX_TEXT_LENGTH, TextTooLong

logger = logging.getLogger(__name__)

# The model reads the whole text or none of it: a cut one would lose its ending.
MAX_MODEL_INPUT = 2000


GENERATION_PROMPT = """You are a memory compression engine for an AI assistant.

Your job: compress the raw input into a PDM (Pressure-Driven Memory) signature.

Rules:
1. compressed_fact: A concise factual statement (max 500 characters). 
   Strip conversational filler. Keep only the durable, important information.
2. intent_tags: Exactly 3 to 5 lowercase tags (strings) that categorise this memory.
   Tags must be specific and searchable (e.g. ["units", "formatting", "preferences"]).
   The first 3 are mandatory.
3. p_magnitude: An integer 0-100 representing importance.
   - 80-100: Critical, user-defining preference or fact
   - 60-79:  Important, frequently relevant
   - 40-59:  Useful, occasionally relevant
   - 20-39:  Low signal, rarely matters
   - 0-19:   Near-trivial

Return ONLY valid JSON in this exact format (no markdown):
{
  "compressed_fact": "...",
  "intent_tags": ["tag1", "tag2", "tag3"],
  "p_magnitude": 65
}

Raw input to compress:
"""


def claude_text(response: Any) -> str:
    """The reply's text. Current models may put a thinking block before it."""
    return "".join(block.text for block in response.content if block.type == "text")


class SignatureModelError(RuntimeError):
    """The provider refuses every call: a wrong key, no access, or a retired model."""


@dataclass
class AutoSignatureResult:
    compressed_fact: str
    intent_tags: list[str]
    p_magnitude: float
    raw_response: str = ""


class AutoSignatureGenerator:
    """
    Generates PDM signatures from raw text using an LLM.

    Args:
        llm_client: An OpenAI or Anthropic client instance.
                    The generator will duck-type to detect which one.
        model:      Model name override (defaults per provider).
        max_tokens: Max tokens for the LLM response, a Claude model's thinking included.
    """

    OPENAI_DEFAULT_MODEL = "gpt-4o-mini"
    ANTHROPIC_DEFAULT_MODEL = "claude-haiku-5-5"

    def __init__(
        self,
        llm_client: Any,
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        self._client = llm_client
        self._model = model
        self._max_tokens = max_tokens
        self._provider = self._detect_provider()

    def generate(self, raw_text: str) -> AutoSignatureResult | None:
        """
        Generate a PDM signature for raw_text.

        Args:
            raw_text: The text to compress into a memory.

        Returns:
            AutoSignatureResult, or None when this one text could not be compressed.

        Raises:
            TextTooLong: Over ``MAX_MODEL_INPUT`` characters, before the model is called.
            SignatureModelError: The model or key is refused, so no text will work.
        """
        source_text = raw_text.strip()
        if len(source_text) > MAX_MODEL_INPUT:
            raise TextTooLong(
                f"This text is {len(source_text)} characters; the model reads at most "
                f"{MAX_MODEL_INPUT}. Nothing was saved.",
                len(source_text),
            )
        prompt = GENERATION_PROMPT + source_text

        try:
            if self._provider == "openai":
                return self._call_openai(prompt)
            elif self._provider == "anthropic":
                return self._call_anthropic(prompt)
            else:
                logger.warning("[PDM-AutoSig] Unknown LLM provider; trying OpenAI API shape")
                return self._call_openai(prompt)
        except Exception as e:
            if getattr(e, "status_code", None) in (401, 403, 404):
                raise SignatureModelError(f"The signature model cannot be used: {e}") from e
            logger.warning("[PDM-AutoSig] Generation failed: %s", type(e).__name__)
            return None

    # ------------------------------------------------------------------
    # Provider-specific calls
    # ------------------------------------------------------------------

    def _call_openai(self, prompt: str) -> AutoSignatureResult | None:
        model = self._model or self.OPENAI_DEFAULT_MODEL
        resp = self._client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=self._max_tokens,
            temperature=0.2,
        )
        raw = resp.choices[0].message.content or ""
        return self._parse_response(raw)

    def _call_anthropic(self, prompt: str) -> AutoSignatureResult | None:
        model = self._model or self.ANTHROPIC_DEFAULT_MODEL
        resp = self._client.messages.create(
            model=model,
            max_tokens=self._max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return self._parse_response(claude_text(resp))

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    def _parse_response(self, raw: str) -> AutoSignatureResult | None:
        raw = raw.strip()
        # Strip markdown code fences if present
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # Try to extract JSON from mixed content
            import re
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                logger.warning("[PDM-AutoSig] No JSON in the %d-character answer", len(raw))
                return None
            try:
                data = json.loads(match.group(0))
            except json.JSONDecodeError:
                return None

        fact = str(data.get("compressed_fact", "")).strip()
        if len(fact) > MAX_TEXT_LENGTH:
            logger.warning(
                "[PDM-AutoSig] Model fact is %d characters; the limit is %d",
                len(fact),
                MAX_TEXT_LENGTH,
            )
            return None
        tags = data.get("intent_tags", [])
        if isinstance(tags, list):
            tags = [str(t).lower().strip() for t in tags if t][:5]
        else:
            tags = []

        if len(tags) < 3:
            logger.warning("[PDM-AutoSig] LLM returned %d tags, fewer than 3", len(tags))

        p_mag = float(data.get("p_magnitude", 50))
        p_mag = max(0.0, min(100.0, p_mag))

        if not fact:
            return None

        return AutoSignatureResult(
            compressed_fact=fact,
            intent_tags=tags,
            p_magnitude=p_mag,
            raw_response=raw,
        )

    def _detect_provider(self) -> str:
        """Duck-type detection of OpenAI vs Anthropic client."""
        client_type = type(self._client).__name__.lower()
        module = getattr(type(self._client), "__module__", "") or ""

        if "anthropic" in module or "anthropic" in client_type:
            return "anthropic"
        if "openai" in module or "openai" in client_type:
            return "openai"
        # Check for common attribute shapes
        if hasattr(self._client, "messages") and hasattr(self._client.messages, "create"):
            return "anthropic"
        if hasattr(self._client, "chat") and hasattr(self._client.chat, "completions"):
            return "openai"
        return "openai"  # default fallback
