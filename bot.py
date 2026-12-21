from __future__ import annotations

import asyncio
import html
import io
import logging
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import Settings, load_settings
from gemini_service import GeminiDoctorService, markdown_to_telegram_html, split_telegram_message
from storage import ConsultationStorage
from symptoms_tree import (
    STEP_DETAILS,
    STEP_FREE_TEXT,
    find_option,
    format_symptom_summary,
    get_step,
    is_urgent_case,
    resolve_next_step,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("drgood")

URGENT_BANNER = (
    "🚨 <b>Внимание: отмечены потенциально опасные симптомы!</b>\n"
    "Если состояние резко ухудшается, появилась сильная боль в груди, нехватка воздуха, "
    "потеря сознания или температура выше 39 °C, <b>немедленно звоните 103 или 112</b>.\n\n"
)


class ConsultationStates(StatesGroup):
    choosing_symptom = State()
    entering_free_text = State()
    entering_details = State()
    followup_chat = State()


def _build_step_keyboard(step_id: str, can_go_back: bool) -> InlineKeyboardMarkup:
    step = get_step(step_id)
    builder = InlineKeyboardBuilder()
    for opt in step.options:
        builder.button(text=opt.label, callback_data=f"opt:{step.id}:{opt.id}")
    builder.adjust(step.columns)

    nav_buttons: list[InlineKeyboardButton] = []
    if can_go_back:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:back"))
    if step_id != "root":
        nav_buttons.append(InlineKeyboardButton(text="🔄 Сначала", callback_data="nav:restart"))
    if nav_buttons:
        builder.row(*nav_buttons)
    return builder.as_markup()


def _build_details_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Пропустить и получить совет", callback_data="act:skip_details")
    builder.row(
        InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:back"),
        InlineKeyboardButton(text="🔄 Сначала", callback_data="nav:restart"),
    )
    return builder.as_markup()


def _build_free_text_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ К выбору симптомов", callback_data="nav:restart")
    return builder.as_markup()


def _build_post_answer_keyboard(show_deep_button: bool = True) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💬 Задать доп. вопрос", callback_data="act:ask_followup")
    if show_deep_button:
        builder.button(text="🧠 Углубленный разбор (Helium)", callback_data="act:deep_recheck")
    builder.button(text="🩺 Новый опрос", callback_data="nav:restart")
    builder.adjust(1)
    return builder.as_markup()


def _format_progress_header(answers: list[dict[str, str]]) -> str:
    if not answers:
        return ""
    chosen = " -> ".join(item["value"] for item in answers)
    return f"<i>Выбрано: {html.escape(chosen)}</i>\n\n"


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
            plain = re_strip_tags(chunk)
            await message.answer(plain, parse_mode=None, reply_markup=markup)


def re_strip_tags(text: str) -> str:
    out = text
    for tag in ("<b>", "</b>", "<i>", "</i>", "<code>", "</code>"):
        out = out.replace(tag, "")
    return html.unescape(out)


def _is_allowed(user_id: int | None, settings: Settings) -> bool:
    if not settings.allowed_user_ids:
        return True
    return user_id in settings.allowed_user_ids


def create_router(
    settings: Settings,
    ai_service: GeminiDoctorService,
    storage: ConsultationStorage,
) -> Router:
    router = Router()

    async def start_fresh_quiz(target: Message | CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(ConsultationStates.choosing_symptom)
        await state.update_data(step_stack=["root"], answers=[])
        step = get_step("root")
        text = (
            "👋 Привет! Я <b>DrGood</b>, ваш ИИ-помощник по здоровью.\n"
            "Ответьте на пару вопросов, и я подскажу возможные причины, первую помощь и план действий.\n\n"
            f"{step.question}"
        )
        kb = _build_step_keyboard("root", can_go_back=False)
        if isinstance(target, CallbackQuery) and target.message:
            try:
                await target.message.edit_text(text, reply_markup=kb)
            except TelegramBadRequest:
                await target.message.answer(text, reply_markup=kb)
            await target.answer()
        elif isinstance(target, Message):
            await target.answer(text, reply_markup=kb)

    async def run_initial_consultation(
        message: Message,
        state: FSMContext,
        user_id: int,
        answers: list[dict[str, str]],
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
            prompt += "\nПользователь также прикрепил фотографию, учти ее в оценке (с оговоркой, что фото не заменяет осмотр)."

        status_msg = await message.answer("🩺 Анализирую симптомы и готовлю рекомендации...")
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        try:
            ai_reply = await ai_service.generate_reply(
                history=[],
                user_prompt=prompt,
                image_bytes=image_bytes,
                deep_mode=deep_mode,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка обращения к Gemini API")
            await status_msg.edit_text(
                "⚠️ Сейчас не удалось получить ответ от нейросети (возможно, достигнут дневной лимит "
                f"или временный сбой).\n<code>{html.escape(str(exc)[:300])}</code>\n\n"
                "Попробуйте еще раз через минуту или начните новый опрос командой /start."
            )
            return

        consultation_id = storage.start_consultation(user_id, summary)
        storage.add_message(consultation_id, "user", prompt)
        storage.add_message(consultation_id, "model", ai_reply.text, model_used=ai_reply.model_used)

        await state.set_state(ConsultationStates.followup_chat)
        await state.update_data(
            consultation_id=consultation_id,
            answers=answers,
            extra_text=extra_text,
        )

        try:
            await status_msg.delete()
        except TelegramBadRequest:
            pass

        body_html = markdown_to_telegram_html(ai_reply.text)
        header = URGENT_BANNER if urgent else ""
        footer = (
            f"\n\n<i>Модель: {html.escape(ai_reply.model_used)} • "
            "Вы можете сразу написать дополнительный вопрос или отправить фото прямо в этот чат.</i>"
        )
        await _send_safe_html(
            message,
            header + body_html + footer,
            reply_markup=_build_post_answer_keyboard(show_deep_button=not deep_mode),
        )

    @router.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            await message.answer("⛔ Доступ к этому боту ограничен.")
            return
        await start_fresh_quiz(message, state)

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        await message.answer(
            "🩺 <b>DrGood — как пользоваться</b>\n\n"
            "• /start — начать новый пошаговый опрос симптомов\n"
            "• /ask &lt;вопрос&gt; — сразу задать свободный вопрос без опроса\n"
            "• /history — последние 5 обращений\n\n"
            "После получения ответа вы можете просто писать уточняющие вопросы (или отправлять фото) "
            "в чат — бот помнит контекст текущего обращения.\n\n"
            "⚠️ <i>DrGood носит информационный характер и не заменяет врача. "
            "В экстренной ситуации звоните 103 или 112.</i>"
        )

    @router.message(Command("history"))
    async def cmd_history(message: Message) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return
        items = storage.get_recent_consultations(message.from_user.id, limit=5)
        if not items:
            await message.answer("История обращений пока пуста. Нажмите /start, чтобы начать опрос.")
            return
        parts = ["📋 <b>Ваши последние обращения:</b>"]
        for idx, item in enumerate(items, start=1):
            date_short = item["created_at"][:16].replace("T", " ")
            parts.append(f"\n<b>{idx}. ({date_short} UTC)</b>\n{html.escape(item['summary'])}")
        await _send_safe_html(message, "\n".join(parts))

    @router.message(Command("ask"))
    async def cmd_ask(message: Message, state: FSMContext) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return
        question = (message.text or "").removeprefix("/ask").strip()
        if not question:
            await state.set_state(ConsultationStates.entering_free_text)
            await state.update_data(step_stack=["root"], answers=[])
            await message.answer(
                "✍️ Опишите, что вас беспокоит, в одном сообщении (можно прикрепить фото):",
                reply_markup=_build_free_text_keyboard(),
            )
            return
        answers = [{"field": "Свободный вопрос", "value": question, "urgent": "0"}]
        await run_initial_consultation(message, state, message.from_user.id, answers)

    @router.callback_query(F.data == "nav:restart")
    async def cb_restart(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        await start_fresh_quiz(callback, state)

    @router.callback_query(F.data == "nav:back")
    async def cb_back(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        data = await state.get_data()
        step_stack: list[str] = list(data.get("step_stack", ["root"]))
        answers: list[dict[str, str]] = list(data.get("answers", []))

        if len(step_stack) > 1:
            step_stack.pop()
        if answers:
            answers.pop()

        prev_step_id = step_stack[-1]
        await state.set_state(ConsultationStates.choosing_symptom)
        await state.update_data(step_stack=step_stack, answers=answers)

        step = get_step(prev_step_id)
        text = _format_progress_header(answers) + step.question
        kb = _build_step_keyboard(prev_step_id, can_go_back=len(step_stack) > 1)
        if callback.message:
            await callback.message.edit_text(text, reply_markup=kb)
        await callback.answer()

    @router.callback_query(F.data.startswith("opt:"))
    async def cb_option_selected(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        parts = (callback.data or "").split(":", 2)
        if len(parts) != 3:
            await callback.answer("Некорректный выбор")
            return
        _, step_id, option_id = parts

        step = get_step(step_id)
        option = find_option(step, option_id)
        if option is None:
            await callback.answer("Вариант устарел, начните заново")
            return

        data = await state.get_data()
        step_stack: list[str] = list(data.get("step_stack", ["root"]))
        answers: list[dict[str, str]] = list(data.get("answers", []))

        answers.append(
            {
                "field": step.field_label,
                "value": option.label,
                "urgent": "1" if option.urgent else "0",
            }
        )
        next_step_id = resolve_next_step(step, option)

        if next_step_id == STEP_FREE_TEXT:
            step_stack.append(STEP_FREE_TEXT)
            await state.set_state(ConsultationStates.entering_free_text)
            await state.update_data(step_stack=step_stack, answers=answers)
            if callback.message:
                await callback.message.edit_text(
                    "✍️ <b>Опишите своими словами, что вас беспокоит.</b>\n"
                    "Можно указать возраст, длительность симптомов и прикрепить фото.",
                    reply_markup=_build_free_text_keyboard(),
                )
            await callback.answer()
            return

        if next_step_id == STEP_DETAILS:
            step_stack.append(STEP_DETAILS)
            await state.set_state(ConsultationStates.entering_details)
            await state.update_data(step_stack=step_stack, answers=answers)
            summary = format_symptom_summary(answers)
            if callback.message:
                await callback.message.edit_text(
                    f"📋 <b>Собранные данные:</b>\n{html.escape(summary)}\n\n"
                    "✍️ Хотите добавить детали (возраст, сопутствующие симптомы, принятые лекарства или фото)?\n"
                    "Напишите сообщение прямо сейчас или нажмите кнопку ниже:",
                    reply_markup=_build_details_keyboard(),
                )
            await callback.answer()
            return

        step_stack.append(next_step_id)
        await state.set_state(ConsultationStates.choosing_symptom)
        await state.update_data(step_stack=step_stack, answers=answers)

        next_step = get_step(next_step_id)
        text = _format_progress_header(answers) + next_step.question
        kb = _build_step_keyboard(next_step_id, can_go_back=True)
        if callback.message:
            await callback.message.edit_text(text, reply_markup=kb)
        await callback.answer()

    @router.callback_query(F.data == "act:skip_details")
    async def cb_skip_details(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        data = await state.get_data()
        answers: list[dict[str, str]] = list(data.get("answers", []))
        await callback.answer()
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except TelegramBadRequest:
                pass
            await run_initial_consultation(
                callback.message,
                state,
                callback.from_user.id,
                answers,
                extra_text=None,
            )

    @router.callback_query(F.data == "act:ask_followup")
    async def cb_ask_followup(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        await state.set_state(ConsultationStates.followup_chat)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                "💬 Напишите ваш дополнительный вопрос (можно также прикрепить фото). "
                "Я учту уже выбранные симптомы."
            )

    @router.callback_query(F.data == "act:deep_recheck")
    async def cb_deep_recheck(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_allowed(callback.from_user.id, settings):
            await callback.answer("Нет доступа", show_alert=True)
            return
        data = await state.get_data()
        answers: list[dict[str, str]] = list(data.get("answers", []))
        extra_text: str | None = data.get("extra_text")
        if not answers:
            latest_id = storage.get_latest_consultation_id(callback.from_user.id)
            summary = storage.get_consultation_summary(latest_id) if latest_id else None
            if not summary:
                await callback.answer("Сначала пройдите опрос через /start", show_alert=True)
                return
            answers = [{"field": "Жалоба", "value": summary, "urgent": "0"}]
        await callback.answer("Запускаю углубленный разбор...")
        if callback.message:
            await run_initial_consultation(
                callback.message,
                state,
                callback.from_user.id,
                answers,
                extra_text=extra_text,
                deep_mode=True,
            )

    async def _download_photo_if_present(message: Message) -> bytes | None:
        if not message.photo:
            return None
        photo = message.photo[-1]
        buf = io.BytesIO()
        await message.bot.download(photo, destination=buf)
        return buf.getvalue()

    @router.message(ConsultationStates.entering_free_text, F.text | F.photo)
    async def msg_free_text(message: Message, state: FSMContext) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return
        user_text = (message.text or message.caption or "").strip()
        image_bytes = await _download_photo_if_present(message)
        if not user_text and not image_bytes:
            await message.answer("Напишите текстом, что вас беспокоит, или прикрепите фото с подписью.")
            return
        answers = [
            {
                "field": "Описание симптомов",
                "value": user_text or "Прикреплено фото без текста",
                "urgent": "0",
            }
        ]
        await run_initial_consultation(
            message,
            state,
            message.from_user.id,
            answers,
            image_bytes=image_bytes,
        )

    @router.message(ConsultationStates.entering_details, F.text | F.photo)
    async def msg_details(message: Message, state: FSMContext) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return
        data = await state.get_data()
        answers: list[dict[str, str]] = list(data.get("answers", []))
        extra_text = (message.text or message.caption or "").strip() or None
        image_bytes = await _download_photo_if_present(message)
        await run_initial_consultation(
            message,
            state,
            message.from_user.id,
            answers,
            extra_text=extra_text,
            image_bytes=image_bytes,
        )

    @router.message(F.text | F.photo)
    async def msg_followup_or_direct(message: Message, state: FSMContext) -> None:
        if not _is_allowed(message.from_user.id if message.from_user else None, settings):
            return
        if not message.from_user:
            return

        user_text = (message.text or message.caption or "").strip()
        image_bytes = await _download_photo_if_present(message)
        if not user_text and not image_bytes:
            return

        data = await state.get_data()
        consultation_id: int | None = data.get("consultation_id")
        if consultation_id is None:
            consultation_id = storage.get_latest_consultation_id(message.from_user.id)

        # If user has no active consultation yet, treat their message as a direct consultation.
        if consultation_id is None:
            answers = [
                {
                    "field": "Свободное обращение",
                    "value": user_text or "Прикреплено фото",
                    "urgent": "0",
                }
            ]
            await run_initial_consultation(
                message,
                state,
                message.from_user.id,
                answers,
                image_bytes=image_bytes,
            )
            return

        history = storage.get_history(consultation_id, limit=settings.max_history_messages)
        prompt = user_text or "Посмотри, пожалуйста, это фото в контексте моей текущей проблемы."

        status_msg = await message.answer("🩺 Думаю над ответом...")
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        try:
            ai_reply = await ai_service.generate_reply(
                history=history,
                user_prompt=prompt,
                image_bytes=image_bytes,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка обращения к Gemini API в доп. вопросе")
            await status_msg.edit_text(
                "⚠️ Не удалось получить ответ от нейросети.\n"
                f"<code>{html.escape(str(exc)[:300])}</code>"
            )
            return

        storage.add_message(consultation_id, "user", prompt)
        storage.add_message(consultation_id, "model", ai_reply.text, model_used=ai_reply.model_used)
        await state.set_state(ConsultationStates.followup_chat)
        await state.update_data(consultation_id=consultation_id)

        try:
            await status_msg.delete()
        except TelegramBadRequest:
            pass

        body_html = markdown_to_telegram_html(ai_reply.text)
        footer = f"\n\n<i>Модель: {html.escape(ai_reply.model_used)}</i>"
        await _send_safe_html(
            message,
            body_html + footer,
            reply_markup=_build_post_answer_keyboard(show_deep_button=True),
        )

    return router


async def main() -> None:
    settings = load_settings()
    storage = ConsultationStorage(settings.db_path)
    ai_service = GeminiDoctorService(
        api_key=settings.gemini_api_key,
        primary_models=settings.primary_models,
        deep_models=settings.deep_models,
    )

    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(create_router(settings, ai_service, storage))

    logger.info(
        "Запуск DrGood | primary=%s | deep=%s",
        settings.primary_models,
        settings.deep_models,
    )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
