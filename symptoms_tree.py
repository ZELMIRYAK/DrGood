from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Option:
    id: str
    label: str
    next_step: str | None = None
    urgent: bool = False


@dataclass(frozen=True)
class Step:
    id: str
    field_label: str
    question: str
    options: tuple[Option, ...]
    default_next: str | None = None
    columns: int = 2


# Sentinel step IDs
STEP_FREE_TEXT = "__free_text__"
STEP_DETAILS = "__details__"


SYMPTOM_STEPS: dict[str, Step] = {
    "root": Step(
        id="root",
        field_label="Главная жалоба",
        question="🩺 <b>Что вас беспокоит?</b>\nВыберите категорию ниже:",
        columns=2,
        options=(
            Option("pain", "🤕 Боль", next_step="pain_area"),
            Option("fever", "🌡️ Температура / ОРВИ", next_step="fever_type"),
            Option("skin", "🩹 Кожа / раздражение", next_step="skin_type"),
            Option("stomach", "🤢 Живот / пищеварение", next_step="stomach_type"),
            Option("cardio", "💓 Сердце / давление / дыхание", next_step="cardio_type"),
            Option("stress", "😴 Сон / стресс / усталость", next_step="stress_type"),
            Option("injury", "🦴 Травма / ушиб / ожог", next_step="injury_type"),
            Option("other", "❓ Что-то не так (свой вариант)", next_step=STEP_FREE_TEXT),
        ),
    ),
    # --- 1. БОЛЬ ---
    "pain_area": Step(
        id="pain_area",
        field_label="Где болит",
        question="📍 <b>Где именно болит?</b>",
        columns=2,
        options=(
            Option("head", "🧠 Голова", next_step="head_zone"),
            Option("back", "🧍 Спина / шея", next_step="back_zone"),
            Option("leg", "🦵 Нога / стопа", next_step="leg_side"),
            Option("arm", "💪 Рука / плечо", next_step="arm_side"),
            Option("abdomen", "🫄 Живот", next_step="abdomen_zone"),
            Option("chest", "🫀 Грудь", next_step="chest_character", urgent=True),
            Option("ent_tooth", "🦷 Горло / ухо / зуб / глаз", next_step="ent_zone"),
        ),
    ),
    "head_zone": Step(
        id="head_zone",
        field_label="Область головы",
        question="🧠 <b>В какой части головы боль?</b>",
        columns=2,
        default_next="pain_character",
        options=(
            Option("forehead", "Лоб / переносица"),
            Option("temples", "Виски"),
            Option("occiput", "Затылок"),
            Option("half", "Одна половина головы"),
            Option("whole", "Вся голова"),
        ),
    ),
    "back_zone": Step(
        id="back_zone",
        field_label="Отдел спины",
        question="🧍 <b>Какой отдел спины болит?</b>",
        columns=2,
        default_next="pain_character",
        options=(
            Option("neck", "Шея"),
            Option("upper_back", "Между лопатками"),
            Option("lower_back", "Поясница"),
            Option("tailbone", "Крестец / копчик"),
        ),
    ),
    "leg_side": Step(
        id="leg_side",
        field_label="Сторона (нога)",
        question="🦵 <b>Какая нога болит?</b>",
        columns=3,
        default_next="leg_zone",
        options=(
            Option("right", "Правая"),
            Option("left", "Левая"),
            Option("both", "Обе"),
        ),
    ),
    "leg_zone": Step(
        id="leg_zone",
        field_label="Участок ноги",
        question="📍 <b>Уточните участок ноги:</b>",
        columns=2,
        default_next="pain_character",
        options=(
            Option("hip", "Бедро / тазобедренный сустав"),
            Option("knee", "Колено"),
            Option("calf", "Голень / икра"),
            Option("ankle_foot", "Голеностоп / стопа / пятка"),
        ),
    ),
    "arm_side": Step(
        id="arm_side",
        field_label="Сторона (рука)",
        question="💪 <b>Какая рука болит?</b>",
        columns=3,
        default_next="arm_zone",
        options=(
            Option("right", "Правая"),
            Option("left", "Левая"),
            Option("both", "Обе"),
        ),
    ),
    "arm_zone": Step(
        id="arm_zone",
        field_label="Участок руки",
        question="📍 <b>Уточните участок руки:</b>",
        columns=2,
        default_next="pain_character",
        options=(
            Option("shoulder", "Плечо"),
            Option("elbow", "Локоть"),
            Option("forearm", "Предплечье"),
            Option("wrist_hand", "Запястье / кисть / пальцы"),
        ),
    ),
    "abdomen_zone": Step(
        id="abdomen_zone",
        field_label="Область живота",
        question="📍 <b>В какой части живота боль?</b>",
        columns=2,
        default_next="pain_character",
        options=(
            Option("upper", "Верх живота (под ребрами)"),
            Option("right_lower", "Справа внизу", urgent=True),
            Option("left_lower", "Слева внизу"),
            Option("center", "Вокруг пупка"),
            Option("whole_belly", "По всему животу"),
        ),
    ),
    "chest_character": Step(
        id="chest_character",
        field_label="Характер боли в груди",
        question="🫀 <b>Как ощущается боль в груди?</b>",
        columns=1,
        default_next="duration",
        options=(
            Option("pressing", "Давящая, сжимающая, отдает в руку/челюсть", urgent=True),
            Option("sharp_breath", "Колющая при вдохе или движении"),
            Option("burning", "Жгучая (похожа на изжогу)"),
            Option("aching", "Ноющая, тупая"),
        ),
    ),
    "ent_zone": Step(
        id="ent_zone",
        field_label="Локализация",
        question="📍 <b>Что именно болит?</b>",
        columns=2,
        options=(
            Option("throat", "Горло", next_step="pain_character"),
            Option("tooth", "Зуб / десна", next_step="pain_character"),
            Option("ear", "Ухо", next_step="ear_eye_side"),
            Option("eye", "Глаз", next_step="ear_eye_side"),
        ),
    ),
    "ear_eye_side": Step(
        id="ear_eye_side",
        field_label="Сторона",
        question="↔️ <b>С какой стороны?</b>",
        columns=3,
        default_next="pain_character",
        options=(
            Option("right", "Справа"),
            Option("left", "Слева"),
            Option("both", "С обеих сторон"),
        ),
    ),
    "pain_character": Step(
        id="pain_character",
        field_label="Характер боли",
        question="⚡ <b>Какой характер боли?</b>",
        columns=2,
        default_next="duration",
        options=(
            Option("sharp", "Острая / режущая"),
            Option("aching", "Ноющая / тупая"),
            Option("throbbing", "Пульсирующая"),
            Option("shooting", "Стреляющая / жгучая"),
            Option("on_move", "Только при движении / нажатии"),
        ),
    ),
    # --- 2. ТЕМПЕРАТУРА / ОРВИ ---
    "fever_type": Step(
        id="fever_type",
        field_label="Основные симптомы ОРВИ",
        question="🌡️ <b>Какие симптомы сейчас преобладают?</b>",
        columns=2,
        default_next="fever_temp",
        options=(
            Option("weakness", "Температура и ломота"),
            Option("runny_nose", "Насморк / заложенность"),
            Option("cough_dry", "Сухой кашель"),
            Option("cough_wet", "Влажный кашель"),
            Option("sore_throat", "Боль в горле"),
            Option("all_together", "Все симптомы сразу"),
        ),
    ),
    "fever_temp": Step(
        id="fever_temp",
        field_label="Температура тела",
        question="🌡️ <b>Какая сейчас температура?</b>",
        columns=2,
        default_next="duration",
        options=(
            Option("normal", "Нормальная (до 37.2)"),
            Option("low_grade", "37.3 – 38.0 °C"),
            Option("high", "38.1 – 39.0 °C"),
            Option("very_high", "Выше 39.0 °C", urgent=True),
        ),
    ),
    # --- 3. КОЖА / РАЗДРАЖЕНИЕ ---
    "skin_type": Step(
        id="skin_type",
        field_label="Тип кожной проблемы",
        question="🩹 <b>Как выглядит раздражение на коже?</b>",
        columns=2,
        default_next="skin_area",
        options=(
            Option("redness_rash", "Покраснение / сыпь"),
            Option("itch_dry", "Зуд / сухость / шелушение"),
            Option("swelling_blister", "Отек / волдыри / крапивница"),
            Option("contact_irritation", "Раздражение после химии / крема"),
            Option("bite", "Укус насекомого"),
        ),
    ),
    "skin_area": Step(
        id="skin_area",
        field_label="Область на коже",
        question="📍 <b>Где находится раздражение?</b>",
        columns=2,
        options=(
            Option("face", "Лицо / губы / веки", next_step="duration"),
            Option("arm", "Рука / кисть", next_step="skin_side"),
            Option("leg", "Нога / стопа", next_step="skin_side"),
            Option("torso", "Грудь / живот / спина", next_step="duration"),
            Option("whole_body", "По всему телу", next_step="duration", urgent=True),
        ),
    ),
    "skin_side": Step(
        id="skin_side",
        field_label="Сторона",
        question="↔️ <b>На какой стороне?</b>",
        columns=3,
        default_next="duration",
        options=(
            Option("right", "Правая"),
            Option("left", "Левая"),
            Option("both", "Обе"),
        ),
    ),
    # --- 4. ЖИВОТ / ПИЩЕВАРЕНИЕ ---
    "stomach_type": Step(
        id="stomach_type",
        field_label="Проблема с пищеварением",
        question="🤢 <b>Что именно беспокоит с пищеварением?</b>",
        columns=2,
        default_next="stomach_extra",
        options=(
            Option("nausea_vomit", "Тошнота / рвота"),
            Option("heartburn", "Изжога / тяжесть"),
            Option("diarrhea", "Диарея"),
            Option("constipation", "Запор / вздутие"),
            Option("poisoning", "Подозрение на отравление"),
        ),
    ),
    "stomach_extra": Step(
        id="stomach_extra",
        field_label="Сопутствующие признаки",
        question="🔎 <b>Есть ли температура или резкая боль?</b>",
        columns=2,
        default_next="duration",
        options=(
            Option("none", "Нет, только дискомфорт"),
            Option("fever", "Да, есть температура"),
            Option("sharp_pain", "Да, резкая боль", urgent=True),
            Option("both", "И температура, и резкая боль", urgent=True),
        ),
    ),
    # --- 5. СЕРДЦЕ / ДАВЛЕНИЕ / ДЫХАНИЕ ---
    "cardio_type": Step(
        id="cardio_type",
        field_label="Симптом (сердце/дыхание)",
        question="💓 <b>Что именно вы чувствуете?</b>",
        columns=1,
        default_next="cardio_context",
        options=(
            Option("high_bp", "Повышенное давление"),
            Option("low_bp", "Пониженное давление / потемнение в глазах"),
            Option("tachycardia", "Учащенный пульс / перебои"),
            Option("dyspnea", "Нехватка воздуха / одышка", urgent=True),
            Option("chest_discomfort", "Боль или сдавливание в груди", urgent=True),
        ),
    ),
    "cardio_context": Step(
        id="cardio_context",
        field_label="Когда возникло",
        question="⏱️ <b>В какой ситуации это появилось?</b>",
        columns=2,
        default_next="duration",
        options=(
            Option("at_rest", "В полном покое", urgent=True),
            Option("after_load", "После физической нагрузки"),
            Option("stress", "После стресса / волнения"),
            Option("sudden_severe", "Внезапно и очень сильно", urgent=True),
        ),
    ),
    # --- 6. СОН / СТРЕСС / УСТАЛОСТЬ ---
    "stress_type": Step(
        id="stress_type",
        field_label="Состояние",
        question="😴 <b>Что беспокоит больше всего?</b>",
        columns=2,
        default_next="duration",
        options=(
            Option("insomnia", "Трудно уснуть / плохой сон"),
            Option("fatigue", "Постоянная усталость"),
            Option("anxiety", "Тревога / паническая атака"),
            Option("dizziness", "Головокружение / слабость"),
        ),
    ),
    # --- 7. ТРАВМА / УШИБ / ОЖОГ ---
    "injury_type": Step(
        id="injury_type",
        field_label="Тип травмы",
        question="🦴 <b>Какая травма произошла?</b>",
        columns=2,
        default_next="injury_area",
        options=(
            Option("bruise_sprain", "Ушиб или растяжение"),
            Option("cut", "Порез / ссадина"),
            Option("burn", "Бытовой ожог"),
            Option("fracture", "Подозрение на перелом / вывих", urgent=True),
        ),
    ),
    "injury_area": Step(
        id="injury_area",
        field_label="Место травмы",
        question="📍 <b>Какая часть тела пострадала?</b>",
        columns=2,
        options=(
            Option("head", "Голова", next_step="duration", urgent=True),
            Option("arm", "Рука / кисть", next_step="injury_side"),
            Option("leg", "Нога / стопа", next_step="injury_side"),
            Option("torso", "Туловище / спина", next_step="duration"),
        ),
    ),
    "injury_side": Step(
        id="injury_side",
        field_label="Сторона травмы",
        question="↔️ <b>С какой стороны травма?</b>",
        columns=3,
        default_next="duration",
        options=(
            Option("right", "Правая"),
            Option("left", "Левая"),
            Option("both", "Обе"),
        ),
    ),
    # --- УНИВЕРСАЛЬНЫЕ ФИНАЛЬНЫЕ ШАГИ ---
    "duration": Step(
        id="duration",
        field_label="Длительность",
        question="⏳ <b>Как давно это началось?</b>",
        columns=2,
        default_next="severity",
        options=(
            Option("just_now", "Только что (до 1 часа)"),
            Option("hours", "Несколько часов"),
            Option("1_3_days", "1–3 дня"),
            Option("4_7_days", "4–7 дней"),
            Option("more_week", "Больше недели"),
        ),
    ),
    "severity": Step(
        id="severity",
        field_label="Выраженность",
        question="📊 <b>Насколько сильно это беспокоит?</b>",
        columns=2,
        default_next=STEP_DETAILS,
        options=(
            Option("mild", "🟢 Легко (терпимо)"),
            Option("moderate", "🟡 Умеренно (мешает делам)"),
            Option("severe", "🟠 Сильно"),
            Option("unbearable", "🔴 Невыносимо / резко хуже", urgent=True),
        ),
    ),
}


