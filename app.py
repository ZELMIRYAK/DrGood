from __future__ import annotations

import hashlib
import html
import io
import logging
import os
import re
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from fastapi import FastAPI, HTTPException, Request

from config import Settings, load_settings
from gemini_service import GeminiDoctorService, markdown_to_telegram_html, split_telegram_message
from symptoms_tree import (
    STEP_DETAILS,
    STEP_FREE_TEXT,
    decode_path,
    encode_path,
    format_symptom_summary,
    get_step,
    is_urgent_case,
    replay_path,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("drgood.vercel")

URGENT_BANNER = (
    "🚨 <b>Внимание: отмечены потенциально опасные симптомы!</b>\n"
    "Если состояние резко ухудшается, появилась сильная боль в груди, нехватка воздуха, "
    "потеря сознания или температура выше 39 °C, <b>немедленно звоните 103 или 112</b>.\n\n"
)

# Warm-instance cache for seamless follow-ups even without explicit Telegram Reply.
# For cold starts, replies and ForceReply messages carry full symptom context directly.
_WARM_HISTORY: dict[int, list[dict[str, str]]] = {}

_PATH_MARKER_RE = re.compile(r"\[drgood:([0-9.]*)\]")


def _webhook_secret_token(bot_token: str) -> str:
    custom = os.getenv("WEBHOOK_SECRET", "").strip()
    if custom:
        return custom
    return hashlib.sha256(f"drgood-webhook:{bot_token}".encode("utf-8")).hexdigest()[:32]


def _strip_html_tags(text: str) -> str:
    out = text
    for tag in ("<b>", "</b>", "<i>", "</i>", "<code>", "</code>"):
        out = out.replace(tag, "")
    return html.unescape(out)


def _is_allowed(user_id: int | None, settings: Settings) -> bool:
    if not settings.allowed_user_ids:
        return True
    return user_id in settings.allowed_user_ids


def _format_progress_header(answers: list[dict[str, str]]) -> str:
    if not answers:
        return ""
    chosen = " -> ".join(item["value"] for item in answers)
    return f"<i>Выбрано: {html.escape(chosen)}</i>\n\n"


def _build_step_keyboard(step_id: str, path: list[int]) -> InlineKeyboardMarkup:
    step = get_step(step_id)
    builder = InlineKeyboardBuilder()
    for idx, opt in enumerate(step.options):
        next_path = encode_path([*path, idx])
        builder.button(text=opt.label, callback_data=f"p:{next_path}")
    builder.adjust(step.columns)

    nav_buttons: list[InlineKeyboardButton] = []
    if path:
        prev_path = encode_path(path[:-1])
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"p:{prev_path}"))
        nav_buttons.append(InlineKeyboardButton(text="🔄 Сначала", callback_data="p:"))
    if nav_buttons:
        builder.row(*nav_buttons)
    return builder.as_markup()


def _build_details_keyboard(path: list[int]) -> InlineKeyboardMarkup:
    encoded = encode_path(path)
    prev_encoded = encode_path(path[:-1]) if path else ""
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Получить совет сейчас", callback_data=f"go:{encoded}")
    builder.button(text="✍️ Добавить детали текстом / фото", callback_data=f"det:{encoded}")
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="⬅️ Назад", callback_data=f"p:{prev_encoded}"),
        InlineKeyboardButton(text="🔄 Сначала", callback_data="p:"),
    )
    return builder.as_markup()


def _build_free_text_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ К выбору симптомов", callback_data="p:")
    return builder.as_markup()


def _build_post_answer_keyboard(path: list[int] | None, show_deep: bool = True) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    encoded = encode_path(path) if path is not None else ""
    builder.button(text="💬 Задать доп. вопрос", callback_data=f"ask:{encoded}")
    if show_deep and path:
        builder.button(text="🧠 Углубленный разбор (Helium)", callback_data=f"dp:{encoded}")
    builder.button(text="🩺 Новый опрос", callback_data="p:")
    builder.adjust(1)
    return builder.as_markup()


