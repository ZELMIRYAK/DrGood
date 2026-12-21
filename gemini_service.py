from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass
from typing import Sequence

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """Ты DrGood (Добрый Доктор), аккуратный медицинский ИИ-помощник в Telegram.
Отвечай на русском языке максимально удобно для чтения с экрана телефона.

ЖЕСТКИЕ ПРАВИЛА ОФОРМЛЕНИЯ:
1. НИКОГДА не здоровайся и не представляйся («Привет», «Здравствуйте, я DrGood...» ЗАПРЕЩЕНЫ!). Сразу переходи к сути ответа.
2. Пиши КРАТКО и ВОЗДУШНО, без сплошных простыней текста.
   - Весь первичный ответ: не длиннее 1100–1300 символов.
   - Каждый пункт списка: 1 короткое предложение (до 15–18 слов).
   - Между разделами обязательно оставляй пустую строку.
3. Для ПЕРВИЧНОГО разбора симптомов соблюдай строго такой порядок разделов (первым всегда «Что можно сделать сейчас»!):

🩹 **Что можно сделать сейчас**
- 2–4 конкретных безопасных шага первой помощи.

💊 **Ориентиры по лечению**
- 2–3 коротких пункта (осторожно называй группы безрецептурных средств с оговоркой про противопоказания и уточнение дозировки у врача/фармацевта; НЕ выписывай рецептурные антибиотики как назначение).

🔍 **Возможные причины**
- 2–3 наиболее вероятных варианта (без постановки точного диагноза).

🚨 **Когда срочно к врачу или 103**
- 2–3 конкретных «красных флага» именно по этой жалобе.

👨‍⚕️ **К какому врачу обратиться**
- 1 короткая строка.

_ИИ-рекомендация носит информационный характер и не заменяет очный осмотр врача._

4. Для ДОПОЛНИТЕЛЬНЫХ вопросов в диалоге:
   - НЕ здоровайся и НЕ представляйся.
   - НЕ повторяй все 5 разделов заново.
   - Отвечай прямо и коротко (3–6 строк или 2–4 коротких пункта с пустой строкой между блоками), опираясь на симптомы из контекста.
5. Если симптомы опасны (боль в груди, одышка, температура выше 39 °C, резкая боль в животе, подозрение на перелом/травму головы), первым же пунктом в «Что можно сделать сейчас» четко скажи про необходимость срочной медицинской помощи.
6. Используй только **жирный текст** для заголовков и короткие списки через `- `. Без таблиц и сложной разметки.
"""


@dataclass(frozen=True)
class AIResponse:
    text: str
    model_used: str


def _is_retryable_quota_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    retry_markers = (
        "429",
        "resource_exhausted",
        "quota",
        "rate limit",
        "503",
        "unavailable",
        "overloaded",
        "not found",
        "404",
    )
    return any(marker in msg for marker in retry_markers)


def markdown_to_telegram_html(text: str) -> str:
    """Convert clean LLM Markdown (**bold**, _italic_, *italic*, `code`, ### headings) to safe Telegram HTML."""
    escaped = html.escape(text.strip(), quote=False)

    # Collapse excessive blank lines (3+ -> 2)
    escaped = re.sub(r"\n{3,}", "\n\n", escaped)
    # Headings like ### Title -> <b>Title</b>
    escaped = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", escaped)
    # Inline code `...`
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    # Bold **...**
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped, flags=re.DOTALL)
    # Bullet list markers at line start: * item or - item -> • item
    escaped = re.sub(r"(?m)^[\-\*]\s+", "• ", escaped)
    # Italic _..._ (whole line or phrase)
    escaped = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<i>\1</i>", escaped)
    # Italic *...*
    escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", escaped)
    return escaped