def get_step(step_id: str) -> Step:
    return SYMPTOM_STEPS[step_id]


def find_option(step: Step, option_id: str) -> Option | None:
    for opt in step.options:
        if opt.id == option_id:
            return opt
    return None


def resolve_next_step(step: Step, option: Option) -> str:
    if option.next_step is not None:
        return option.next_step
    if step.default_next is not None:
        return step.default_next
    return STEP_DETAILS


def format_symptom_summary(answers: list[dict[str, str]], extra_text: str | None = None) -> str:
    lines = [f"• {item['field']}: {item['value']}" for item in answers]
    if extra_text:
        lines.append(f"• Дополнительно: {extra_text}")
    return "\n".join(lines)


def is_urgent_case(answers: list[dict[str, str]]) -> bool:
    return any(item.get("urgent") == "1" for item in answers)


def encode_path(indices: list[int]) -> str:
    return ".".join(str(i) for i in indices)


def decode_path(raw: str) -> list[int]:
    if not raw:
        return []
    return [int(part) for part in raw.split(".") if part != ""]


def replay_path(indices: list[int]) -> tuple[str, list[dict[str, str]]]:
    """Replay a sequence of option indices from 'root' and return (current_step_id, answers)."""
    current_step_id = "root"
    answers: list[dict[str, str]] = []
    for idx in indices:
        if current_step_id in {STEP_DETAILS, STEP_FREE_TEXT}:
            break
        step = get_step(current_step_id)
        if idx < 0 or idx >= len(step.options):
            raise ValueError(f"Invalid option index {idx} for step {current_step_id}")
        opt = step.options[idx]
        answers.append(
            {
                "field": step.field_label,
                "value": opt.label,
                "urgent": "1" if opt.urgent else "0",
            }
        )
        current_step_id = resolve_next_step(step, opt)
    return current_step_id, answers