async def _send_safe_html(
    message: Message,
    html_text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    chunks = split_telegram_message(html_text)
    for idx, chunk in enumerate(chunks):
        markup = reply_markup if idx == len(chunks) - 1 else None
        try:
            await message.answer(chunk, parse_mode=ParseMode.HTML, reply_markup=markup)
        except TelegramBadRequest:
            await message.answer(_strip_html_tags(chunk), parse_mode=None, reply_markup=markup)


async def _download_photo_if_present(message: Message) -> bytes | None:
    if not message.photo or not message.bot:
        return None
    photo = message.photo[-1]
    buf = io.BytesIO()
    await message.bot.download(photo, destination=buf)
    return buf.getvalue()


def create_stateless_router(settings: Settings, ai_service: GeminiDoctorService) -> Router:
    router = Router()

    async def render_step(target: Message | CallbackQuery, path: list[int], greeting: bool = False) -> None:
        step_id, answers = replay_path(path)

        if step_id == STEP_FREE_TEXT:
            text = (
                "✍️ <b>Опишите своими словами, что вас беспокоит.</b>\n"
                "Отправьте обычное сообщение (можно прикрепить фото)."
            )
            kb = _build_free_text_keyboard()
        elif step_id == STEP_DETAILS:
            summary = format_symptom_summary(answers)
            text = (
                f"📋 <b>Собранные данные:</b>\n{html.escape(summary)}\n\n"
                "Нажмите <b>«Получить совет сейчас»</b> или добавьте детали (возраст, лекарства, фото):"
            )
            kb = _build_details_keyboard(path)
        else:
            step = get_step(step_id)
            prefix = (
                "👋 Привет! Я <b>DrGood</b>, ваш ИИ-помощник по здоровью.\n"
                "Ответьте на несколько вопросов, и я подскажу возможные причины, первую помощь и план действий.\n\n"
                if greeting
                else _format_progress_header(answers)
            )
            text = prefix + step.question
            kb = _build_step_keyboard(step_id, path)

        if isinstance(target, CallbackQuery) and target.message:
            try:
                await target.message.edit_text(text, reply_markup=kb)
            except TelegramBadRequest:
                await target.message.answer(text, reply_markup=kb)
            await target.answer()
        elif isinstance(target, Message):
            await target.answer(text, reply_markup=kb)

    async def run_consultation(
        message: Message,
        user_id: int,
        answers: list[dict[str, str]],
        path: list[int] | None,
        *,
        extra_text: str | None = None,
        image_bytes: bytes | None = None,
        deep_mode: bool = False,
    ) -> None:
        summary = format_symptom_summary(answers, extra_text)
        urgent = is_urgent_case(answers)

        prompt = (
            "Пользователь прошел первичный опрос симптомов в DrGood:\n"
            f"{summary}\n\n"
            "Подготовь подробный, понятный и безопасный ответ по установленной структуре."
        )
        if image_bytes:
            prompt += "\nПользователь также прикрепил фото, учти его в оценке (с оговоркой, что фото не заменяет осмотр)."

        if message.bot:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        try:
            ai_reply = await ai_service.generate_reply(
                history=[],
                user_prompt=prompt,
                image_bytes=image_bytes,
                deep_mode=deep_mode,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка Gemini API")
            await message.answer(
                "⚠️ Не удалось получить ответ от нейросети (возможно, лимит или временный сбой).\n"
                f"<code>{html.escape(str(exc)[:300])}</code>\n\n"
                "Попробуйте еще раз через минуту или нажмите /start."
            )
            return

        _WARM_HISTORY[user_id] = [
            {"role": "user", "text": prompt},
            {"role": "model", "text": ai_reply.text},
        ]

        header = URGENT_BANNER if urgent else ""
        body_html = markdown_to_telegram_html(ai_reply.text)
        footer = (
            f"\n\n<i>Модель: {html.escape(ai_reply.model_used)} • "
            "Чтобы задать уточняющий вопрос, нажмите кнопку ниже или ответьте (Reply) на это сообщение.</i>"
        )
        await _send_safe_html(
            message,
            header + body_html + footer,
            reply_markup=_build_post_answer_keyboard(path=path, show_deep=not deep_mode),
        )

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            await message.answer("⛔ Доступ к этому боту ограничен.")
            return
        await render_step(message, path=[], greeting=True)

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        await message.answer(
            "🩺 <b>DrGood: справка</b>\n\n"
            "• /start — начать пошаговый опрос симптомов\n"
            "• /ask &lt;вопрос&gt; — сразу задать свободный вопрос\n\n"
            "После ответа вы можете нажать <b>«💬 Задать доп. вопрос»</b> или просто ответить (Reply) "
            "на сообщение бота, чтобы уточнить детали (текстом или с фото).\n\n"
            "⚠️ <i>DrGood это ИИ-помощник и не заменяет врача. В экстренной ситуации звоните 103 или 112.</i>"
        )

    @router.message(Command("ask"))
    async def cmd_ask(message: Message) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return
        question = (message.text or "").removeprefix("/ask").strip()
        if not question:
            await message.answer(
                "✍️ Напишите свой вопрос в ответе на это сообщение (можно прикрепить фото):",
                reply_markup=ForceReply(selective=True, input_field_placeholder="Опишите симптомы..."),
            )
            return
        answers = [{"field": "Свободный вопрос", "value": question, "urgent": "0"}]
        await run_consultation(message, message.from_user.id, answers, path=None)

    @router.callback_query(F.data.startswith("p:"))
    async def cb_navigate(callback: CallbackQuery) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        raw_path = (callback.data or "")[2:]
        try:
            path = decode_path(raw_path)
            await render_step(callback, path=path, greeting=(len(path) == 0))
        except ValueError:
            await callback.answer("Кнопка устарела, начинаю заново")
            await render_step(callback, path=[], greeting=True)

    @router.callback_query(F.data.startswith("go:") | F.data.startswith("dp:"))
    async def cb_generate(callback: CallbackQuery) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        data_str = callback.data or ""
        deep_mode = data_str.startswith("dp:")
        raw_path = data_str[3:]
        try:
            path = decode_path(raw_path)
            _, answers = replay_path(path)
        except ValueError:
            await callback.answer("Данные устарели, нажмите /start", show_alert=True)
            return

        await callback.answer("Анализирую симптомы...")
        if callback.message:
            if not deep_mode:
                try:
                    await callback.message.edit_reply_markup(reply_markup=None)
                except TelegramBadRequest:
                    pass
            await run_consultation(
                callback.message,
                callback.from_user.id,
                answers,
                path=path,
                deep_mode=deep_mode,
            )

    @router.callback_query(F.data.startswith("det:"))
    async def cb_request_details(callback: CallbackQuery) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        raw_path = (callback.data or "")[4:]
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                f"✍️ Напишите дополнительные детали (возраст, сопутствующие симптомы, принятые лекарства) "
                f"или отправьте фото ответом на это сообщение.\n<i>[drgood:{html.escape(raw_path)}]</i>",
                reply_markup=ForceReply(
                    selective=True,
                    input_field_placeholder="Например: 28 лет, температура 37.5...",
                ),
            )

    @router.callback_query(F.data.startswith("ask:"))
    async def cb_request_followup(callback: CallbackQuery) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        raw_path = (callback.data or "")[4:]
        marker = f"\n<i>[drgood:{html.escape(raw_path)}]</i>" if raw_path else ""
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                "💬 Напишите ваш дополнительный вопрос (можно с фото) ответом на это сообщение:" + marker,
                reply_markup=ForceReply(
                    selective=True,
                    input_field_placeholder="Ваш дополнительный вопрос...",
                ),
            )

    @router.message(F.text | F.photo)
    async def msg_text_or_photo(message: Message) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return

        user_id = message.from_user.id
        user_text = (message.text or message.caption or "").strip()
        image_bytes = await _download_photo_if_present(message)
        if not user_text and not image_bytes:
            return

        reply_text = (
            (message.reply_to_message.text or message.reply_to_message.caption or "")
            if message.reply_to_message
            else ""
        )

        # Case 1: User replied to "Add details" prompt with [drgood:<path>]
        marker_match = _PATH_MARKER_RE.search(reply_text)
        if marker_match and "дополнительные детали" in reply_text.lower():
            raw_path = marker_match.group(1)
            try:
                path = decode_path(raw_path)
                _, answers = replay_path(path)
                await run_consultation(
                    message,
                    user_id,
                    answers,
                    path=path,
                    extra_text=user_text or None,
                    image_bytes=image_bytes,
                )
                return
            except ValueError:
                pass

        # Case 2: Follow-up question (from reply text, path marker, or warm container memory)
        history: list[dict[str, str]] = list(_WARM_HISTORY.get(user_id, []))
        recovered_path: list[int] | None = None

        if marker_match and marker_match.group(1):
            try:
                recovered_path = decode_path(marker_match.group(1))
                if not history:
                    _, answers = replay_path(recovered_path)
                    summary = format_symptom_summary(answers)
                    history = [{"role": "user", "text": f"Симптомы пользователя:\n{summary}"}]
            except ValueError:
                recovered_path = None
        elif reply_text and not history:
            history = [{"role": "model", "text": reply_text[:3000]}]

        # Case 3: No prior context at all -> treat as a fresh free-text consultation
        if not history:
            answers = [
                {
                    "field": "Свободное обращение",
                    "value": user_text or "Прикреплено фото",
                    "urgent": "0",
                }
            ]
            await run_consultation(
                message,
                user_id,
                answers,
                path=None,
                image_bytes=image_bytes,
            )
            return

        if message.bot:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        prompt = user_text or "Посмотри, пожалуйста, это фото в контексте моей текущей проблемы."
        try:
            ai_reply = await ai_service.generate_reply(
                history=history[-settings.max_history_messages :],
                user_prompt=prompt,
                image_bytes=image_bytes,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка Gemini API в доп. вопросе")
            await message.answer(
                "⚠️ Не удалось получить ответ от нейросети.\n"
                f"<code>{html.escape(str(exc)[:300])}</code>"
            )
            return

        updated_history = [*history, {"role": "user", "text": prompt}, {"role": "model", "text": ai_reply.text}]
        _WARM_HISTORY[user_id] = updated_history[-settings.max_history_messages :]

        body_html = markdown_to_telegram_html(ai_reply.text)
        footer = f"\n\n<i>Модель: {html.escape(ai_reply.model_used)}</i>"
        await _send_safe_html(
            message,
            body_html + footer,
            reply_markup=_build_post_answer_keyboard(path=recovered_path, show_deep=bool(recovered_path)),
        )

    return router


# --- FastAPI entrypoint for Vercel ---
app = FastAPI(title="DrGood Telegram Bot")

_CACHED_RUNTIME: tuple[Settings, Dispatcher] | None = None


def _get_runtime() -> tuple[Settings, Dispatcher]:
    global _CACHED_RUNTIME
    if _CACHED_RUNTIME is None:
        settings = load_settings()
        ai_service = GeminiDoctorService(
            api_key=settings.gemini_api_key,
            primary_models=settings.primary_models,
            deep_models=settings.deep_models,
        )
        dp = Dispatcher()
        dp.include_router(create_stateless_router(settings, ai_service))
        _CACHED_RUNTIME = (settings, dp)
    return _CACHED_RUNTIME


@app.get("/")
async def health() -> dict[str, str]:
    return {"status": "ok", "bot": "DrGood", "mode": "vercel-webhook"}


@app.get("/api/set-webhook")
async def set_webhook(request: Request) -> dict[str, Any]:
    settings, _ = _get_runtime()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if not host:
        raise HTTPException(status_code=400, detail="Cannot determine deployment host")

    webhook_url = f"https://{host}/api/webhook"
    secret = _webhook_secret_token(settings.telegram_bot_token)

    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        await bot.set_webhook(
            url=webhook_url,
            secret_token=secret,
            drop_pending_updates=True,
        )
        info = await bot.get_webhook_info()
    finally:
        await bot.session.close()

    return {
        "ok": True,
        "webhook_url": info.url,
        "pending_update_count": info.pending_update_count,
    }


@app.post("/api/webhook")
async def telegram_webhook(request: Request) -> dict[str, bool]:
    settings, dp = _get_runtime()
    expected_secret = _webhook_secret_token(settings.telegram_bot_token)
    received_secret = request.headers.get("x-telegram-bot-api-secret-token", "")
    if received_secret != expected_secret:
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    payload = await request.json()
    update = Update.model_validate(payload)

    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    try:
        await dp.feed_webhook_update(bot, update)
    finally:
        await bot.session.close()

    return {"ok": True}