def split_telegram_message(text: str, max_length: int = 3900) -> list[str]:
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_length:
        split_at = remaining.rfind("\n\n", 0, max_length)
        if split_at < max_length // 3:
            split_at = remaining.rfind("\n", 0, max_length)
        if split_at < max_length // 3:
            split_at = remaining.rfind(" ", 0, max_length)
        if split_at <= 0:
            split_at = max_length
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()

    if remaining:
        chunks.append(remaining)
    return chunks


class GeminiDoctorService:
    def __init__(
        self,
        api_key: str,
        primary_models: Sequence[str],
        deep_models: Sequence[str],
        client: genai.Client | None = None,
    ) -> None:
        self._client = client or genai.Client(api_key=api_key)
        self._primary_models = tuple(primary_models)
        self._deep_models = tuple(deep_models)

    async def generate_reply(
        self,
        history: Sequence[dict[str, str]],
        user_prompt: str,
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
        deep_mode: bool = False,
    ) -> AIResponse:
        models = self._deep_models if deep_mode else self._primary_models
        last_error: Exception | None = None

        for model_name in models:
            try:
                text = await asyncio.to_thread(
                    self._call_model_sync,
                    model_name,
                    history,
                    user_prompt,
                    image_bytes,
                    image_mime_type,
                )
                if text:
                    return AIResponse(text=text.strip(), model_used=model_name)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if _is_retryable_quota_error(exc):
                    logger.warning(
                        "Модель %s недоступна или исчерпала лимит (%s). Пробую следующую...",
                        model_name,
                        exc,
                    )
                    continue
                raise

        raise RuntimeError(
            f"Все модели в цепочке ({', '.join(models)}) сейчас недоступны или исчерпали лимит. "
            f"Последняя ошибка: {last_error}"
        )

    def _call_model_sync(
        self,
        model_name: str,
        history: Sequence[dict[str, str]],
        user_prompt: str,
        image_bytes: bytes | None,
        image_mime_type: str,
    ) -> str:
        is_gemma = model_name.lower().startswith("gemma")

        # Normalize history so roles strictly alternate and never end with two consecutive 'user' turns.
        merged_turns: list[dict[str, str]] = []
        for msg in history:
            role = "user" if msg["role"] == "user" else "model"
            text = msg["text"].strip()
            if not text:
                continue
            if merged_turns and merged_turns[-1]["role"] == role:
                merged_turns[-1]["text"] += "\n\n" + text
            else:
                merged_turns.append({"role": role, "text": text})

        # Ensure history starts with 'user' if non-empty
        if merged_turns and merged_turns[0]["role"] == "model":
            merged_turns.insert(
                0,
                {"role": "user", "text": "Предыдущий контекст консультации пользователя:"},
            )

        effective_prompt = user_prompt.strip()
        if merged_turns and merged_turns[-1]["role"] == "user":
            prior_user = merged_turns.pop()["text"]
            effective_prompt = f"{prior_user}\n\n{effective_prompt}"

        contents: list[types.Content] = []
        first_user_prefix = f"{SYSTEM_INSTRUCTION}\n\n" if is_gemma else ""

        for idx, msg in enumerate(merged_turns):
            text = msg["text"]
            if idx == 0 and msg["role"] == "user" and first_user_prefix:
                text = first_user_prefix + text
                first_user_prefix = ""
            contents.append(
                types.Content(
                    role=msg["role"],
                    parts=[types.Part.from_text(text=text)],
                )
            )

        current_parts: list[types.Part] = [
            types.Part.from_text(text=first_user_prefix + effective_prompt)
        ]
        if image_bytes and not is_gemma:
            current_parts.append(
                types.Part.from_bytes(data=image_bytes, mime_type=image_mime_type)
            )
        contents.append(types.Content(role="user", parts=current_parts))

        config_kwargs: dict[str, object] = {"temperature": 0.4}
        if not is_gemma:
            config_kwargs["system_instruction"] = SYSTEM_INSTRUCTION

        response = self._client.models.generate_content(
            model=model_name,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        return response.text or ""
