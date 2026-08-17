import os
import re
import io
import logging
import calendar
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
import asyncio
import uuid
import threading
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo
from telegram.error import BadRequest

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    CallbackQuery,
    InputFile,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
    ConversationHandler
)
from dotenv import load_dotenv
import json
from dataclasses import dataclass, asdict
from enum import Enum

# Загрузка переменных окружения
load_dotenv()
TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
ADMIN_ID_RAW = os.getenv('ADMIN_ID')
ADMIN_ID = int(ADMIN_ID_RAW) if ADMIN_ID_RAW and ADMIN_ID_RAW.isdigit() else 0
BOT_TIMEZONE = ZoneInfo(os.getenv('BOT_TIMEZONE', 'Europe/Moscow'))
DATA_DIR = Path(os.getenv('BOT_DATA_DIR', '.'))
SALON_ADDRESS = os.getenv('SALON_ADDRESS', 'адрес уточните у мастера')
SALON_PHONE = os.getenv('SALON_PHONE', 'телефон уточните у мастера')
TTS_ENABLED = os.getenv('TTS_ENABLED', 'true').strip().lower() in ('1', 'true', 'yes', 'on')
TTS_VOICE = os.getenv('TTS_VOICE', 'ru-RU-SvetlanaNeural')
TTS_MAX_CHARS = 3000

_RU_MONTHS_GENITIVE = {
    1: 'января', 2: 'февраля', 3: 'марта', 4: 'апреля',
    5: 'мая', 6: 'июня', 7: 'июля', 8: 'августа',
    9: 'сентября', 10: 'октября', 11: 'ноября', 12: 'декабря',
}

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)


def validate_config():
    """Проверка обязательных настроек до запуска бота."""
    missing = []
    if not TOKEN:
        missing.append('TELEGRAM_BOT_TOKEN')
    if not ADMIN_ID_RAW:
        missing.append('ADMIN_ID')
    elif ADMIN_ID == 0:
        raise ValueError("ADMIN_ID должен быть числовым Telegram ID")

    if missing:
        raise ValueError(f"Не заданы обязательные переменные окружения: {', '.join(missing)}")


def spoken_date(date_str: str) -> str:
    """Дата в форме, удобной для озвучки: «17 августа 2026 года»."""
    date_obj = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{date_obj.day} {_RU_MONTHS_GENITIVE[date_obj.month]} {date_obj.year} года"


def spoken_duration(minutes: int) -> str:
    """Длительность услуги словами для TTS."""
    hours = minutes // 60
    mins = minutes % 60
    parts = []
    if hours == 1:
        parts.append("1 час")
    elif 2 <= hours <= 4:
        parts.append(f"{hours} часа")
    elif hours >= 5:
        parts.append(f"{hours} часов")
    if mins == 1:
        parts.append("1 минуту")
    elif 2 <= mins <= 4:
        parts.append(f"{mins} минуты")
    elif mins >= 5:
        parts.append(f"{mins} минут")
    return " ".join(parts) if parts else "0 минут"


async def synthesize_speech(text: str) -> Optional[bytes]:
    """Синтез русской речи через Microsoft Edge TTS. При ошибке возвращает None."""
    cleaned = " ".join((text or "").split()).strip()
    if not TTS_ENABLED or not cleaned:
        return None
    if len(cleaned) > TTS_MAX_CHARS:
        cleaned = cleaned[:TTS_MAX_CHARS].rsplit(" ", 1)[0]

    try:
        import edge_tts

        communicate = edge_tts.Communicate(cleaned, TTS_VOICE)
        buffer = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                buffer.write(chunk["data"])
        audio = buffer.getvalue()
        return audio or None
    except Exception as e:
        logger.error(f"Не удалось синтезировать речь: {e}")
        return None


async def send_voice_message(bot, chat_id: int, spoken_text: str) -> bool:
    """Отправляет голосовое сообщение. Текст в чате не дублирует, только голос."""
    audio = await synthesize_speech(spoken_text)
    if not audio:
        return False

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp.write(audio)
            tmp_path = tmp.name
        with open(tmp_path, "rb") as audio_file:
            await bot.send_voice(
                chat_id=chat_id,
                voice=InputFile(audio_file, filename="voice.mp3"),
            )
        return True
    except Exception as e:
        logger.error(f"Не удалось отправить голосовое сообщение: {e}")
        return False
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# Константы для состояний
class States(Enum):
    MAIN_MENU = 1
    CHOOSING_SERVICE = 2
    CHOOSING_DATE = 3
    CHOOSING_TIME = 4
    ENTERING_NAME = 5
    ENTERING_PHONE = 6
    CONFIRMATION = 7
    ADMIN_MENU = 8
    ADMIN_SCHEDULE = 9
    CHANGE_WORK_TIME = 10
    CHANGE_WORK_DAYS = 11
    CHANGE_SLOT_DURATION = 12
    MANAGE_SERVICES = 13
    ADD_SERVICE = 14
    REMOVE_SERVICE = 15
    EDIT_SERVICE = 16
    MANAGE_DAY_OFFS = 17
    MANAGE_SERVICE_DURATIONS = 18
    SET_SERVICE_DURATION = 19


# Модели данных
@dataclass
class Appointment:
    id: str
    user_id: int
    user_name: str
    phone: str
    service: str
    date: str  # YYYY-MM-DD
    time: str  # HH:MM
    status: str  # 'active', 'cancelled', 'completed'
    created_at: str
    confirmed_tomorrow: bool = False  # legacy: запрос подтверждения был отправлен
    confirmation_requested_at: Optional[str] = None
    client_confirmed_at: Optional[str] = None
    duration: int = 60  # длительность в минутах


@dataclass
class ScheduleSettings:
    work_days: List[int]  # 0-6 (пн-вс)
    work_start: str  # "09:00"
    work_end: str  # "19:00"
    slot_duration: int  # минуты (базовый слот)
    day_offs: List[str]  # YYYY-MM-DD
    busy_times: Dict[str, List[str]]  # date -> [time1, time2]


class Database:
    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.appointments_file = DATA_DIR / 'appointments.json'
        self.settings_file = DATA_DIR / 'settings.json'
        self.services_file = DATA_DIR / 'services.json'
        self.service_durations_file = DATA_DIR / 'service_durations.json'
        self.load_data()
        # Автоматически завершаем прошедшие записи при загрузке
        self.auto_complete_past_appointments()

    def load_data(self):
        with self._lock:
            # Загрузка записей
            try:
                with open(self.appointments_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.appointments = [Appointment(**item) for item in data]
            except FileNotFoundError:
                self.appointments = []
            except (json.JSONDecodeError, TypeError) as e:
                logger.error(f"Не удалось загрузить записи из {self.appointments_file}: {e}")
                self.appointments = []

            # Загрузка настроек
            try:
                with open(self.settings_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.settings = ScheduleSettings(**data)
            except FileNotFoundError:
                # Настройки по умолчанию
                self.settings = ScheduleSettings(
                    work_days=[0, 1, 2, 3, 4, 5],  # пн-сб
                    work_start="09:00",
                    work_end="19:00",
                    slot_duration=60,
                    day_offs=[],
                    busy_times={}
                )
            except (json.JSONDecodeError, TypeError) as e:
                logger.error(f"Не удалось загрузить настройки из {self.settings_file}: {e}")
                self.settings = ScheduleSettings(
                    work_days=[0, 1, 2, 3, 4, 5],
                    work_start="09:00",
                    work_end="19:00",
                    slot_duration=60,
                    day_offs=[],
                    busy_times={}
                )

            # Загрузка услуг
            try:
                with open(self.services_file, 'r', encoding='utf-8') as f:
                    self.services = json.load(f)
            except FileNotFoundError:
                # Услуги по умолчанию
                self.services = ["Маникюр", "Педикюр", "Наращивание", "Дизайн", "Комплекс"]
                self.save_services()
            except json.JSONDecodeError as e:
                logger.error(f"Не удалось загрузить услуги из {self.services_file}: {e}")
                self.services = ["Маникюр", "Педикюр", "Наращивание", "Дизайн", "Комплекс"]

            # Загрузка длительностей услуг
            try:
                with open(self.service_durations_file, 'r', encoding='utf-8') as f:
                    self.service_durations = json.load(f)
            except FileNotFoundError:
                # Длительности по умолчанию (в минутах)
                self.service_durations = {
                    "Маникюр": 60,
                    "Педикюр": 90,
                    "Наращивание": 120,
                    "Дизайн": 30,
                    "Комплекс": 180
                }
                self.save_service_durations()
            except json.JSONDecodeError as e:
                logger.error(f"Не удалось загрузить длительности услуг из {self.service_durations_file}: {e}")
                self.service_durations = {
                    "Маникюр": 60,
                    "Педикюр": 90,
                    "Наращивание": 120,
                    "Дизайн": 30,
                    "Комплекс": 180
                }

    def auto_complete_past_appointments(self):
        """Автоматическое завершение записей, время которых уже прошло"""
        now = datetime.now()
        completed_today = []

        for appointment in self.appointments:
            if appointment.status == 'active':
                # Создаем datetime объект для времени записи
                try:
                    appointment_datetime = datetime.strptime(
                        f"{appointment.date} {appointment.time}",
                        "%Y-%m-%d %H:%M"
                    )

                    # Используем длительность из записи или из настроек услуги
                    duration = appointment.duration if hasattr(appointment, 'duration') else self.service_durations.get(
                        appointment.service, self.settings.slot_duration)

                    # Если текущее время больше времени записи + длительность услуги, завершаем запись
                    appointment_end_datetime = appointment_datetime + timedelta(minutes=duration)

                    if now > appointment_end_datetime:
                        appointment.status = 'completed'
                        completed_today.append(appointment.id)

                        # Логируем завершение
                        logger.info(
                            f"Автоматически завершена запись #{appointment.id} "
                            f"от {appointment.date} {appointment.time} "
                            f"(клиент: {appointment.user_name})"
                        )

                except Exception as e:
                    logger.error(f"Ошибка при обработке записи {appointment.id}: {e}")
                    continue

        if completed_today:
            self.save_appointments()
            logger.info(f"Автоматически завершено {len(completed_today)} записей")

    def save_services(self):
        with self._lock:
            self._atomic_write_json(self.services_file, self.services)

    def save_service_durations(self):
        with self._lock:
            self._atomic_write_json(self.service_durations_file, self.service_durations)

    def save_appointments(self):
        with self._lock:
            # Перед сохранением проверяем и завершаем прошедшие записи
            self.auto_complete_past_appointments()
            self._atomic_write_json(self.appointments_file, [asdict(a) for a in self.appointments])

    def save_settings(self):
        with self._lock:
            self._atomic_write_json(self.settings_file, asdict(self.settings))

    @staticmethod
    def _atomic_write_json(path: Path, data):
        temp_path = path.with_suffix(path.suffix + '.tmp')
        with open(temp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')
        os.replace(temp_path, path)


db = Database()


async def auto_complete_past_appointments_job(context: ContextTypes.DEFAULT_TYPE):
    """Задача для автоматического завершения записей"""
    try:
        # Обновляем базу данных
        db.load_data()  # Перезагружаем данные

        now = datetime.now()
        completed_today = []

        for appointment in db.appointments:
            if appointment.status == 'active':
                try:
                    appointment_datetime = datetime.strptime(
                        f"{appointment.date} {appointment.time}",
                        "%Y-%m-%d %H:%M"
                    )

                    # Используем длительность из записи
                    duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
                        appointment.service, db.settings.slot_duration)

                    # Добавляем время на процедуру
                    appointment_end_datetime = appointment_datetime + timedelta(minutes=duration)

                    if now > appointment_end_datetime:
                        appointment.status = 'completed'
                        completed_today.append({
                            'id': appointment.id,
                            'date': appointment.date,
                            'time': appointment.time,
                            'client': appointment.user_name,
                            'service': appointment.service,
                            'duration': duration
                        })

                except Exception as e:
                    logger.error(f"Ошибка при обработке записи {appointment.id}: {e}")
                    continue

        if completed_today:
            db.save_appointments()
            logger.info(f"Задача: автоматически завершено {len(completed_today)} записей")

            # Можно добавить уведомление админу
            if completed_today:
                admin_message = "📋 Автоматически завершены записи:\n\n"
                for appt in completed_today:
                    date_obj = datetime.strptime(appt['date'], "%Y-%m-%d")
                    date_display = date_obj.strftime("%d.%m.%Y")
                    hours = appt['duration'] // 60
                    minutes = appt['duration'] % 60
                    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"
                    admin_message += f"• {date_display} {appt['time']} - {appt['client']} ({appt['service']}, {duration_text})\n"

                # Отправляем уведомление админу
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_ID,
                        text=admin_message
                    )
                except Exception as e:
                    logger.error(f"Не удалось отправить уведомление админу: {e}")

    except Exception as e:
        logger.error(f"Ошибка в задаче auto_complete_past_appointments_job: {e}")


# Утилиты
def generate_time_slots(date_str: str, service: str = None, include_past: bool = False) -> List[str]:
    """Генерация свободных слотов на день с учетом длительности услуги"""
    settings = db.settings
    date_obj = datetime.strptime(date_str, "%Y-%m-%d")

    # Получаем текущее время
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")

    # Проверка выходного дня
    if date_str in settings.day_offs or date_obj.weekday() not in settings.work_days:
        return []

    # Получаем длительность услуги
    service_duration = settings.slot_duration  # по умолчанию базовый слот
    if service and service in db.service_durations:
        service_duration = db.service_durations[service]

    start_time = datetime.strptime(settings.work_start, "%H:%M")
    end_time = datetime.strptime(settings.work_end, "%H:%M")

    # Автоматически завершаем прошедшие записи
    db.auto_complete_past_appointments()

    # Получаем все активные записи на этот день
    day_appointments = [
        a for a in db.appointments
        if a.date == date_str and a.status == 'active'
    ]

    # Создаем список занятых интервалов в формате (start_minutes, end_minutes)
    busy_intervals = []

    # Добавляем интервалы занятые мастером (из busy_times)
    if date_str in settings.busy_times:
        for busy_time in settings.busy_times[date_str]:
            busy_start_time = datetime.strptime(busy_time, "%H:%M")
            busy_start_minutes = busy_start_time.hour * 60 + busy_start_time.minute
            busy_end_minutes = busy_start_minutes + settings.slot_duration
            busy_intervals.append((busy_start_minutes, busy_end_minutes))

    # Добавляем интервалы существующих записей
    for appointment in day_appointments:
        app_time = datetime.strptime(appointment.time, "%H:%M")
        app_start_minutes = app_time.hour * 60 + app_time.minute

        # Используем длительность из записи или из настроек услуги
        app_duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
            appointment.service, settings.slot_duration)
        app_end_minutes = app_start_minutes + app_duration

        busy_intervals.append((app_start_minutes, app_end_minutes))

    # Функция для проверки пересечения интервалов
    def intervals_overlap(start1, end1, start2, end2):
        """Проверяет, пересекаются ли два интервала"""
        return not (end1 <= start2 or start1 >= end2)

    # Генерируем слоты
    slots = []
    current_minutes = start_time.hour * 60 + start_time.minute
    end_minutes = end_time.hour * 60 + end_time.minute

    # Генерируем слоты, начиная с каждого базового слота
    while current_minutes + service_duration <= end_minutes:
        slot_start_minutes = current_minutes
        slot_end_minutes = current_minutes + service_duration

        # Проверяем, не прошел ли уже этот слот
        if not include_past:
            slot_datetime = datetime.strptime(f"{date_str} {current_minutes // 60:02d}:{current_minutes % 60:02d}",
                                              "%Y-%m-%d %H:%M")
            if date_str == today_str and slot_datetime < now:
                current_minutes += settings.slot_duration
                continue

        # Проверяем, не пересекается ли слот с занятыми интервалами
        has_conflict = False
        for busy_start, busy_end in busy_intervals:
            if intervals_overlap(slot_start_minutes, slot_end_minutes, busy_start, busy_end):
                has_conflict = True
                break

        if not has_conflict:
            # Форматируем время для слота
            time_str = f"{current_minutes // 60:02d}:{current_minutes % 60:02d}"
            slots.append(time_str)

        # Переходим к следующему базовому слоту
        current_minutes += settings.slot_duration

    return slots


# Клавиатуры
def get_main_menu_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("📅 Записаться на прием", callback_data='book_appointment')],
        [InlineKeyboardButton("📋 Мои записи", callback_data='my_appointments')],
        [InlineKeyboardButton("❌ Отменить запись", callback_data='cancel_appointment')]
    ]

    if is_admin:
        keyboard.append([InlineKeyboardButton("🔧 Панель мастера", callback_data='admin_panel')])

    return InlineKeyboardMarkup(keyboard)


def get_admin_menu_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("📊 Статистика записей", callback_data='admin_stats')],
        [InlineKeyboardButton("📅 Активные записи по дням", callback_data='admin_active')],
        [InlineKeyboardButton("✅ Завершенные записи", callback_data='view_completed_appointments')],
        [InlineKeyboardButton("🗓 Управление графиком", callback_data='admin_schedule')],
        [InlineKeyboardButton("💅 Управление услугами", callback_data='manage_services')],
        [InlineKeyboardButton("🏠 В главное меню", callback_data='main_menu')]
    ]
    return InlineKeyboardMarkup(keyboard)


def get_schedule_menu_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("🕐 Изменить рабочее время", callback_data='change_work_time')],
        [InlineKeyboardButton("📅 Изменить рабочие дни", callback_data='change_work_days_menu')],
        [InlineKeyboardButton("🎯 Изменить длительность слота", callback_data='change_slot_duration_menu')],
        [InlineKeyboardButton("📅 Управление выходными", callback_data='manage_day_offs')],
        [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]
    ]
    return InlineKeyboardMarkup(keyboard)


def get_services_keyboard() -> InlineKeyboardMarkup:
    services = db.services

    keyboard = []
    row = []
    for i, service in enumerate(services):
        # Показываем длительность услуги на кнопке
        duration = db.service_durations.get(service, db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч{minutes}м" if hours > 0 else f"{minutes}м"
        button_text = f"{service} ({duration_text})"
        row.append(InlineKeyboardButton(button_text, callback_data=f'service_{service}'))
        if len(row) == 2 or i == len(services) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='main_menu')])

    return InlineKeyboardMarkup(keyboard)


def get_services_management_keyboard() -> InlineKeyboardMarkup:
    """Клавиатура управления услугами"""
    keyboard = [
        [InlineKeyboardButton("➕ Добавить услугу", callback_data='add_service')],
        [InlineKeyboardButton("➖ Удалить услугу", callback_data='remove_service')],
        [InlineKeyboardButton("✏️ Изменить услугу", callback_data='edit_service')],
        [InlineKeyboardButton("⏱ Управление длительностями", callback_data='manage_durations')],
        [InlineKeyboardButton("📋 Показать все услуги", callback_data='list_services')],
        [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]
    ]
    return InlineKeyboardMarkup(keyboard)


def get_dates_keyboard(year: int = None, month: int = None) -> InlineKeyboardMarkup:
    """Клавиатура выбора даты в виде календаря на месяц"""
    now = datetime.now()

    # Если год и месяц не указаны, используем текущий месяц
    if year is None:
        year = now.year
    if month is None:
        month = now.month

    # Русские названия месяцев
    months_ru = [
        'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
        'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь'
    ]

    # Русские названия дней недели (сокращенные)
    days_ru = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

    # Получаем календарь на указанный месяц
    cal = calendar.monthcalendar(year, month)

    # Создаем клавиатуру
    keyboard = []

    # 1. Верхняя плашка с месяцем и годом
    month_name = months_ru[month - 1]
    header_text = f"{month_name} {year}"
    keyboard.append([InlineKeyboardButton(header_text, callback_data='ignore')])

    # 2. Дни недели (строчка с Пн, Вт, Ср, Чт, Пт, Сб, Вс)
    weekdays_row = []
    for day_name in days_ru:
        weekdays_row.append(InlineKeyboardButton(day_name, callback_data='ignore'))
    keyboard.append(weekdays_row)

    # 3. Даты месяца (по неделям)
    today_str = now.strftime("%Y-%m-%d")
    current_date = now.date()

    for week in cal:
        week_row = []
        for day in week:
            if day == 0:  # Пустой день (другой месяц)
                week_row.append(InlineKeyboardButton(" ", callback_data='ignore'))
            else:
                # Формируем дату
                date_str = f"{year}-{month:02d}-{day:02d}"
                date_obj = datetime.strptime(date_str, "%Y-%m-%d").date()

                # Проверяем, прошла ли дата (сравниваем только даты, без времени)
                if date_obj < current_date:
                    # Прошедшая дата - НЕ ПОКАЗЫВАЕМ
                    week_row.append(InlineKeyboardButton(" ", callback_data='ignore'))
                else:
                    # Проверяем доступность даты
                    # Базовая проверка - есть ли свободные слоты в принципе
                    has_any_slots = False

                    # Проверяем, не выходной ли это день
                    if date_str not in db.settings.day_offs and date_obj.weekday() in db.settings.work_days:
                        # Проверяем, есть ли хотя бы один доступный слот
                        # Используем базовую длительность для проверки
                        slots = generate_time_slots(date_str, service=None, include_past=False)
                        has_any_slots = len(slots) > 0

                    if date_str == today_str:
                        # Сегодняшний день
                        if has_any_slots:
                            button_text = f"•{day}•"  # Доступно сегодня
                        else:
                            button_text = f"({day})"  # Сегодня нет слотов
                    else:
                        # Другой день
                        if has_any_slots:
                            button_text = str(day)  # Доступная дата
                        else:
                            button_text = f"[{day}]"  # Нет свободных слотов

                    if has_any_slots:
                        week_row.append(InlineKeyboardButton(button_text, callback_data=f'date_{date_str}'))
                    else:
                        week_row.append(InlineKeyboardButton(button_text, callback_data='ignore'))

        # Добавляем неделю только если в ней есть активные кнопки
        has_active_buttons = any(btn.text.strip() and btn.text not in [' ', '( )', '[ ]'] for btn in week_row)
        if has_active_buttons:
            keyboard.append(week_row)

    # 4. Кнопки навигации (только стрелки влево/вправо)
    nav_row = []

    # Предыдущий месяц
    if month == 1:
        prev_month = 12
        prev_year = year - 1
    else:
        prev_month = month - 1
        prev_year = year

    nav_row.append(InlineKeyboardButton("◀️", callback_data=f'prev_month_{prev_year}_{prev_month}'))

    # Пробел посередине вместо кнопки "Сегодня"
    nav_row.append(InlineKeyboardButton(" ", callback_data='ignore'))

    # Следующий месяц
    if month == 12:
        next_month = 1
        next_year = year + 1
    else:
        next_month = month + 1
        next_year = year

    nav_row.append(InlineKeyboardButton("▶️", callback_data=f'next_month_{next_year}_{next_month}'))

    keyboard.append(nav_row)

    # 5. Кнопка "Назад"
    keyboard.append([InlineKeyboardButton("← Назад", callback_data='book_appointment')])

    return InlineKeyboardMarkup(keyboard)


# Хендлеры команд
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /start"""
    user = update.effective_user
    is_admin = user.id == ADMIN_ID

    welcome_text = (
        f"Привет, {user.first_name}!\n\n"
        f"👋 Добро пожаловать в бот маникюрного салона!\n\n"
        f"Вы можете:\n"
        f"📅 - Записаться на прием\n"
        f"📋 - Просмотреть свои записи\n"
        f"❌ - Отменить запись\n"
    )

    if is_admin:
        welcome_text += "\n🔧 У вас есть доступ к панели мастера!"

    await update.message.reply_text(
        welcome_text,
        reply_markup=get_main_menu_keyboard(is_admin)
    )

    return States.MAIN_MENU


async def main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Возврат в главное меню"""
    query = update.callback_query
    await query.answer()

    is_admin = query.from_user.id == ADMIN_ID

    await query.edit_message_text(
        "Главное меню:",
        reply_markup=get_main_menu_keyboard(is_admin)
    )

    return States.MAIN_MENU


# Хендлеры для клиентов
async def book_appointment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало процесса записи"""
    query = update.callback_query
    await query.answer()

    await query.edit_message_text(
        "Выберите услугу:",
        reply_markup=get_services_keyboard()
    )

    return States.CHOOSING_SERVICE


async def choose_service(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выбор услуги"""
    query = update.callback_query
    await query.answer()

    service = query.data.split('_')[1]
    context.user_data['service'] = service

    # Получаем длительность выбранной услуги для информации
    service_duration = db.service_durations.get(service, db.settings.slot_duration)
    hours = service_duration // 60
    minutes = service_duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    await query.edit_message_text(
        f"Вы выбрали: **{service}**\n"
        f"⏱ Примерное время выполнения: {duration_text}\n\n"
        f"Выберите дату:",
        reply_markup=get_dates_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.CHOOSING_DATE


async def choose_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выбор даты из календаря"""
    query = update.callback_query
    await query.answer()

    data = query.data

    # Если предыдущий месяц
    if data.startswith('prev_month_'):
        parts = data.split('_')
        year = int(parts[2])
        month = int(parts[3])

        await query.edit_message_text(
            "Выберите дату из календаря:\n\n",
            reply_markup=get_dates_keyboard(year, month)
        )
        return States.CHOOSING_DATE

    # Если следующий месяц
    elif data.startswith('next_month_'):
        parts = data.split('_')
        year = int(parts[2])
        month = int(parts[3])

        await query.edit_message_text(
            "Выберите дату из календаря:\n\n",
            reply_markup=get_dates_keyboard(year, month)
        )
        return States.CHOOSING_DATE

    # Если выбрана конкретная дата
    elif data.startswith('date_'):
        date = data.split('_')[1]
        context.user_data['date'] = date

        # Генерируем временные слоты С УЧЕТОМ ДЛИТЕЛЬНОСТИ УСЛУГИ
        service = context.user_data.get('service')
        slots = generate_time_slots(date, service=service, include_past=False)

        if not slots:
            # Возвращаемся к календарю с сообщением об ошибке
            await query.edit_message_text(
                "❌ На эту дату нет свободных слотов для выбранной услуги.\n"
                "Пожалуйста, выберите другую дату:",
                reply_markup=get_dates_keyboard()
            )
            return States.CHOOSING_DATE

        # Продолжаем как обычно - выбор времени
        return await process_date_selection(update, context, date)

    # Если кнопка "Назад"
    elif data == 'book_appointment':
        await query.edit_message_text(
            "Выберите услугу:",
            reply_markup=get_services_keyboard()
        )
        return States.CHOOSING_SERVICE

    return States.CHOOSING_DATE


async def back_to_dates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Возврат к выбору даты через календарь"""
    query = update.callback_query
    await query.answer()

    # Просто показываем календарь текущего месяца
    await query.edit_message_text(
        "Выберите дату из календаря:\n\n",
        reply_markup=get_dates_keyboard()
    )

    return States.CHOOSING_DATE


async def process_date_selection(update: Update, context: ContextTypes.DEFAULT_TYPE, date: str):
    """Обработка выбранной даты и переход к выбору времени"""
    query = update.callback_query

    # Получаем выбранную услугу
    service = context.user_data.get('service')

    # Генерируем временные слоты С УЧЕТОМ ДЛИТЕЛЬНОСТИ УСЛУГИ
    slots = generate_time_slots(date, service=service, include_past=False)

    if not slots:
        # Возвращаемся к календарю
        date_obj = datetime.strptime(date, "%Y-%m-%d")
        await query.edit_message_text(
            "❌ На эту дату больше нет свободных слотов для выбранной услуги.\n"
            "Пожалуйста, выберите другую дату:",
            reply_markup=get_dates_keyboard(date_obj.year, date_obj.month)
        )
        return States.CHOOSING_DATE

    # Получаем длительность услуги для отображения
    service_duration = db.service_durations.get(service, db.settings.slot_duration)
    hours = service_duration // 60
    minutes = service_duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    # Создаем клавиатуру со слотами
    keyboard = []
    row = []

    # Форматируем дату красиво
    date_obj = datetime.strptime(date, "%Y-%m-%d")
    date_display = date_obj.strftime("%d.%m.%Y")

    # Создаем кнопки
    for i, time_slot in enumerate(slots):
        # Определяем эмодзи для утренних/дневных/вечерних часов
        hour = int(time_slot.split(':')[0])
        if hour < 12:
            emoji = "🌅"
        elif hour < 17:
            emoji = "☀️"
        else:
            emoji = "🌙"

        row.append(InlineKeyboardButton(f"{emoji} {time_slot}", callback_data=f'time_{time_slot}'))

        if len(row) == 3 or i == len(slots) - 1:
            keyboard.append(row)
            row = []

    # Кнопка для возврата к календарю - используем простой callback_data
    keyboard.append([InlineKeyboardButton("« Выбрать другую дату", callback_data='back_to_calendar')])

    await query.edit_message_text(
        f"📅 **{date_display}**\n"
        f"💅 **Услуга:** {service}\n"
        f"⏱ **Длительность:** {duration_text}\n"
        f"Доступно **{len(slots)}** окон для записи\n"
        f"Выберите удобное время:",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.CHOOSING_TIME


async def choose_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выбор времени"""
    query = update.callback_query
    await query.answer()

    # Обработка кнопки «Выбрать другую дату»
    if query.data == 'back_to_calendar':
        # Получаем месяц из сохраненной даты или текущий месяц
        if 'date' in context.user_data:
            date_str = context.user_data['date']
            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
            year = date_obj.year
            month = date_obj.month
        else:
            now = datetime.now()
            year = now.year
            month = now.month

        await query.edit_message_text(
            "Выберите дату из календаря:\n\n",
            reply_markup=get_dates_keyboard(year, month)
        )
        return States.CHOOSING_DATE

    # Обработка кнопок навигации календаря
    if query.data.startswith(('prev_month_', 'next_month_')):
        return await choose_date(update, context)

    # Если это кнопка "Назад" к услугам
    if query.data == 'book_appointment':
        return await choose_date(update, context)

    # Остальная логика выбора времени
    time = query.data.split('_')[1]

    # Проверяем, что дата еще сохранена в контексте
    if 'date' not in context.user_data:
        await query.edit_message_text(
            "Пожалуйста, выберите дату заново:",
            reply_markup=get_dates_keyboard()
        )
        return States.CHOOSING_DATE

    # Получаем текущую дату и время
    now = datetime.now()
    selected_date = context.user_data['date']

    # Создаем datetime для выбранного времени
    try:
        selected_datetime = datetime.strptime(f"{selected_date} {time}", "%Y-%m-%d %H:%M")
    except ValueError:
        await query.edit_message_text(
            "Ошибка формата времени. Пожалуйста, выберите время заново.",
            reply_markup=get_dates_keyboard()
        )
        return States.CHOOSING_DATE

    # Проверяем, не прошло ли уже выбранное время
    if selected_datetime < now:
        # Генерируем доступные слоты для этой даты заново
        service = context.user_data.get('service')
        slots = generate_time_slots(selected_date, service=service, include_past=False)

        if not slots:
            await query.edit_message_text(
                "❌ На эту дату больше нет свободных слотов для выбранной услуги.\n"
                "Пожалуйста, выберите другую дату:",
                reply_markup=get_dates_keyboard()
            )
            return States.CHOOSING_DATE

        # Получаем длительность услуги для отображения
        service_duration = db.service_durations.get(service, db.settings.slot_duration)
        hours = service_duration // 60
        minutes = service_duration % 60
        duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

        # Создаем клавиатуру со слотами
        keyboard = []
        row = []

        # Форматируем дату красиво
        date_obj = datetime.strptime(selected_date, "%Y-%m-%d")
        date_display = date_obj.strftime("%d.%m.%Y")

        # Создаем кнопки
        for i, time_slot in enumerate(slots):
            # Определяем эмодзи для утренних/дневных/вечерних часов
            hour = int(time_slot.split(':')[0])
            if hour < 12:
                emoji = "🌅"
            elif hour < 17:
                emoji = "☀️"
            else:
                emoji = "🌙"

            row.append(InlineKeyboardButton(f"{emoji} {time_slot}", callback_data=f'time_{time_slot}'))

            if len(row) == 3 or i == len(slots) - 1:
                keyboard.append(row)
                row = []

        # Кнопка для возврата к календарю
        keyboard.append([InlineKeyboardButton("« Выбрать другую дату", callback_data='back_to_calendar')])

        await query.edit_message_text(
            f"⏰ **Время {time} уже прошло!**\n\n"
            f"📅 **{date_display}**\n"
            f"💅 **Услуга:** {service}\n"
            f"⏱ **Длительность:** {duration_text}\n"
            f"Доступно **{len(slots)}** окон для записи\n"
            f"Выберите удобное время:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.MARKDOWN
        )
        return States.CHOOSING_TIME

    # Если время корректно, сохраняем его
    context.user_data['time'] = time

    await query.edit_message_text(
        "Введите ваше имя:"
    )

    return States.ENTERING_NAME


async def enter_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ввод имени"""
    name = update.message.text
    context.user_data['name'] = name

    await update.message.reply_text(
        "Введите ваш номер телефона:"
    )

    return States.ENTERING_PHONE


async def enter_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ввод телефона"""
    phone = update.message.text.strip()

    # Удаляем все нецифровые символы
    clean_phone = ''.join(filter(str.isdigit, phone))

    # Проверка номера телефона
    error_message = None

    if not clean_phone:
        error_message = "❌ Номер телефона должен содержать цифры."
    elif len(clean_phone) != 11:
        error_message = "❌ Номер телефона должен содержать 11 цифр."
    elif not clean_phone.startswith('8'):
        error_message = "❌ Номер телефона должен начинаться с цифры 8."

    if error_message:
        await update.message.reply_text(
            f"{error_message}\n"
            "Пожалуйста, введите номер в формате: 89123456789\n"
            "Введите ваш номер телефона еще раз:"
        )
        return States.ENTERING_PHONE

    # Сохраняем очищенный номер
    context.user_data['phone'] = clean_phone

    # Формируем подтверждение
    service = context.user_data['service']
    date = context.user_data['date']
    time = context.user_data['time']
    name = context.user_data['name']

    # Получаем длительность услуги
    service_duration = db.service_durations.get(service, db.settings.slot_duration)
    hours = service_duration // 60
    minutes = service_duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    date_obj = datetime.strptime(date, "%Y-%m-%d")
    date_display = date_obj.strftime("%d.%m.%Y")

    confirmation_text = (
        f"📋 Подтвердите запись:\n\n"
        f"👤 Имя: {name}\n"
        f"📞 Телефон: {clean_phone}\n"
        f"💅 Услуга: {service}\n"
        f"⏱ Длительность: {duration_text}\n"
        f"📅 Дата: {date_display}\n"
        f"⏰ Время: {time}\n"
    )

    keyboard = [
        [
            InlineKeyboardButton("✅ Подтвердить", callback_data='confirm_booking'),
            InlineKeyboardButton("❌ Отменить", callback_data='main_menu')
        ]
    ]

    await update.message.reply_text(
        confirmation_text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.CONFIRMATION


async def confirm_booking(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Подтверждение записи"""
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    service = context.user_data['service']
    date = context.user_data['date']
    time = context.user_data['time']
    name = context.user_data['name']
    phone = context.user_data['phone']

    # Получаем длительность услуги
    service_duration = db.service_durations.get(service, db.settings.slot_duration)

    # Проверяем, не прошло ли уже выбранное время
    now = datetime.now()

    # Создаем datetime для выбранного времени
    try:
        selected_datetime = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M")
    except ValueError:
        await query.edit_message_text(
            "Ошибка формата времени. Пожалуйста, начните запись заново.",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )
        context.user_data.clear()
        return States.MAIN_MENU

    # Если время записи уже прошло
    if selected_datetime < now:
        await query.edit_message_text(
            f"❌ Время {time} на дату {date} уже прошло.\n"
            f"Пожалуйста, выберите другое время для записи.",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )
        context.user_data.clear()
        return States.MAIN_MENU

    # Также проверяем, не занят ли уже этот слот (на случай параллельных записей)
    # ДОПОЛНИТЕЛЬНАЯ ПРОВЕРКА: убедимся, что слот все еще свободен
    slots = generate_time_slots(date, service=service, include_past=False)

    # Проверяем не только точное время, но и возможные пересечения
    time_obj = datetime.strptime(time, "%H:%M")
    selected_start_minutes = time_obj.hour * 60 + time_obj.minute
    selected_end_minutes = selected_start_minutes + service_duration

    # Получаем все активные записи на этот день
    day_appointments = [
        a for a in db.appointments
        if a.date == date and a.status == 'active'
    ]

    # Проверяем пересечения с существующими записями
    has_conflict = False
    for appointment in day_appointments:
        app_time = datetime.strptime(appointment.time, "%H:%M")
        app_start_minutes = app_time.hour * 60 + app_time.minute
        app_duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
            appointment.service, db.settings.slot_duration)
        app_end_minutes = app_start_minutes + app_duration

        # Проверяем пересечение интервалов
        if not (selected_end_minutes <= app_start_minutes or selected_start_minutes >= app_end_minutes):
            has_conflict = True
            break

    if has_conflict or time not in slots:
        await query.edit_message_text(
            f"❌ Время {time} на дату {date} уже занято.\n"
            f"Пожалуйста, выберите другое время для записи.",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )
        context.user_data.clear()
        return States.MAIN_MENU

    # Создаем запись
    current_time = datetime.now(BOT_TIMEZONE)
    appointment_id = f"APPT{current_time.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8].upper()}"
    appointment = Appointment(
        id=appointment_id,
        user_id=user_id,
        user_name=name,
        phone=phone,
        service=service,
        date=date,
        time=time,
        status='active',
        created_at=current_time.strftime("%Y-%m-%d %H:%M:%S"),
        duration=service_duration  # Сохраняем длительность
    )

    db.appointments.append(appointment)
    db.save_appointments()

    date_obj = datetime.strptime(date, "%Y-%m-%d")
    date_display = date_obj.strftime("%d.%m.%Y")

    hours = service_duration // 60
    minutes = service_duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    await query.edit_message_text(
        f"✅ Запись успешно создана!\n\n"
        f"📅 Дата: {date_display}\n"
        f"⏰ Время: {time}\n"
        f"💅 Услуга: {service}\n"
        f"⏱ Длительность: {duration_text}\n"
        f"👤 Имя: {name}\n\n"
        f"За день до приема я напомню вам о визите!",
        reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
    )

    await send_voice_message(
        context.bot,
        user_id,
        (
            f"Здравствуйте, {name}! Ваша запись успешно создана. "
            f"{spoken_date(date)} в {time}, услуга {service}, "
            f"длительность {spoken_duration(service_duration)}. "
            f"Адрес салона: {SALON_ADDRESS}. "
            f"За день до визита я напомню вам о записи. Ждём вас!"
        ),
    )

    # Отправляем уведомление мастеру о новой записи
    notification_message = (
        f"📋 **НОВАЯ ЗАПИСЬ!**\n\n"
        f"📅 **Дата:** {date_display}\n"
        f"🕐 **Время:** {time}\n"
        f"⏱ **Длительность:** {duration_text}\n"
        f"👤 **Клиент:** {name}\n"
        f"📞 **Телефон:** `{phone}`\n"
        f"💅 **Услуга:** {service}\n"
        f"🆔 **ID записи:** `{appointment_id}`\n\n"
        f"⏱ **Запись создана:** {current_time.strftime('%H:%M:%S')}"
    )

    # Отправляем уведомление через контекст, если он доступен
    if context:
        await send_notification_to_master(context, notification_message)
    else:
        # Если контекст не доступен, пытаемся отправить через application
        try:
            if update.application:
                await send_immediate_notification(update.application, notification_message)
        except Exception as e:
            logger.error(f"Не удалось отправить уведомление мастеру о новой записи: {e}")

    # Очищаем user_data
    context.user_data.clear()

    return States.MAIN_MENU


async def complete_appointment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ручное завершение записи (для админа)"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Получаем активные записи
    active_appointments = [a for a in db.appointments if a.status == 'active']

    if not active_appointments:
        await query.edit_message_text(
            "📭 Нет активных записей для завершения.",
            reply_markup=get_admin_menu_keyboard()
        )
        return States.ADMIN_MENU

    # Сортируем по дате и времени (от ближайшей к дальнейшей)
    active_appointments.sort(key=lambda x: (x.date, x.time))

    # Создаем клавиатуру с записями
    keyboard = []
    for app in active_appointments:
        date_display = datetime.strptime(app.date, "%Y-%m-%d").strftime("%d.%m.%Y")
        duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                          db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч{minutes}м" if hours > 0 else f"{minutes}м"
        button_text = f"✅ {date_display} {app.time} - {app.user_name} ({app.service}, {duration_text})"
        keyboard.append([InlineKeyboardButton(button_text, callback_data=f'complete_{app.id}')])

    # Добавляем кнопки навигации
    keyboard.append([InlineKeyboardButton("🔙 Назад к активным записям", callback_data='admin_active')])
    keyboard.append([InlineKeyboardButton("🏠 В меню мастера", callback_data='admin_panel')])

    await query.edit_message_text(
        "✅ **Выберите запись для завершения:**\n\n"
        "Записи отсортированы от ближайшей к дальнейшей.",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.ADMIN_MENU


async def complete_selected_appointment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Завершение выбранной записи"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    appointment_id = query.data.removeprefix('complete_')

    # Находим и завершаем запись
    for app in db.appointments:
        if app.id == appointment_id:
            app.status = 'completed'
            date_display = datetime.strptime(app.date, "%Y-%m-%d").strftime("%d.%m.%Y")
            duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                              db.settings.slot_duration)
            hours = duration // 60
            minutes = duration % 60
            duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

            keyboard = [
                [InlineKeyboardButton("✅ Завершить еще запись", callback_data='complete_appointment')],
                [InlineKeyboardButton("📋 Активные записи", callback_data='admin_active')],
                [InlineKeyboardButton("🏠 В меню мастера", callback_data='admin_panel')]
            ]

            await query.edit_message_text(
                f"✅ **Запись успешно завершена!**\n\n"
                f"📅 **Дата:** {date_display}\n"
                f"⏰ **Время:** {app.time}\n"
                f"⏱ **Длительность:** {duration_text}\n"
                f"👤 **Клиент:** {app.user_name}\n"
                f"📞 **Телефон:** `{app.phone}`\n"
                f"💅 **Услуга:** {app.service}\n\n"
                f"Запись перемещена в архив завершенных.",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode=ParseMode.MARKDOWN
            )

            # Отправляем уведомление мастеру о завершении (для логирования)
            notification_message = (
                f"✅ **ЗАПИСЬ ЗАВЕРШЕНА**\n\n"
                f"📅 **Дата:** {date_display}\n"
                f"🕐 **Время:** {app.time}\n"
                f"⏱ **Длительность:** {duration_text}\n"
                f"👤 **Клиент:** {app.user_name}\n"
                f"💅 **Услуга:** {app.service}\n"
                f"🆔 **ID:** `{app.id}`\n\n"
                f"⏱ **Завершено вручную:** {datetime.now().strftime('%H:%M:%S')}"
            )

            await send_notification_to_master(context, notification_message)
            break

    db.save_appointments()
    return States.ADMIN_MENU


async def my_appointments(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Просмотр записей пользователя"""
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    # Получаем активные записи пользователя
    user_appointments = [
        app for app in db.appointments
        if app.user_id == user_id and app.status == 'active'
    ]

    if not user_appointments:
        await query.edit_message_text(
            "У вас нет активных записей.",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )
        return States.MAIN_MENU

    # СОРТИРОВКА: по дате и времени, от ближайшей к дальнейшей
    user_appointments.sort(key=lambda x: (x.date, x.time))

    text = "📋 Ваши активные записи:\n\n"

    # Добавляем нумерацию для наглядности
    for i, app in enumerate(user_appointments, 1):
        date_obj = datetime.strptime(app.date, "%Y-%m-%d")
        date_display = date_obj.strftime("%d.%m.%Y")
        duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                          db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

        text += f"📅 **{i}. {date_display} {app.time}**\n"
        text += f"   Услуга: {app.service}\n"
        text += f"   Длительность: {duration_text}\n\n"

    keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data='main_menu')]]

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.MAIN_MENU


async def cancel_appointment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена записи"""
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id

    # Получаем активные записи пользователя
    user_appointments = [
        app for app in db.appointments
        if app.user_id == user_id and app.status == 'active'
    ]

    if not user_appointments:
        await query.edit_message_text(
            "У вас нет активных записей для отмены.",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )
        return States.MAIN_MENU

    # СОРТИРОВКА: по дате и времени, от ближайшей к дальнейшей
    user_appointments.sort(key=lambda x: (x.date, x.time))

    # Создаем клавиатуру с записями для отмены
    keyboard = []
    for app in user_appointments:
        date_display = datetime.strptime(app.date, "%Y-%m-%d").strftime("%d.%m")
        duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                          db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч{minutes}м" if hours > 0 else f"{minutes}м"
        button_text = f"❌ {date_display} {app.time} - {app.service} ({duration_text})"
        keyboard.append([InlineKeyboardButton(button_text, callback_data=f'cancel_{app.id}')])

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='main_menu')])

    await query.edit_message_text(
        "Выберите запись для отмены (отсортировано от ближайшей к дальнейшей):",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.MAIN_MENU


async def cancel_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена выбранной записи"""
    query = update.callback_query
    await query.answer()

    appointment_id = query.data.removeprefix('cancel_')
    user_id = query.from_user.id

    # Находим запись для отмены
    cancelled_appointment = None
    for app in db.appointments:
        if app.id == appointment_id and app.user_id == user_id:
            app.status = 'cancelled'
            cancelled_appointment = app
            break

    if cancelled_appointment:
        db.save_appointments()

        date_obj = datetime.strptime(cancelled_appointment.date, "%Y-%m-%d")
        date_display = date_obj.strftime("%d.%m.%Y")
        duration = cancelled_appointment.duration if hasattr(cancelled_appointment,
                                                             'duration') else db.service_durations.get(
            cancelled_appointment.service, db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

        await query.edit_message_text(
            f"✅ Запись успешно отменена!\n\n"
            f"📅 Дата: {date_display}\n"
            f"⏰ Время: {cancelled_appointment.time}\n"
            f"💅 Услуга: {cancelled_appointment.service}\n"
            f"⏱ Длительность: {duration_text}",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )

        # Отправляем уведомление мастеру об отмене
        notification_message = (
            f"❌ **ОТМЕНА ЗАПИСИ!**\n\n"
            f"📅 **Дата:** {date_display}\n"
            f"🕐 **Время:** {cancelled_appointment.time}\n"
            f"⏱ **Длительность:** {duration_text}\n"
            f"👤 **Клиент:** {cancelled_appointment.user_name}\n"
            f"📞 **Телефон:** `{cancelled_appointment.phone}`\n"
            f"💅 **Услуга:** {cancelled_appointment.service}\n"
            f"🆔 **ID записи:** `{cancelled_appointment.id}`\n\n"
            f"⏱ **Отменено:** {datetime.now().strftime('%H:%M:%S')}\n"
            f"👤 **Отменил:** клиент"
        )

        await send_notification_to_master(context, notification_message)
    else:
        await query.edit_message_text(
            "❌ Не удалось найти запись для отмены.",
            reply_markup=get_main_menu_keyboard(user_id == ADMIN_ID)
        )

    return States.MAIN_MENU


# Хендлеры для мастера (админа)
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Панель администратора"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        await query.edit_message_text(
            "У вас нет доступа к этой панели.",
            reply_markup=get_main_menu_keyboard(False)
        )
        return States.MAIN_MENU

    await query.edit_message_text(
        "🔧 Панель мастера:",
        reply_markup=get_admin_menu_keyboard()
    )

    return States.ADMIN_MENU


async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Статистика записей"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Сначала обновляем статусы записей
    db.auto_complete_past_appointments()

    # Статистика
    total = len(db.appointments)
    active = len([a for a in db.appointments if a.status == 'active'])
    cancelled = len([a for a in db.appointments if a.status == 'cancelled'])
    completed = len([a for a in db.appointments if a.status == 'completed'])

    # Статистика по датам (завершенные за последние 7 дней)
    week_ago = datetime.now() - timedelta(days=7)
    recent_completed = []

    for app in db.appointments:
        if app.status == 'completed':
            try:
                app_date = datetime.strptime(app.date, "%Y-%m-%d")
                if app_date >= week_ago:
                    recent_completed.append(app)
            except ValueError:
                continue

    # Статистика по услугам
    services_stats = {}
    services_duration_stats = {}  # Общее время по услугам
    for app in db.appointments:
        if app.status == 'completed':
            services_stats[app.service] = services_stats.get(app.service, 0) + 1
            duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                              db.settings.slot_duration)
            services_duration_stats[app.service] = services_duration_stats.get(app.service, 0) + duration

    services_text = ""
    for service, count in services_stats.items():
        total_hours = services_duration_stats[service] // 60
        total_minutes = services_duration_stats[service] % 60
        duration_text = f"{total_hours}ч {total_minutes}м" if total_hours > 0 else f"{total_minutes}м"
        services_text += f"  • {service}: {count} записей, всего времени: {duration_text}\n"

    text = (
        f"📊 Статистика записей:\n\n"
        f"📈 **Общая статистика:**\n"
        f"Всего записей: {total}\n"
        f"✅ Активных: {active}\n"
        f"❌ Отменено: {cancelled}\n"
        f"✅ Завершено: {completed}\n\n"
        f"📅 **Завершено за последние 7 дней:** {len(recent_completed)}\n\n"
        f"💅 **Статистика по завершенным услугам:**\n{services_text}"
    )

    # Убираем кнопку завершения записей из статистики
    keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]]

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.ADMIN_MENU


async def admin_active_appointments(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Активные записи по дням"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Группируем записи по датам
    appointments_by_date = {}
    for app in db.appointments:
        if app.status == 'active':
            if app.date not in appointments_by_date:
                appointments_by_date[app.date] = []
            appointments_by_date[app.date].append(app)

    if not appointments_by_date:
        text = "📭 Нет активных записей."
        keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]]
    else:
        text = "📅 Активные записи по дням:\n\n"

        for date in sorted(appointments_by_date.keys()):
            date_obj = datetime.strptime(date, "%Y-%m-%d")
            date_display = date_obj.strftime("%d.%m.%Y")

            text += f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            text += f"📅 **{date_display}**\n"
            text += f"━━━━━━━━━━━━━━━━━━━━━━━━\n\n"

            # Сортируем записи по времени
            appointments_by_date[date].sort(key=lambda x: x.time)

            for i, app in enumerate(appointments_by_date[date], 1):
                duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                                  db.settings.slot_duration)
                hours = duration // 60
                minutes = duration % 60
                duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

                text += f"   **{i}. Время:** {app.time}\n"
                text += f"   **Клиент:** {app.user_name}\n"
                text += f"   **Телефон:** `{app.phone}`\n"
                text += f"   **Услуга:** {app.service}\n"
                text += f"   **Длительность:** {duration_text}\n"
                text += f"   **Создано:** {app.created_at}\n"
                text += f"   **ID:** `{app.id}`\n"
                text += f"   {'─' * 22}\n\n"

            # Подсчет количества записей на день
            text += f"📊 **Итого на день:** {len(appointments_by_date[date])} записей\n\n"

        # Общая статистика
        total_active = sum(len(apps) for apps in appointments_by_date.values())
        text += f"\n📈 **Всего активных записей:** {total_active}\n"

        # Добавляем кнопку для завершения записей
        keyboard = [
            [InlineKeyboardButton("✅ Завершить запись", callback_data='complete_appointment')],
            [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]
        ]

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.ADMIN_MENU


async def admin_schedule_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Меню управления графиком"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings

    # Текущие настройки
    work_days_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    active_days = ", ".join([work_days_names[d] for d in settings.work_days])

    text = (
        f"🗓 Управление графиком:\n\n"
        f"**Текущие настройки:**\n"
        f"📅 Рабочие дни: {active_days}\n"
        f"⏰ Время работы: {settings.work_start} - {settings.work_end}\n"
        f"🎯 Базовый слот: {settings.slot_duration} мин\n"
        f"📅 Выходные дни: {len(settings.day_offs)} дней\n"
    )

    await query.edit_message_text(
        text,
        reply_markup=get_schedule_menu_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.ADMIN_SCHEDULE


# Изменение рабочего времени
async def change_work_time_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало изменения рабочего времени"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings

    keyboard = [
        [
            InlineKeyboardButton("🕐 Изменить начало", callback_data='change_start_time'),
            InlineKeyboardButton("🕔 Изменить конец", callback_data='change_end_time')
        ],
        [InlineKeyboardButton("🔄 Изменить оба", callback_data='change_both_times')],
        [InlineKeyboardButton("🔙 Назад", callback_data='admin_schedule')]
    ]

    text = (
        f"🕐 Изменение рабочего времени:\n\n"
        f"Текущие настройки:\n"
        f"⏰ Начало работы: {settings.work_start}\n"
        f"⏰ Конец работы: {settings.work_end}\n\n"
        f"Выберите, что хотите изменить:"
    )

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.CHANGE_WORK_TIME


async def change_start_time_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик изменения времени начала"""
    query = update.callback_query
    await query.answer()

    context.user_data['action'] = 'change_start_time'

    await query.edit_message_text(
        "Введите новое время начала работы в формате ЧЧ:ММ\n"
        "Например: 09:00\n\n"
        f"Текущее время начала: {db.settings.work_start}",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
        ])
    )

    return States.CHANGE_WORK_TIME


async def change_end_time_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик изменения времени окончания"""
    query = update.callback_query
    await query.answer()

    context.user_data['action'] = 'change_end_time'

    await query.edit_message_text(
        "Введите новое время окончания работы в формате ЧЧ:ММ\n"
        "Например: 19:00\n\n"
        f"Текущее время окончания: {db.settings.work_end}",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
        ])
    )

    return States.CHANGE_WORK_TIME


async def change_both_times_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Изменение обоих времен"""
    query = update.callback_query
    await query.answer()

    context.user_data['action'] = 'change_both_times'
    context.user_data['step'] = 'start'

    await query.edit_message_text(
        "Введите новое время начала работы в формате ЧЧ:ММ\n"
        "Например: 09:00\n\n"
        f"Текущее время начала: {db.settings.work_start}\n"
        f"Текущее время окончания: {db.settings.work_end}",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
        ])
    )

    return States.CHANGE_WORK_TIME


async def back_to_work_time_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Возврат в меню изменения рабочего времени"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Очищаем временные данные
    context.user_data.pop('action', None)
    context.user_data.pop('step', None)
    context.user_data.pop('new_start_time', None)

    return await change_work_time_start(update, context)


async def save_work_time_changes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сохранение изменений рабочего времени"""
    text = update.message.text.strip()
    action = context.user_data.get('action')

    # Проверка формата времени
    if not re.match(r'^([0-1][0-9]|2[0-3]):([0-5][0-9])$', text):
        await update.message.reply_text(
            "❌ Неверный формат времени. Используйте ЧЧ:ММ (например, 09:00)\n"
            "Попробуйте еще раз:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
            ])
        )
        return States.CHANGE_WORK_TIME

    if action == 'change_both_times':
        step = context.user_data.get('step')

        if step == 'start':
            context.user_data['new_start_time'] = text
            context.user_data['step'] = 'end'

            await update.message.reply_text(
                f"✅ Время начала установлено: {text}\n\n"
                "Теперь введите новое время окончания работы в формате ЧЧ:ММ\n"
                "Например: 19:00",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
                ])
            )
            return States.CHANGE_WORK_TIME
        elif step == 'end':
            new_start = context.user_data.get('new_start_time')
            new_end = text

            # Проверка логики времени
            start_dt = datetime.strptime(new_start, "%H:%M")
            end_dt = datetime.strptime(new_end, "%H:%M")

            if start_dt >= end_dt:
                await update.message.reply_text(
                    "❌ Время начала не может быть позже или равно времени окончания\n"
                    "Попробуйте еще раз:",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
                    ])
                )
                return States.CHANGE_WORK_TIME

            # Сохраняем изменения
            db.settings.work_start = new_start
            db.settings.work_end = new_end
            db.save_settings()

            # Очищаем временные данные
            context.user_data.pop('action', None)
            context.user_data.pop('step', None)
            context.user_data.pop('new_start_time', None)

            await update.message.reply_text(
                f"✅ Время работы успешно изменено!\n\n"
                f"🕐 Начало: {new_start}\n"
                f"🕔 Окончание: {new_end}",
                reply_markup=get_schedule_menu_keyboard()
            )
            return States.ADMIN_SCHEDULE

    elif action == 'change_start_time':
        new_start = text
        current_end = db.settings.work_end

        # Проверка логики времени
        start_dt = datetime.strptime(new_start, "%H:%M")
        end_dt = datetime.strptime(current_end, "%H:%M")

        if start_dt >= end_dt:
            await update.message.reply_text(
                "❌ Время начала не может быть позже или равно времени окончания\n"
                "Попробуйте еще раз:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад", callback_data='back_to_work_time')]
                ])
            )
            return States.CHANGE_WORK_TIME

        # Сохраняем изменения
        db.settings.work_start = new_start
        db.save_settings()

        # Очищаем временные данные
        context.user_data.pop('action', None)

        await update.message.reply_text(
            f"✅ Время начала работы изменено на {new_start}",
            reply_markup=get_schedule_menu_keyboard()
        )
        return States.ADMIN_SCHEDULE

    elif action == 'change_end_time':
        new_end = text
        current_start = db.settings.work_start

        # Проверка логики времени
        start_dt = datetime.strptime(current_start, "%H:%M")
        end_dt = datetime.strptime(new_end, "%H:%M")

        if end_dt <= start_dt:
            await update.message.reply_text(
                "❌ Время окончания не может быть раньше или равно времени начала\n"
                "Попробуйте еще раз:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад", callback_data='change_work_time')]
                ])
            )
            return States.CHANGE_WORK_TIME

        # Сохраняем изменения
        db.settings.work_end = new_end
        db.save_settings()

        # Очищаем временные данные
        context.user_data.pop('action', None)

        await update.message.reply_text(
            f"✅ Время окончания работы изменено на {new_end}",
            reply_markup=get_schedule_menu_keyboard()
        )
        return States.ADMIN_SCHEDULE

    return States.CHANGE_WORK_TIME


# Изменение рабочих дней
async def change_work_days_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Меню изменения рабочих дней"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings
    work_days_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

    # Создаем клавиатуру для выбора дней
    keyboard = []
    row = []

    for i, day_name in enumerate(work_days_names):
        is_selected = i in settings.work_days
        emoji = "✅" if is_selected else "❌"
        button_text = f"{emoji} {day_name}"
        row.append(InlineKeyboardButton(button_text, callback_data=f'toggle_day_{i}'))

        if len(row) == 3 or i == len(work_days_names) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("✅ Сохранить", callback_data='save_work_days')])
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_schedule')])

    current_days = ", ".join([work_days_names[d] for d in settings.work_days])

    await query.edit_message_text(
        f"📅 Изменение рабочих дней:\n\n"
        f"Текущие рабочие дни: {current_days}\n\n"
        f"Нажмите на день, чтобы включить/выключить его:\n"
        f"✅ - рабочий день\n"
        f"❌ - выходной день",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    # Сохраняем текущие дни во временные данные
    context.user_data['selected_days'] = settings.work_days.copy()

    return States.CHANGE_WORK_DAYS


async def toggle_work_day(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Переключение выбора рабочего дня"""
    query = update.callback_query
    await query.answer()

    day_index = int(query.data.split('_')[2])
    selected_days = context.user_data.get('selected_days', [])

    if day_index in selected_days:
        selected_days.remove(day_index)
    else:
        selected_days.append(day_index)

    # Сортируем дни
    selected_days.sort()
    context.user_data['selected_days'] = selected_days

    # Обновляем клавиатуру
    settings = db.settings
    work_days_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

    keyboard = []
    row = []

    for i, day_name in enumerate(work_days_names):
        is_selected = i in selected_days
        emoji = "✅" if is_selected else "❌"
        button_text = f"{emoji} {day_name}"
        row.append(InlineKeyboardButton(button_text, callback_data=f'toggle_day_{i}'))

        if len(row) == 3 or i == len(work_days_names) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("✅ Сохранить", callback_data='save_work_days')])
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_schedule')])

    current_days = ", ".join([work_days_names[d] for d in selected_days])

    await query.edit_message_text(
        f"📅 Изменение рабочих дней:\n\n"
        f"Выбранные рабочие дни: {current_days}\n\n"
        f"Нажмите на день, чтобы включить/выключить его:\n"
        f"✅ - рабочий день\n"
        f"❌ - выходной день",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.CHANGE_WORK_DAYS


async def save_work_days(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сохранение рабочих дней"""
    query = update.callback_query
    await query.answer()

    selected_days = context.user_data.get('selected_days', [])

    if not selected_days:
        await query.answer("❌ Должен быть хотя бы один рабочий день!", show_alert=True)
        return States.CHANGE_WORK_DAYS

    db.settings.work_days = selected_days
    db.save_settings()

    work_days_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    active_days = ", ".join([work_days_names[d] for d in selected_days])

    # Очищаем временные данные
    context.user_data.pop('selected_days', None)

    await query.edit_message_text(
        f"✅ Рабочие дни обновлены!\n\n"
        f"Новые рабочие дни: {active_days}",
        reply_markup=get_schedule_menu_keyboard()
    )

    return States.ADMIN_SCHEDULE


# Изменение длительности слотов
async def change_slot_duration_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Меню изменения длительности слотов"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings

    # Рассчитываем возможные длительности
    start_time = datetime.strptime(settings.work_start, "%H:%M")
    end_time = datetime.strptime(settings.work_end, "%H:%M")
    work_duration_minutes = (end_time - start_time).seconds // 60

    # Создаем кнопки для всех возможных длительностей
    possible_durations = [15, 20, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180]

    keyboard = []
    row = []

    for i, duration in enumerate(possible_durations):
        # Проверяем, делится ли рабочий день на эту длительность
        if work_duration_minutes % duration == 0:
            button_text = f"{duration} мин"
            row.append(InlineKeyboardButton(button_text, callback_data=f'set_duration_{duration}'))

            # 3 кнопки в строке
            if len(row) == 3:
                keyboard.append(row)
                row = []

    # Добавляем оставшиеся кнопки
    if row:
        keyboard.append(row)

    # Добавляем кнопку для ввода произвольного значения
    keyboard.append([InlineKeyboardButton("✏️ Ввести свое значение", callback_data='custom_duration')])

    # Кнопка назад
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_schedule')])

    text = (
        f"🎯 Изменение базового слота:\n\n"
        f"Текущий базовый слот: **{settings.slot_duration} минут**\n"
        f"Длительность рабочего дня: **{work_duration_minutes} минут**\n\n"
        f"Базовый слот используется для:\n"
        f"• Выравнивания времени начала записей\n"
        f"• Услуг без специфической длительности\n"
        f"• Генерации календаря\n\n"
        f"Выберите новую длительность базового слота:"
    )

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.CHANGE_SLOT_DURATION


async def custom_duration_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ввод произвольной длительности слота"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings

    # Рассчитываем длительность рабочего дня
    start_time = datetime.strptime(settings.work_start, "%H:%M")
    end_time = datetime.strptime(settings.work_end, "%H:%M")
    work_duration_minutes = (end_time - start_time).seconds // 60

    # Показываем примеры возможных значений
    possible_durations = []
    for duration in [15, 20, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165, 180]:
        if work_duration_minutes % duration == 0:
            possible_durations.append(str(duration))

    examples_text = ", ".join(possible_durations) if possible_durations else str(work_duration_minutes)

    await query.edit_message_text(
        f"✏️ **Введите произвольную длительность базового слота**\n\n"
        f"Текущий базовый слот: {settings.slot_duration} минут\n"
        f"Длительность рабочего дня: {work_duration_minutes} минут\n\n"
        f"📝 **Формат:** целое число (например: 45)\n\n"
        f"💡 **Рекомендуемые значения:** {examples_text}\n"
        f"*(должны делить {work_duration_minutes} минут без остатка)*\n\n"
        f"Введите длительность в минутах:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад к выбору", callback_data='back_to_duration_menu')]
        ]),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.CHANGE_SLOT_DURATION


async def set_slot_duration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Установка длительности слота"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Проверяем, нажата ли кнопка с произвольным вводом
    if query.data == 'custom_duration':
        return await custom_duration_input(update, context)

    # Если это кнопка "назад к выбору"
    if query.data == 'back_to_duration_menu':
        return await change_slot_duration_menu(update, context)

    # Получаем выбранную длительность
    duration = int(query.data.split('_')[2])
    settings = db.settings

    # Проверяем, делится ли рабочий день на эту длительность без остатка
    start_time = datetime.strptime(settings.work_start, "%H:%M")
    end_time = datetime.strptime(settings.work_end, "%H:%M")
    work_duration_minutes = (end_time - start_time).seconds // 60

    if work_duration_minutes % duration != 0:
        # Показываем ошибку, но не блокируем выбор
        slots_per_day = work_duration_minutes / duration
        slots_int = int(slots_per_day)
        remainder = work_duration_minutes % duration

        keyboard = [
            [InlineKeyboardButton("✅ Все равно применить", callback_data=f'force_duration_{duration}')],
            [InlineKeyboardButton("🔙 Выбрать другую длительность", callback_data='back_to_duration_menu')]
        ]

        await query.edit_message_text(
            f"⚠️ **Внимание:**\n\n"
            f"Выбранная длительность базового слота ({duration} мин) не делит рабочий день равномерно.\n\n"
            f"📊 **Расчет:**\n"
            f"• Рабочий день: {work_duration_minutes} минут\n"
            f"• Длительность слота: {duration} минут\n"
            f"• Получится: {slots_int} полных слотов\n"
            f"• Останется: {remainder} минут в конце дня\n\n"
            f"⚠️ *Если применить эту длительность, {remainder} минут в конце дня будут недоступны для записи.*\n\n"
            f"Выберите действие:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.MARKDOWN
        )
        return States.CHANGE_SLOT_DURATION

    # Если длительность подходит, сохраняем
    return await apply_slot_duration(update, context, duration)


async def force_duration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Принудительное применение длительности с предупреждением"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    duration = int(query.data.split('_')[2])

    # Применяем длительность
    return await apply_slot_duration(update, context, duration)


async def apply_slot_duration(update: Update, context: ContextTypes.DEFAULT_TYPE, duration: int):
    """Применение выбранной длительности слота"""
    if isinstance(update, Update) and update.callback_query:
        query = update.callback_query
        await query.answer()
    else:
        query = None

    settings = db.settings

    # Рассчитываем слоты
    start_time = datetime.strptime(settings.work_start, "%H:%M")
    end_time = datetime.strptime(settings.work_end, "%H:%M")
    work_duration_minutes = (end_time - start_time).seconds // 60
    slots_count = work_duration_minutes // duration
    remainder = work_duration_minutes % duration

    # Сохраняем изменения
    db.settings.slot_duration = duration
    db.save_settings()

    # Формируем сообщение
    message_text = f"✅ Базовый слот изменен на **{duration} минут**\n\n"

    if remainder == 0:
        message_text += f"📊 **Результат:**\n• {slots_count} базовых слотов по {duration} минут\n• Рабочий день заполнен полностью ✅"
    else:
        message_text += f"📊 **Результат:**\n• {slots_count} базовых слотов по {duration} минут\n• {remainder} минут в конце дня будут недоступны ⚠️"

    message_text += f"\n\n💡 **Примечание:** Длительности услуг остаются без изменений."

    if query:
        await query.edit_message_text(
            message_text,
            reply_markup=get_schedule_menu_keyboard(),
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        await update.message.reply_text(
            message_text,
            reply_markup=get_schedule_menu_keyboard(),
            parse_mode=ParseMode.MARKDOWN
        )

    return States.ADMIN_SCHEDULE


async def handle_custom_duration_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ввода произвольной длительности"""
    text = update.message.text.strip()

    try:
        duration = int(text)

        if duration <= 0:
            await update.message.reply_text(
                "❌ Длительность должна быть положительным числом.\n"
                "Попробуйте еще раз:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад к выбору", callback_data='back_to_duration_menu')]
                ])
            )
            return States.CHANGE_SLOT_DURATION

        if duration > 480:  # 8 часов
            await update.message.reply_text(
                "❌ Слишком большая длительность (максимум 480 минут).\n"
                "Попробуйте еще раз:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад к выбору", callback_data='back_to_duration_menu')]
                ])
            )
            return States.CHANGE_SLOT_DURATION

        # Применяем выбранную длительность
        return await apply_slot_duration(update, context, duration)

    except ValueError:
        await update.message.reply_text(
            f"❌ Неверный формат: '{text}' не является целым числом.\n"
            "Введите целое число (например: 45):",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад к выбору", callback_data='back_to_duration_menu')]
            ])
        )
        return States.CHANGE_SLOT_DURATION


# Управление услугами
async def manage_services(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Меню управления услугами"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    services_text = "\n".join([f"  • {service}" for service in db.services])

    await query.edit_message_text(
        f"💅 Управление услугами:\n\n"
        f"Текущие услуги ({len(db.services)}):\n{services_text}\n\n"
        f"Выберите действие:",
        reply_markup=get_services_management_keyboard()
    )

    return States.MANAGE_SERVICES


async def add_service_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало добавления услуги"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    await query.edit_message_text(
        "Введите название новой услуги:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Назад", callback_data='manage_services')]
        ])
    )

    return States.ADD_SERVICE


async def add_service_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сохранение новой услуги"""
    new_service = update.message.text.strip()

    if not new_service:
        await update.message.reply_text(
            "❌ Название услуги не может быть пустым.\n"
            "Попробуйте еще раз:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_services')]
            ])
        )
        return States.ADD_SERVICE

    if new_service in db.services:
        await update.message.reply_text(
            f"❌ Услуга '{new_service}' уже существует.\n"
            "Введите другое название:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_services')]
            ])
        )
        return States.ADD_SERVICE

    # Добавляем услугу
    db.services.append(new_service)
    db.save_services()

    # Устанавливаем длительность по умолчанию (базовый слот)
    db.service_durations[new_service] = db.settings.slot_duration
    db.save_service_durations()

    await update.message.reply_text(
        f"✅ Услуга '{new_service}' успешно добавлена!\n"
        f"⏱ Длительность установлена по умолчанию: {db.settings.slot_duration} минут",
        reply_markup=get_services_management_keyboard()
    )

    return States.MANAGE_SERVICES


async def remove_service_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало удаления услуги"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    if not db.services:
        await query.edit_message_text(
            "❌ Нет услуг для удаления.",
            reply_markup=get_services_management_keyboard()
        )
        return States.MANAGE_SERVICES

    # Создаем клавиатуру с услугами для удаления
    keyboard = []
    row = []
    for i, service in enumerate(db.services):
        row.append(InlineKeyboardButton(f"❌ {service}", callback_data=f'remove_service_{i}'))
        if len(row) == 2 or i == len(db.services) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='manage_services')])

    await query.edit_message_text(
        "Выберите услугу для удаления:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.REMOVE_SERVICE


async def remove_service_execute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Удаление выбранной услуги"""
    query = update.callback_query
    await query.answer()

    service_index = int(query.data.split('_')[2])

    if 0 <= service_index < len(db.services):
        removed_service = db.services[service_index]
        db.services.pop(service_index)
        db.save_services()

        # Удаляем также длительность услуги
        if removed_service in db.service_durations:
            del db.service_durations[removed_service]
            db.save_service_durations()

        await query.edit_message_text(
            f"✅ Услуга '{removed_service}' успешно удалена!",
            reply_markup=get_services_management_keyboard()
        )
    else:
        await query.edit_message_text(
            "❌ Ошибка: услуга не найдена.",
            reply_markup=get_services_management_keyboard()
        )

    return States.MANAGE_SERVICES


async def edit_service_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало изменения услуги"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    if not db.services:
        await query.edit_message_text(
            "❌ Нет услуг для изменения.",
            reply_markup=get_services_management_keyboard()
        )
        return States.MANAGE_SERVICES

    # Создаем клавиатуру с услугами для изменения
    keyboard = []
    row = []
    for i, service in enumerate(db.services):
        row.append(InlineKeyboardButton(f"✏️ {service}", callback_data=f'edit_service_{i}'))
        if len(row) == 2 or i == len(db.services) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='manage_services')])

    await query.edit_message_text(
        "Выберите услугу для изменения:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.EDIT_SERVICE


async def edit_service_select(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выбор услуги для изменения"""
    query = update.callback_query
    await query.answer()

    service_index = int(query.data.split('_')[2])

    if 0 <= service_index < len(db.services):
        old_service = db.services[service_index]
        context.user_data['editing_service_index'] = service_index
        context.user_data['editing_service_old'] = old_service

        await query.edit_message_text(
            f"Редактирование услуги: {old_service}\n\n"
            f"Введите новое название услуги:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_services')]
            ])
        )

    return States.EDIT_SERVICE


async def edit_service_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сохранение измененной услуги"""
    new_service = update.message.text.strip()
    service_index = context.user_data.get('editing_service_index')
    old_service = context.user_data.get('editing_service_old')

    if not new_service:
        await update.message.reply_text(
            "❌ Название услуги не может быть пустым.\n"
            "Попробуйте еще раз:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_services')]
            ])
        )
        return States.EDIT_SERVICE

    if new_service in db.services and new_service != old_service:
        await update.message.reply_text(
            f"❌ Услуга '{new_service}' уже существует.\n"
            "Введите другое название:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_services')]
            ])
        )
        return States.EDIT_SERVICE

    if 0 <= service_index < len(db.services):
        # Обновляем название услуги
        db.services[service_index] = new_service
        db.save_services()

        # Обновляем длительность, если она была
        if old_service in db.service_durations:
            db.service_durations[new_service] = db.service_durations.pop(old_service)
            db.save_service_durations()

        # Очищаем временные данные
        context.user_data.pop('editing_service_index', None)
        context.user_data.pop('editing_service_old', None)

        await update.message.reply_text(
            f"✅ Услуга изменена!\n"
            f"Старое название: {old_service}\n"
            f"Новое название: {new_service}",
            reply_markup=get_services_management_keyboard()
        )
    else:
        await update.message.reply_text(
            "❌ Ошибка: услуга не найдена.",
            reply_markup=get_services_management_keyboard()
        )

    return States.MANAGE_SERVICES


async def list_services(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Просмотр списка услуг"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    services_text = ""
    for i, service in enumerate(db.services):
        duration = db.service_durations.get(service, db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"
        services_text += f"{i + 1}. {service} ({duration_text})\n"

    await query.edit_message_text(
        f"📋 Список услуг ({len(db.services)}):\n\n{services_text}",
        reply_markup=get_services_management_keyboard()
    )

    return States.MANAGE_SERVICES


async def auto_complete_past_appointments(context: ContextTypes.DEFAULT_TYPE):
    """Автоматическое завершение записей, время которых уже прошло"""
    now = datetime.now()
    completed_today = []

    for appointment in db.appointments:
        if appointment.status == 'active':
            # Создаем datetime объект для времени записи
            try:
                appointment_datetime = datetime.strptime(
                    f"{appointment.date} {appointment.time}",
                    "%Y-%m-%d %H:%M"
                )

                # Используем длительность из записи или из настроек услуги
                duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
                    appointment.service, db.settings.slot_duration)

                # Если текущее время больше времени записи, завершаем
                if now > appointment_datetime + timedelta(minutes=duration):
                    appointment.status = 'completed'
                    completed_today.append(appointment.id)

                    # Логируем завершение
                    logger.info(
                        f"Автоматически завершена запись #{appointment.id} "
                        f"от {appointment.date} {appointment.time}"
                    )

            except Exception as e:
                logger.error(f"Ошибка при обработке записи {appointment.id}: {e}")
                continue

    if completed_today:
        db.save_appointments()
        logger.info(f"Автоматически завершено {len(completed_today)} записей")


async def view_completed_appointments(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Просмотр завершенных записей - только основные данные"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Получаем завершенные записи
    completed_appointments = [a for a in db.appointments if a.status == 'completed']

    if not completed_appointments:
        await query.edit_message_text(
            "📭 **Нет завершенных записей**\n\n"
            "Завершенные записи появятся здесь после:\n"
            "• Автоматического завершения (после времени записи + длительность)\n"
            "• Ручного завершения через меню активных записей",
            reply_markup=get_admin_menu_keyboard(),
            parse_mode=ParseMode.MARKDOWN
        )
        return States.ADMIN_MENU

    # Сортируем по дате (последние сначала) и по времени
    completed_appointments.sort(key=lambda x: (x.date, x.time), reverse=True)

    # Группируем по датам
    appointments_by_date = {}
    for app in completed_appointments:
        if app.date not in appointments_by_date:
            appointments_by_date[app.date] = []
        appointments_by_date[app.date].append(app)

    text = "📋 **Завершенные записи**\n\n"

    # Показываем последние 30 дней
    dates = sorted(appointments_by_date.keys(), reverse=True)[:30]

    total_shown = 0

    for date in dates:
        date_obj = datetime.strptime(date, "%Y-%m-%d")
        date_display = date_obj.strftime("%d.%m.%Y")

        # Определяем, сегодняшняя ли это дата
        today = datetime.now().strftime("%Y-%m-%d")
        if date == today:
            date_emoji = "✅"
        else:
            date_emoji = "✅"

        text += f"{date_emoji} **{date_display}**\n"
        text += "─" * 22 + "\n\n"

        # Сортируем записи на день по времени (от более ранних к более поздним)
        appointments_by_date[date].sort(key=lambda x: x.time, reverse=False)

        for app in appointments_by_date[date]:
            duration = app.duration if hasattr(app, 'duration') else db.service_durations.get(app.service,
                                                                                              db.settings.slot_duration)
            hours = duration // 60
            minutes = duration % 60
            duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

            text += f"   🕐 **{app.time}**\n"
            text += f"   👤 {app.user_name}\n"
            text += f"   📞 `{app.phone}`\n"
            text += f"   💅 {app.service}\n"
            text += f"   ⏱ {duration_text}\n"
            text += f"   {'·' * 20}\n\n"

            total_shown += 1

        text += f"   📊 **За день:** {len(appointments_by_date[date])} записей\n\n"

    # Общая статистика
    total_completed = len(completed_appointments)
    text += f"\n📈 **Всего завершенных записей:** {total_completed}\n"
    text += f"👁 **Показано:** {total_shown} записей\n"

    # Кнопки для навигации
    keyboard = [
        [InlineKeyboardButton("🔙 Назад", callback_data='admin_panel')]
    ]

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.ADMIN_MENU


async def send_notification_to_master(context: ContextTypes.DEFAULT_TYPE, message: str):
    """Отправка уведомления мастеру"""
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=message,
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"Уведомление отправлено мастеру: {message[:50]}...")
    except Exception as e:
        logger.error(f"Не удалось отправить уведомление мастеру: {e}")


async def send_immediate_notification(application, message: str):
    """Немедленная отправка уведомления мастеру"""
    try:
        await application.bot.send_message(
            chat_id=ADMIN_ID,
            text=message,
            parse_mode=ParseMode.MARKDOWN
        )
        logger.info(f"Немедленное уведомление мастеру: {message[:50]}...")
    except Exception as e:
        logger.error(f"Не удалось отправить немедленное уведомление мастеру: {e}")


async def send_confirmation_reminder_to_clients(context: ContextTypes.DEFAULT_TYPE):
    """Автоматическое напоминание и подтверждение записи за сутки до назначенной даты"""
    try:
        # Получаем завтрашнюю дату
        now = datetime.now(BOT_TIMEZONE)
        tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        tomorrow_display = datetime.strptime(tomorrow, "%Y-%m-%d").strftime("%d.%m.%Y")

        logger.info(f"🔔 Начинаю отправку напоминаний с подтверждением на завтра ({tomorrow_display})")

        # Находим все активные записи на завтра, которые еще не подтверждены
        tomorrow_appointments = [
            a for a in db.appointments
            if (
                a.date == tomorrow
                and a.status == 'active'
                and not a.confirmation_requested_at
                and not a.client_confirmed_at
            )
        ]

        if not tomorrow_appointments:
            logger.info(f"📭 Нет неподтвержденных записей на завтра ({tomorrow_display})")

            # Проверяем, есть ли вообще записи на завтра
            all_tomorrow_appointments = [
                a for a in db.appointments
                if a.date == tomorrow and a.status == 'active'
            ]

            if all_tomorrow_appointments:
                confirmed_appointments = [
                    a for a in all_tomorrow_appointments
                    if a.client_confirmed_at
                ]
                report_message = (
                    f"📊 **ОТЧЕТ О ПОДТВЕРЖДЕНИЯХ**\n\n"
                    f"📅 **Дата:** {tomorrow_display}\n\n"
                    f"✅ **Подтверждено клиентами:** {len(confirmed_appointments)}\n"
                    f"📨 **Запрос подтверждения уже отправлен:** {len(all_tomorrow_appointments) - len(confirmed_appointments)}\n"
                    f"⏱ **Проверка:** {datetime.now(BOT_TIMEZONE).strftime('%H:%M:%S')}"
                )
            else:
                report_message = (
                    f"📊 **ОТЧЕТ О ПОДТВЕРЖДЕНИЯХ**\n\n"
                    f"📅 **Дата:** {tomorrow_display}\n\n"
                    f"📭 **Записей на завтра нет**\n"
                    f"⏱ **Проверка:** {datetime.now(BOT_TIMEZONE).strftime('%H:%M:%S')}"
                )

            await send_notification_to_master(context, report_message)
            return

        logger.info(f"📋 Найдено {len(tomorrow_appointments)} неподтвержденных записей на завтра")

        # Сортируем записи по времени
        tomorrow_appointments.sort(key=lambda x: x.time)

        # Отправляем напоминания с подтверждением
        confirmed_count = 0
        cancelled_count = 0
        failed_count = 0
        failed_clients = []
        cancelled_clients = []

        for appointment in tomorrow_appointments:
            try:
                # Получаем длительность услуги
                duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
                    appointment.service, db.settings.slot_duration)
                hours = duration // 60
                minutes = duration % 60
                duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

                # Форматируем сообщение для клиента с кнопками подтверждения
                message = (
                    f"🔔 **ПОДТВЕРЖДЕНИЕ ЗАПИСИ НА ЗАВТРА**\n\n"
                    f"Уважаемый(ая) *{appointment.user_name}*,\n\n"
                    f"Напоминаем, что *завтра* у вас запись:\n\n"
                    f"📅 **Дата:** {tomorrow_display}\n"
                    f"🕐 **Время:** {appointment.time}\n"
                    f"💅 **Услуга:** {appointment.service}\n"
                    f"⏱ **Длительность:** {duration_text}\n"
                    f"📱 **Ваш телефон:** `{appointment.phone}`\n\n"
                    f"📍 **Адрес салона:** {SALON_ADDRESS}\n"
                    f"📞 **Телефон салона:** {SALON_PHONE}\n\n"
                    f"⚠️ **Пожалуйста, подтвердите, что придете на запись:**\n\n"
                    f"✅ **Подтвердить** - я приду на запись\n"
                    f"❌ **Отменить** - я не смогу прийти\n"
                    f"⏰ **Перенести** - мне нужно другое время\n\n"
                    f"_Если не подтвердите в течение 4 часов, запись может быть отменена_"
                )

                # Создаем клавиатуру с кнопками подтверждения
                keyboard = [
                    [
                        InlineKeyboardButton("✅ Подтвердить запись",
                                             callback_data=f"confirm_appointment_{appointment.id}"),
                        InlineKeyboardButton("❌ Отменить запись", callback_data=f"cancel_appointment_{appointment.id}")
                    ],
                    [
                        InlineKeyboardButton("⏰ Перенести запись",
                                             callback_data=f"reschedule_appointment_{appointment.id}")
                    ]
                ]

                await send_voice_message(
                    context.bot,
                    appointment.user_id,
                    (
                        f"Здравствуйте, {appointment.user_name}! "
                        f"Напоминаем, что завтра, {spoken_date(appointment.date)}, "
                        f"в {appointment.time} у вас запись на услугу {appointment.service}. "
                        f"Длительность {spoken_duration(duration)}. "
                        f"Адрес салона: {SALON_ADDRESS}. "
                        f"Пожалуйста, подтвердите визит кнопками в сообщении."
                    ),
                )

                # Отправляем сообщение с кнопками
                await context.bot.send_message(
                    chat_id=appointment.user_id,
                    text=message,
                    reply_markup=InlineKeyboardMarkup(keyboard),
                    parse_mode=ParseMode.MARKDOWN
                )

                # Отмечаем только факт отправки запроса. Подтверждение ставится после нажатия клиентом кнопки.
                appointment.confirmed_tomorrow = True
                appointment.confirmation_requested_at = now.strftime("%Y-%m-%d %H:%M:%S")
                confirmed_count += 1

                logger.info(f"✅ Запрос подтверждения отправлен клиенту: {appointment.user_name} ({appointment.time})")

                # Ждем 0.5 секунды между отправками
                await asyncio.sleep(0.5)

            except BadRequest as e:
                error_msg = str(e)
                if "chat not found" in error_msg or "user not found" in error_msg:
                    logger.warning(f"❌ Клиент не найден: {appointment.user_name} (user_id: {appointment.user_id})")
                    failed_reason = "клиент не найден в Telegram"
                elif "bot was blocked" in error_msg:
                    logger.warning(f"❌ Бот заблокирован: {appointment.user_name}")
                    failed_reason = "бот заблокирован"
                else:
                    logger.error(f"❌ Ошибка Telegram: {appointment.user_name} - {error_msg}")
                    failed_reason = "ошибка Telegram"

                failed_count += 1
                failed_clients.append({
                    'name': appointment.user_name,
                    'phone': appointment.phone,
                    'time': appointment.time,
                    'reason': failed_reason
                })

            except Exception as e:
                logger.error(f"❌ Неизвестная ошибка: {appointment.user_name} - {str(e)}")
                failed_count += 1
                failed_clients.append({
                    'name': appointment.user_name,
                    'phone': appointment.phone,
                    'time': appointment.time,
                    'reason': f"ошибка: {str(e)[:50]}"
                })

        # Сохраняем изменения в базе данных
        if confirmed_count > 0:
            db.save_appointments()
            logger.info(f"💾 Сохранены изменения для {confirmed_count} записей")

        # Формируем отчет для мастера
        report_message = (
            f"📊 **ОТЧЕТ О ПОДТВЕРЖДЕНИЯХ НА ЗАВТРА**\n\n"
            f"📅 **Дата:** {tomorrow_display}\n"
            f"⏱ **Время отправки:** {datetime.now(BOT_TIMEZONE).strftime('%H:%M:%S')}\n\n"
            f"📈 **Статистика отправки:**\n"
            f"✅ **Запросы отправлены:** {confirmed_count}\n"
            f"❌ **Не удалось отправить:** {failed_count}\n"
            f"📋 **Всего записей на завтра:** {len(tomorrow_appointments) + cancelled_count}\n\n"
        )

        # Добавляем список клиентов, которым отправлены запросы
        if confirmed_count > 0:
            report_message += "👤 **Клиенты, получившие запрос подтверждения:**\n"
            for appointment in tomorrow_appointments:
                if appointment.confirmation_requested_at:
                    duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
                        appointment.service, db.settings.slot_duration)
                    hours = duration // 60
                    minutes = duration % 60
                    duration_text = f"{hours}ч{minutes}м" if hours > 0 else f"{minutes}м"
                    report_message += f"• {appointment.user_name} ({appointment.time}, {duration_text}) - тел: {appointment.phone}\n"
            report_message += "\n"

        # Добавляем информацию о неудачных отправках
        if failed_count > 0:
            report_message += "⚠️ **Не удалось отправить следующим клиентам:**\n"
            for client in failed_clients[:5]:  # Ограничиваем 5 записями
                report_message += f"• {client['name']} ({client['time']}) - тел: {client['phone']}\n"
                report_message += f"  ❗ {client['reason']}\n"

            if failed_count > 5:
                report_message += f"\n... и еще {failed_count - 5} клиентов\n"

            report_message += "\n💡 **Рекомендация:** свяжитесь с этими клиентами по телефону\n"

        # Добавляем информацию об отмененных записях
        if cancelled_count > 0:
            report_message += f"\n🗑 **Автоматически отменено записей:** {cancelled_count}\n"
            for client in cancelled_clients[:3]:
                report_message += f"• {client['name']} ({client['time']})\n"

        # Добавляем инструкции для мастера
        report_message += (
            f"\n📋 **Инструкции:**\n"
            f"• Клиенты получили запрос на подтверждение записи\n"
            f"• Они могут подтвердить, отменить или перенести запись\n"
            f"• Неподтвержденные записи будут проверены через 4 часа\n"
            f"• Свяжитесь с клиентами, которым не удалось отправить запрос\n"
        )

        # Отправляем отчет мастеру
        await send_notification_to_master(context, report_message)

        logger.info(f"📨 Отчет отправлен мастеру. Отправлено: {confirmed_count}, Ошибки: {failed_count}")

        # Запускаем задачу для проверки неподтвержденных записей через 4 часа
        if confirmed_count > 0:
            # Рассчитываем время через 4 часа
            check_time = datetime.now(BOT_TIMEZONE) + timedelta(hours=4)

            # Запланируем проверку через 4 часа
            context.job_queue.run_once(
                check_unconfirmed_appointments,
                when=check_time,
                data={'date': tomorrow,
                      'appointment_ids': [a.id for a in tomorrow_appointments if a.confirmation_requested_at]},
                name=f"check_unconfirmed_{tomorrow}"
            )

            logger.info(f"⏰ Запланирована проверка неподтвержденных записей на {check_time.strftime('%H:%M')}")

        # Сохраняем детальный лог
        log_message = (
            f"Запросы подтверждения отправлены {datetime.now(BOT_TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Дата: {tomorrow_display}\n"
            f"Отправлено: {confirmed_count}\n"
            f"Ошибки: {failed_count}\n"
        )

        with open(DATA_DIR / 'confirmation_log.txt', 'a', encoding='utf-8') as f:
            f.write(log_message + "\n" + "=" * 50 + "\n")

    except Exception as e:
        logger.error(f"🔥 Критическая ошибка в функции подтверждения записей: {e}")

        # Отправляем ошибку мастеру
        error_message = (
            f"🔥 **КРИТИЧЕСКАЯ ОШИБКА ПРИ ОТПРАВКЕ ПОДТВЕРЖДЕНИЙ**\n\n"
            f"⏱ **Время:** {datetime.now(BOT_TIMEZONE).strftime('%H:%M:%S')}\n"
            f"📅 **Дата подтверждений:** {tomorrow if 'tomorrow' in locals() else 'неизвестно'}\n\n"
            f"❌ **Ошибка:** {str(e)[:200]}\n\n"
            f"⚠️ **Требуется ручная проверка!**"
        )

        try:
            await send_notification_to_master(context, error_message)
        except Exception as notify_error:
            logger.error(f"Не удалось отправить сообщение об ошибке мастеру: {notify_error}")


# ФУНКЦИЯ ДЛЯ ПРОВЕРКИ НЕПОДТВЕРЖДЕННЫХ ЗАПИСЕЙ
async def check_unconfirmed_appointments(context: ContextTypes.DEFAULT_TYPE):
    """Проверка неподтвержденных записей через 4 часа"""
    try:
        job_data = context.job.data
        date = job_data.get('date')
        appointment_ids = job_data.get('appointment_ids', [])

        if not date or not appointment_ids:
            logger.error("Нет данных для проверки неподтвержденных записей")
            return

        date_display = datetime.strptime(date, "%Y-%m-%d").strftime("%d.%m.%Y")
        logger.info(f"🔍 Проверяю неподтвержденные записи на {date_display}")

        # Находим неподтвержденные записи
        unconfirmed_appointments = []
        for app_id in appointment_ids:
            for appointment in db.appointments:
                if (
                    appointment.id == app_id
                    and appointment.status == 'active'
                    and not appointment.client_confirmed_at
                ):
                    unconfirmed_appointments.append(appointment)
                    break

        if not unconfirmed_appointments:
            logger.info(f"📭 Нет неподтвержденных записей на {date_display}")
            return

        logger.info(f"📋 Найдено {len(unconfirmed_appointments)} неподтвержденных записей")

        # Отправляем напоминание клиентам
        reminded_count = 0
        for appointment in unconfirmed_appointments:
            try:
                reminder_message = (
                    f"⏰ **ПОСЛЕДНЕЕ НАПОМИНАНИЕ**\n\n"
                    f"Вы еще не подтвердили запись на *завтра*:\n\n"
                    f"📅 **Дата:** {date_display}\n"
                    f"🕐 **Время:** {appointment.time}\n"
                    f"💅 **Услуга:** {appointment.service}\n\n"
                    f"⚠️ **Пожалуйста, подтвердите запись в течение часа,**\n"
                    f"иначе она будет автоматически отменена.\n\n"
                    f"Используйте кнопки в предыдущем сообщении для подтверждения."
                )

                await send_voice_message(
                    context.bot,
                    appointment.user_id,
                    (
                        f"Это последнее напоминание. "
                        f"Вы ещё не подтвердили запись на завтра, "
                        f"{spoken_date(appointment.date)}, в {appointment.time}, "
                        f"услуга {appointment.service}. "
                        f"Пожалуйста, подтвердите запись в течение часа, "
                        f"иначе она будет отменена."
                    ),
                )

                await context.bot.send_message(
                    chat_id=appointment.user_id,
                    text=reminder_message,
                    parse_mode=ParseMode.MARKDOWN
                )

                reminded_count += 1
                await asyncio.sleep(0.5)

            except Exception as e:
                logger.error(f"Не удалось отправить напоминание клиенту {appointment.user_name}: {e}")

        # Запланируем финальную проверку через 1 час
        final_check_time = datetime.now(BOT_TIMEZONE) + timedelta(hours=1)
        context.job_queue.run_once(
            cancel_unconfirmed_appointments,
            when=final_check_time,
            data={'date': date, 'appointment_ids': [a.id for a in unconfirmed_appointments]},
            name=f"final_check_{date}"
        )

        # Отправляем отчет мастеру
        report_message = (
            f"📊 **ПРОВЕРКА НЕПОДТВЕРЖДЕННЫХ ЗАПИСЕЙ**\n\n"
            f"📅 **Дата:** {date_display}\n"
            f"⏱ **Время проверки:** {datetime.now(BOT_TIMEZONE).strftime('%H:%M:%S')}\n\n"
            f"📋 **Неподтвержденных записей:** {len(unconfirmed_appointments)}\n"
            f"📨 **Напоминаний отправлено:** {reminded_count}\n\n"
            f"⚠️ **Через 1 час неподтвержденные записи будут отменены**\n"
            f"⏰ **Время отмены:** {final_check_time.strftime('%H:%M')}"
        )

        await send_notification_to_master(context, report_message)

    except Exception as e:
        logger.error(f"Ошибка при проверке неподтвержденных записей: {e}")


# ФУНКЦИЯ ДЛЯ АВТОМАТИЧЕСКОЙ ОТМЕНЫ НЕПОДТВЕРЖДЕННЫХ ЗАПИСЕЙ
async def cancel_unconfirmed_appointments(context: ContextTypes.DEFAULT_TYPE):
    """Автоматическая отмена неподтвержденных записей"""
    try:
        job_data = context.job.data
        date = job_data.get('date')
        appointment_ids = job_data.get('appointment_ids', [])

        if not date or not appointment_ids:
            logger.error("Нет данных для отмены неподтвержденных записей")
            return

        date_display = datetime.strptime(date, "%Y-%m-%d").strftime("%d.%m.%Y")
        logger.info(f"🗑 Отменяю неподтвержденные записи на {date_display}")

        # Отменяем неподтвержденные записи
        cancelled_count = 0
        cancelled_clients = []

        for app_id in appointment_ids:
            for appointment in db.appointments:
                if (
                    appointment.id == app_id
                    and appointment.status == 'active'
                    and not appointment.client_confirmed_at
                ):
                    # Отменяем запись
                    appointment.status = 'cancelled'
                    cancelled_count += 1
                    cancelled_clients.append({
                        'name': appointment.user_name,
                        'phone': appointment.phone,
                        'time': appointment.time,
                        'service': appointment.service
                    })
                    break

        # Сохраняем изменения
        if cancelled_count > 0:
            db.save_appointments()

        # Отправляем отчет мастеру
        report_message = (
            f"📊 **АВТОМАТИЧЕСКАЯ ОТМЕНА ЗАПИСЕЙ**\n\n"
            f"📅 **Дата:** {date_display}\n"
            f"⏱ **Время отмены:** {datetime.now(BOT_TIMEZONE).strftime('%H:%M:%S')}\n\n"
            f"❌ **Отменено записей:** {cancelled_count}\n\n"
        )

        if cancelled_count > 0:
            report_message += "👤 **Отмененные записи:**\n"
            for client in cancelled_clients:
                report_message += f"• {client['name']} ({client['time']}) - {client['service']}, тел: {client['phone']}\n"

        report_message += (
            f"\n💡 **Слоты освобождены и доступны для новых записей**"
        )

        await send_notification_to_master(context, report_message)

        logger.info(f"✅ Автоматически отменено {cancelled_count} неподтвержденных записей")

    except Exception as e:
        logger.error(f"Ошибка при автоматической отмене записей: {e}")


# ОБРАБОТЧИКИ ДЛЯ КНОПОК ПОДТВЕРЖДЕНИЯ
def find_active_appointment(appointment_id: str) -> Optional[Appointment]:
    """Поиск активной записи по ID."""
    for appointment in db.appointments:
        if appointment.id == appointment_id and appointment.status == 'active':
            return appointment
    return None


async def ensure_appointment_owner(query: CallbackQuery, appointment: Appointment) -> bool:
    """Проверка, что кнопку нажал владелец записи."""
    if query.from_user.id == appointment.user_id:
        return True

    logger.warning(
        "Пользователь %s попытался управлять чужой записью %s",
        query.from_user.id,
        appointment.id
    )
    await query.edit_message_text(
        "❌ У вас нет доступа к этой записи.",
        parse_mode=ParseMode.MARKDOWN
    )
    return False


async def handle_confirmation_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик кнопки подтверждения записи"""
    query = update.callback_query
    await query.answer()

    # Извлекаем ID записи и действие
    data = query.data
    if data.startswith('confirm_appointment_'):
        appointment_id = data.removeprefix('confirm_appointment_')
        return await confirm_appointment_handler(query, context, appointment_id)
    elif data.startswith('cancel_appointment_'):
        appointment_id = data.removeprefix('cancel_appointment_')
        return await cancel_via_confirmation_handler(query, context, appointment_id)
    elif data.startswith('reschedule_appointment_'):
        appointment_id = data.removeprefix('reschedule_appointment_')
        return await reschedule_appointment_handler(query, context, appointment_id)


async def confirm_appointment_handler(query: CallbackQuery, context: ContextTypes.DEFAULT_TYPE, appointment_id: str):
    """Обработчик подтверждения записи клиентом"""
    # Находим запись
    appointment = find_active_appointment(appointment_id)

    if not appointment:
        await query.edit_message_text(
            "❌ Запись не найдена или уже отменена.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    if not await ensure_appointment_owner(query, appointment):
        return

    appointment.client_confirmed_at = datetime.now(BOT_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
    db.save_appointments()

    # Получаем длительность услуги
    duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
        appointment.service, db.settings.slot_duration)
    hours = duration // 60
    minutes = duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    # Форматируем дату
    date_display = datetime.strptime(appointment.date, "%Y-%m-%d").strftime("%d.%m.%Y")

    # Обновляем сообщение
    await query.edit_message_text(
        f"✅ **ЗАПИСЬ ПОДТВЕРЖДЕНА!**\n\n"
        f"Спасибо за подтверждение!\n\n"
        f"📅 **Дата:** {date_display}\n"
        f"🕐 **Время:** {appointment.time}\n"
        f"💅 **Услуга:** {appointment.service}\n"
        f"⏱ **Длительность:** {duration_text}\n\n"
        f"📍 **Адрес:** {SALON_ADDRESS}\n"
        f"📞 **Телефон салона:** {SALON_PHONE}\n\n"
        f"⚠️ **Напоминание:**\n"
        f"• Пожалуйста, приходите за 5-10 минут до назначенного времени\n"
        f"• При опоздании более 15 минут запись может быть аннулирована\n\n"
        f"Ждем вас! ✨",
        parse_mode=ParseMode.MARKDOWN
    )

    await send_voice_message(
        context.bot,
        appointment.user_id,
        (
            f"Спасибо, {appointment.user_name}! Запись подтверждена. "
            f"Ждём вас {spoken_date(appointment.date)} в {appointment.time}, "
            f"услуга {appointment.service}. "
            f"Пожалуйста, приходите за 5-10 минут до назначенного времени. "
            f"Адрес салона: {SALON_ADDRESS}."
        ),
    )

    # Отправляем уведомление мастеру
    notification_message = (
        f"✅ **КЛИЕНТ ПОДТВЕРДИЛ ЗАПИСЬ**\n\n"
        f"👤 **Клиент:** {appointment.user_name}\n"
        f"📱 **Телефон:** `{appointment.phone}`\n"
        f"📅 **Дата:** {date_display}\n"
        f"🕐 **Время:** {appointment.time}\n"
        f"⏱ **Длительность:** {duration_text}\n"
        f"💅 **Услуга:** {appointment.service}\n\n"
        f"✅ **Запись подтверждена клиентом**"
    )

    await send_notification_to_master(context, notification_message)

    logger.info(f"Клиент {appointment.user_name} подтвердил запись {appointment_id}")


async def cancel_via_confirmation_handler(query: CallbackQuery, context: ContextTypes.DEFAULT_TYPE, appointment_id: str):
    """Обработчик отмены записи через подтверждение"""
    # Находим запись
    appointment = find_active_appointment(appointment_id)

    if not appointment:
        await query.edit_message_text(
            "❌ Запись не найдена или уже отменена.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    if not await ensure_appointment_owner(query, appointment):
        return

    # Отменяем запись
    appointment.status = 'cancelled'
    db.save_appointments()

    date_display = datetime.strptime(appointment.date, "%Y-%m-%d").strftime("%d.%m.%Y")
    duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
        appointment.service, db.settings.slot_duration)
    hours = duration // 60
    minutes = duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    # Обновляем сообщение
    await query.edit_message_text(
        f"❌ **ЗАПИСЬ ОТМЕНЕНА**\n\n"
        f"Ваша запись отменена:\n\n"
        f"📅 **Дата:** {date_display}\n"
        f"🕐 **Время:** {appointment.time}\n"
        f"💅 **Услуга:** {appointment.service}\n"
        f"⏱ **Длительность:** {duration_text}\n\n"
        f"Спасибо, что сообщили об отмене заранее!\n\n"
        f"Если захотите записаться снова, используйте меню '📅 Записаться на прием'",
        parse_mode=ParseMode.MARKDOWN
    )

    # Отправляем уведомление мастеру
    notification_message = (
        f"❌ **КЛИЕНТ ОТМЕНИЛ ЗАПИСЬ**\n\n"
        f"👤 **Клиент:** {appointment.user_name}\n"
        f"📱 **Телефон:** `{appointment.phone}`\n"
        f"📅 **Дата:** {date_display}\n"
        f"🕐 **Время:** {appointment.time}\n"
        f"⏱ **Длительность:** {duration_text}\n"
        f"💅 **Услуга:** {appointment.service}\n\n"
        f"❌ **Запись отменена клиентом через подтверждение**"
    )

    await send_notification_to_master(context, notification_message)

    logger.info(f"Клиент {appointment.user_name} отменил запись {appointment_id} через подтверждение")


async def reschedule_appointment_handler(query: CallbackQuery, context: ContextTypes.DEFAULT_TYPE, appointment_id: str):
    """Обработчик переноса записи"""
    # Находим запись
    appointment = find_active_appointment(appointment_id)

    if not appointment:
        await query.edit_message_text(
            "❌ Запись не найдена или уже отменена.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    if not await ensure_appointment_owner(query, appointment):
        return

    date_display = datetime.strptime(appointment.date, "%Y-%m-%d").strftime("%d.%m.%Y")
    duration = appointment.duration if hasattr(appointment, 'duration') else db.service_durations.get(
        appointment.service, db.settings.slot_duration)
    hours = duration // 60
    minutes = duration % 60
    duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"

    # Обновляем сообщение
    await query.edit_message_text(
        f"⏰ **ПЕРЕНОС ЗАПИСИ**\n\n"
        f"Вы хотите перенести запись:\n\n"
        f"📅 **Текущая дата:** {date_display}\n"
        f"🕐 **Текущее время:** {appointment.time}\n"
        f"💅 **Услуга:** {appointment.service}\n"
        f"⏱ **Длительность:** {duration_text}\n\n"
        f"Для переноса записи:\n"
        f"1. Сначала отмените текущую запись через меню '❌ Отменить запись'\n"
        f"2. Затем создайте новую запись через меню '📅 Записаться на прием'\n\n"
        f"Или свяжитесь с нами по телефону: {SALON_PHONE}",
        parse_mode=ParseMode.MARKDOWN
    )

    # Отправляем уведомление мастеру
    notification_message = (
        f"⏰ **КЛИЕНТ ХОЧЕТ ПЕРЕНЕСТИ ЗАПИСЬ**\n\n"
        f"👤 **Клиент:** {appointment.user_name}\n"
        f"📱 **Телефон:** `{appointment.phone}`\n"
        f"📅 **Текущая дата:** {date_display}\n"
        f"🕐 **Текущее время:** {appointment.time}\n"
        f"⏱ **Длительность:** {duration_text}\n"
        f"💅 **Услуга:** {appointment.service}\n\n"
        f"💡 **Клиент нажал 'Перенести запись'**\n"
        f"Свяжитесь с клиентом для уточнения деталей"
    )

    await send_notification_to_master(context, notification_message)

    logger.info(f"Клиент {appointment.user_name} хочет перенести запись {appointment_id}")


async def manage_day_offs_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Меню управления выходными днями"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings

    # Форматируем список выходных
    day_offs_text = "📅 **Список выходных дней:**\n\n"

    if not settings.day_offs:
        day_offs_text += "❌ Нет добавленных выходных дней\n"
    else:
        # Сортируем даты
        sorted_dates = sorted(settings.day_offs)
        for date_str in sorted_dates:
            try:
                date_obj = datetime.strptime(date_str, "%Y-%m-%d")
                date_display = date_obj.strftime("%d.%m.%Y")
                day_offs_text += f"❌ {date_display}\n"
            except ValueError:
                day_offs_text += f"❌ {date_str}\n"

    day_offs_text += f"\n📊 **Итого:** {len(settings.day_offs)} выходных дней"

    # Создаем клавиатуру БЕЗ кнопки "Очистить все"
    keyboard = [
        [InlineKeyboardButton("➕ Добавить выходной", callback_data='add_day_off')],
    ]

    # Показываем кнопку удаления только если есть что удалять
    if settings.day_offs:
        keyboard.append([InlineKeyboardButton("➖ Удалить выходной", callback_data='remove_day_off')])

    # Только кнопка "Назад"
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='admin_schedule')])

    await query.edit_message_text(
        day_offs_text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.MANAGE_DAY_OFFS


async def add_day_off_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало добавления выходного дня"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    # Показываем текущий месяц
    now = datetime.now()

    await query.edit_message_text(
        "📅 **Выберите дату для добавления в выходные:**\n\n"
        "Нажмите на дату в календаре, чтобы добавить её в выходные.\n"
        "❌ - уже выходной день\n"
        "🔢 - доступная дата\n",
        reply_markup=get_dates_for_day_off_keyboard(now.year, now.month)
    )

    return States.MANAGE_DAY_OFFS


def get_dates_for_day_off_keyboard(year: int = None, month: int = None) -> InlineKeyboardMarkup:
    """Клавиатура календаря для выбора дат выходных (без прошедших дат)"""
    now = datetime.now()
    current_date = now.date()

    if year is None:
        year = now.year
    if month is None:
        month = now.month

    # Русские названия месяцев
    months_ru = [
        'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
        'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь'
    ]

    # Русские названия дней недели
    days_ru = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

    # Получаем календарь
    cal = calendar.monthcalendar(year, month)

    # Создаем клавиатуру
    keyboard = []

    # Заголовок с месяцем и годом
    month_name = months_ru[month - 1]
    keyboard.append([InlineKeyboardButton(f"{month_name} {year}", callback_data='ignore')])

    # Дни недели
    weekdays_row = [InlineKeyboardButton(day, callback_data='ignore') for day in days_ru]
    keyboard.append(weekdays_row)

    # Даты
    settings = db.settings

    for week in cal:
        week_row = []
        for day in week:
            if day == 0:
                week_row.append(InlineKeyboardButton(" ", callback_data='ignore'))
            else:
                date_str = f"{year}-{month:02d}-{day:02d}"
                date_obj = datetime.strptime(date_str, "%Y-%m-%d").date()

                # Проверяем, прошла ли дата
                if date_obj < current_date:
                    # Прошедшие даты не показываем
                    week_row.append(InlineKeyboardButton(" ", callback_data='ignore'))
                else:
                    # Проверяем, уже ли это выходной
                    if date_str in settings.day_offs:
                        button_text = f"❌{day}"
                        callback_data = f'remove_day_off_{date_str}'
                    else:
                        button_text = str(day)
                        callback_data = f'add_day_off_{date_str}'

                    week_row.append(InlineKeyboardButton(button_text, callback_data=callback_data))

        # Добавляем неделю только если в ней есть активные кнопки
        has_active_buttons = any(
            btn.callback_data not in ['ignore', ''] and btn.text.strip() != ''
            for btn in week_row
        )
        if has_active_buttons:
            keyboard.append(week_row)

    # Навигация без кнопки "Сегодня"
    nav_row = []

    # Предыдущий месяц
    if month == 1:
        prev_month = 12
        prev_year = year - 1
    else:
        prev_month = month - 1
        prev_year = year

    nav_row.append(InlineKeyboardButton("◀️", callback_data=f'day_off_prev_{prev_year}_{prev_month}'))

    # Пустая кнопка посередине вместо "Сегодня"
    nav_row.append(InlineKeyboardButton(" ", callback_data='ignore'))

    # Следующий месяц
    if month == 12:
        next_month = 1
        next_year = year + 1
    else:
        next_month = month + 1
        next_year = year

    nav_row.append(InlineKeyboardButton("▶️", callback_data=f'day_off_next_{next_year}_{next_month}'))

    keyboard.append(nav_row)

    # Кнопка назад
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='manage_day_offs')])

    return InlineKeyboardMarkup(keyboard)


async def handle_day_off_date_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора даты выходного"""
    query = update.callback_query
    await query.answer()

    data = query.data

    # Навигация по месяцам
    if data.startswith('day_off_prev_'):
        parts = data.split('_')
        year = int(parts[3])
        month = int(parts[4])
        await query.edit_message_text(
            "📅 **Выберите дату для добавления в выходные:**\n\n"
            "Нажмите на дату в календаре, чтобы добавить её в выходные.\n"
            "❌ - уже выходной день\n"
            "🔢 - доступная дата\n",
            reply_markup=get_dates_for_day_off_keyboard(year, month)
        )
        return States.MANAGE_DAY_OFFS

    elif data.startswith('day_off_next_'):
        parts = data.split('_')
        year = int(parts[3])
        month = int(parts[4])
        await query.edit_message_text(
            "📅 **Выберите дату для добавления в выходные:**\n\n"
            "Нажмите на дату в календаре, чтобы добавить её в выходные.\n"
            "❌ - уже выходной день\n"
            "🔢 - доступная дата\n",
            reply_markup=get_dates_for_day_off_keyboard(year, month)
        )
        return States.MANAGE_DAY_OFFS

    # Добавление выходного
    elif data.startswith('add_day_off_'):
        date_str = data.split('_')[3]
        settings = db.settings

        if date_str not in settings.day_offs:
            settings.day_offs.append(date_str)
            db.save_settings()

            # Форматируем дату для отображения
            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
            date_display = date_obj.strftime("%d.%m.%Y")

            await query.answer(f"✅ {date_display} добавлен в выходные", show_alert=True)
        else:
            await query.answer(f"❌ {date_str} уже в списке выходных", show_alert=True)

        # Обновляем клавиатуру
        year = date_obj.year
        month = date_obj.month
        await query.edit_message_text(
            "📅 **Выберите дату для добавления в выходные:**\n\n"
            "Нажмите на дату в календаре, чтобы добавить её в выходные.\n"
            "❌ - уже выходной день\n"
            "🔢 - доступная дата\n",
            reply_markup=get_dates_for_day_off_keyboard(year, month)
        )
        return States.MANAGE_DAY_OFFS

    # Удаление выходного (из календаря)
    elif data.startswith('remove_day_off_'):
        date_str = data.split('_')[3]
        settings = db.settings

        if date_str in settings.day_offs:
            settings.day_offs.remove(date_str)
            db.save_settings()

            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
            date_display = date_obj.strftime("%d.%m.%Y")

            await query.answer(f"✅ {date_display} удален из выходных", show_alert=True)
        else:
            await query.answer(f"❌ {date_str} не найден в выходных", show_alert=True)

        # Обновляем клавиатуру
        year = date_obj.year
        month = date_obj.month
        await query.edit_message_text(
            "📅 **Выберите дату для добавления в выходные:**\n\n"
            "Нажмите на дату в календаре, чтобы добавить её в выходные.\n"
            "❌ - уже выходной день\n"
            "🔢 - доступная дата\n",
            reply_markup=get_dates_for_day_off_keyboard(year, month)
        )
        return States.MANAGE_DAY_OFFS

    # Кнопка назад
    elif data == 'manage_day_offs':
        return await manage_day_offs_menu(update, context)

    return States.MANAGE_DAY_OFFS


async def remove_day_off_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало удаления выходного дня"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    settings = db.settings

    if not settings.day_offs:
        await query.answer("❌ Нет добавленных выходных дней", show_alert=True)
        return await manage_day_offs_menu(update, context)

    # Форматируем список выходных
    day_offs_text = "🗑️ **Выберите выходной день для удаления:**\n\n"

    # Сортируем даты
    sorted_dates = sorted(settings.day_offs)
    for date_str in sorted_dates:
        try:
            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
            date_display = date_obj.strftime("%d.%m.%Y")
        except ValueError:
            date_display = date_str

        day_offs_text += f"❌ {date_display}\n"

    day_offs_text += f"\n📊 **Всего:** {len(settings.day_offs)} выходных дней"

    # Создаем клавиатуру с выходными днями
    keyboard = []

    for date_str in sorted_dates:
        try:
            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
            date_display = date_obj.strftime("%d.%m.%Y")
        except ValueError:
            date_display = date_str

        keyboard.append([
            InlineKeyboardButton(f"🗑️ {date_display}", callback_data=f'remove_specific_day_off_{date_str}')
        ])

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='manage_day_offs')])

    await query.edit_message_text(
        day_offs_text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return States.MANAGE_DAY_OFFS


async def remove_specific_day_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Удаление конкретного выходного дня из списка"""
    query = update.callback_query
    await query.answer()

    date_str = query.data.split('_')[4]
    settings = db.settings

    if date_str in settings.day_offs:
        settings.day_offs.remove(date_str)
        db.save_settings()

        date_obj = datetime.strptime(date_str, "%Y-%m-%d")
        date_display = date_obj.strftime("%d.%m.%Y")

        await query.answer(f"✅ {date_display} удален из выходных", show_alert=True)

        # Возвращаемся к списку выходных дней
        return await remove_day_off_start(update, context)
    else:
        await query.answer(f"❌ {date_str} не найден в выходных", show_alert=True)

    return States.MANAGE_DAY_OFFS


# Управление длительностями услуг
async def manage_service_durations(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Меню управления длительностями услуг"""
    query = update.callback_query
    await query.answer()

    if query.from_user.id != ADMIN_ID:
        return await main_menu(update, context)

    services = db.services
    durations_text = "⏱ **Длительности услуг:**\n\n"

    for service in services:
        duration = db.service_durations.get(service, db.settings.slot_duration)
        hours = duration // 60
        minutes = duration % 60
        duration_text = f"{hours}ч {minutes}м" if hours > 0 else f"{minutes}м"
        durations_text += f"• {service}: {duration_text}\n"

    durations_text += f"\n📊 **Всего услуг:** {len(services)}"

    # Создаем клавиатуру с услугами
    keyboard = []
    row = []
    for i, service in enumerate(services):
        row.append(InlineKeyboardButton(f"⏱ {service}", callback_data=f'set_duration_{service}'))
        if len(row) == 2 or i == len(services) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='manage_services')])

    await query.edit_message_text(
        durations_text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.MANAGE_SERVICE_DURATIONS


async def set_service_duration_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало установки длительности услуги"""
    query = update.callback_query
    await query.answer()

    service = query.data.split('_')[2]
    context.user_data['setting_duration_for'] = service

    current_duration = db.service_durations.get(service, db.settings.slot_duration)
    hours = current_duration // 60
    minutes = current_duration % 60

    # Клавиатура с популярными длительностями
    popular_durations = [
        ("30 минут", 30),
        ("45 минут", 45),
        ("1 час", 60),
        ("1.5 часа", 90),
        ("2 часа", 120),
        ("2.5 часа", 150),
        ("3 часа", 180)
    ]

    keyboard = []
    row = []
    for i, (text, minutes_value) in enumerate(popular_durations):
        row.append(InlineKeyboardButton(text, callback_data=f'duration_{minutes_value}'))
        if len(row) == 2 or i == len(popular_durations) - 1:
            keyboard.append(row)
            row = []

    keyboard.append([InlineKeyboardButton("✏️ Ввести свое значение", callback_data='custom_duration_input')])
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='manage_durations')])

    await query.edit_message_text(
        f"⏱ **Установка длительности для услуги:** {service}\n\n"
        f"Текущая длительность: {hours}ч {minutes}м\n\n"
        f"Выберите стандартную длительность или введите свою:",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode=ParseMode.MARKDOWN
    )

    return States.SET_SERVICE_DURATION


async def set_service_duration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Установка длительности услуги"""
    query = update.callback_query
    await query.answer()

    if query.data == 'custom_duration_input':
        await query.edit_message_text(
            "Введите длительность услуги в минутах:\n"
            "Примеры:\n"
            "• 30 (30 минут)\n"
            "• 90 (1.5 часа)\n"
            "• 120 (2 часа)\n\n"
            "Введите число:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_durations')]
            ])
        )
        return States.SET_SERVICE_DURATION

    if query.data.startswith('duration_'):
        minutes = int(query.data.split('_')[1])
        service = context.user_data.get('setting_duration_for')

        if service:
            db.service_durations[service] = minutes
            db.save_service_durations()

            hours = minutes // 60
            mins = minutes % 60
            duration_text = f"{hours}ч {mins}м" if hours > 0 else f"{mins}м"

            await query.edit_message_text(
                f"✅ Длительность услуги '{service}' установлена: {duration_text}",
                reply_markup=get_services_management_keyboard()
            )
            context.user_data.pop('setting_duration_for', None)
            return States.MANAGE_SERVICES

    return States.SET_SERVICE_DURATION


async def handle_custom_duration_input_service(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ввода произвольной длительности для услуги"""
    text = update.message.text.strip()
    service = context.user_data.get('setting_duration_for')

    if not service:
        await update.message.reply_text(
            "Ошибка: не выбрана услуга",
            reply_markup=get_services_management_keyboard()
        )
        return States.MANAGE_SERVICES

    try:
        minutes = int(text)

        if minutes <= 0:
            await update.message.reply_text(
                "❌ Длительность должна быть положительным числом.\n"
                "Попробуйте еще раз:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад", callback_data='manage_durations')]
                ])
            )
            return States.SET_SERVICE_DURATION

        if minutes > 480:  # 8 часов максимум
            await update.message.reply_text(
                "❌ Слишком большая длительность (максимум 480 минут = 8 часов).\n"
                "Попробуйте еще раз:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Назад", callback_data='manage_durations')]
                ])
            )
            return States.SET_SERVICE_DURATION

        # Устанавливаем длительность
        db.service_durations[service] = minutes
        db.save_service_durations()

        hours = minutes // 60
        mins = minutes % 60
        duration_text = f"{hours}ч {mins}м" if hours > 0 else f"{mins}м"

        await update.message.reply_text(
            f"✅ Длительность услуги '{service}' установлена: {duration_text}",
            reply_markup=get_services_management_keyboard()
        )

        context.user_data.pop('setting_duration_for', None)
        return States.MANAGE_SERVICES

    except ValueError:
        await update.message.reply_text(
            f"❌ Неверный формат: '{text}' не является числом.\n"
            "Введите целое число (например: 45 или 90):",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Назад", callback_data='manage_durations')]
            ])
        )
        return States.SET_SERVICE_DURATION


async def voice_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Озвучка произвольного текста командой /voice (только для администратора)."""
    if not update.message:
        return

    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("Команда /voice доступна только администратору.")
        return

    text = " ".join(context.args).strip() if context.args else ""
    if not text and update.message.reply_to_message:
        replied = update.message.reply_to_message
        text = (replied.text or replied.caption or "").strip()

    if not text:
        await update.message.reply_text(
            "Отправьте текст для озвучки:\n"
            "/voice Здравствуйте, жду вас завтра в 12:00\n\n"
            "Или ответьте командой /voice на сообщение с текстом."
        )
        return

    sent = await send_voice_message(context.bot, update.effective_chat.id, text)
    if not sent:
        await update.message.reply_text(
            "Не удалось озвучить текст. Проверьте TTS_ENABLED и доступ бота в интернет."
        )


# Главная функция
def main():
    """Запуск бота"""
    validate_config()

    # Создаем файлы если их нет
    if not db.services_file.exists():
        db.save_services()

    if not db.service_durations_file.exists():
        db.save_service_durations()

    application = Application.builder().token(TOKEN).build()

    # Настраиваем автоматическое завершение записей каждые 5 минут
    job_queue = application.job_queue
    if job_queue:
        job_queue.run_repeating(
            auto_complete_past_appointments_job,
            interval=300,  # 5 минут
            first=10
        )
        logger.info("Задача автоматического завершения записей запущена")

    job_queue = application.job_queue
    if job_queue:
        # Подтверждение записей в 18:00
        job_queue.run_daily(
            send_confirmation_reminder_to_clients,
            time=datetime.strptime("18:00", "%H:%M").time().replace(tzinfo=BOT_TIMEZONE),
            days=(0, 1, 2, 3, 4, 5, 6),
            name="daily_confirmations"
        )

        # Дополнительная проверка в 10:00
        job_queue.run_daily(
            send_confirmation_reminder_to_clients,
            time=datetime.strptime("10:00", "%H:%M").time().replace(tzinfo=BOT_TIMEZONE),
            days=(0, 1, 2, 3, 4, 5, 6),
            name="morning_confirmations"
        )

    application.add_handler(CommandHandler('voice', voice_command), group=1)

    # Добавить обработчики кнопок
    application.add_handler(CallbackQueryHandler(
        handle_confirmation_button,
        pattern='^(confirm_appointment_|cancel_appointment_|reschedule_appointment_)'
    ))

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            States.MAIN_MENU: [
                CallbackQueryHandler(book_appointment, pattern='^book_appointment$'),
                CallbackQueryHandler(my_appointments, pattern='^my_appointments$'),
                CallbackQueryHandler(cancel_appointment, pattern='^cancel_appointment$'),
                CallbackQueryHandler(admin_panel, pattern='^admin_panel$'),
                CallbackQueryHandler(main_menu, pattern='^main_menu$'),
                CallbackQueryHandler(cancel_selected, pattern='^cancel_'),
            ],
            States.CHOOSING_SERVICE: [
                CallbackQueryHandler(choose_service, pattern='^service_'),
                CallbackQueryHandler(main_menu, pattern='^main_menu$'),
                CallbackQueryHandler(back_to_dates, pattern='^choose_date_back$')
            ],
            States.CHOOSING_DATE: [
                CallbackQueryHandler(choose_date, pattern='^date_'),
                CallbackQueryHandler(choose_date, pattern='^today$'),
                CallbackQueryHandler(choose_date, pattern='^prev_month_'),
                CallbackQueryHandler(choose_date, pattern='^next_month_'),
                CallbackQueryHandler(book_appointment, pattern='^book_appointment$'),
            ],
            States.CHOOSING_TIME: [
                CallbackQueryHandler(choose_time, pattern='^time_'),
                CallbackQueryHandler(choose_time, pattern='^back_to_calendar$'),
                CallbackQueryHandler(choose_date, pattern='^prev_month_'),
                CallbackQueryHandler(choose_date, pattern='^next_month_'),
                CallbackQueryHandler(choose_time, pattern='^choose_date_back$'),
                CallbackQueryHandler(choose_time, pattern='^calendar_'),
                CallbackQueryHandler(book_appointment, pattern='^book_appointment$'),
                CallbackQueryHandler(choose_date, pattern='^today$')
            ],
            States.ENTERING_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, enter_name)
            ],
            States.ENTERING_PHONE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, enter_phone)
            ],
            States.CONFIRMATION: [
                CallbackQueryHandler(confirm_booking, pattern='^confirm_booking$'),
                CallbackQueryHandler(main_menu, pattern='^main_menu$')
            ],
            States.ADMIN_MENU: [
                CallbackQueryHandler(admin_stats, pattern='^admin_stats$'),
                CallbackQueryHandler(admin_active_appointments, pattern='^admin_active$'),
                CallbackQueryHandler(view_completed_appointments, pattern='^view_completed_appointments$'),
                CallbackQueryHandler(admin_schedule_menu, pattern='^admin_schedule$'),
                CallbackQueryHandler(manage_services, pattern='^manage_services$'),
                CallbackQueryHandler(complete_appointment, pattern='^complete_appointment$'),
                CallbackQueryHandler(complete_selected_appointment, pattern='^complete_'),
                CallbackQueryHandler(main_menu, pattern='^main_menu$'),
                CallbackQueryHandler(admin_panel, pattern='^admin_panel$')
            ],
            States.ADMIN_SCHEDULE: [
                CallbackQueryHandler(change_work_time_start, pattern='^change_work_time$'),
                CallbackQueryHandler(change_work_days_menu, pattern='^change_work_days_menu$'),
                CallbackQueryHandler(change_slot_duration_menu, pattern='^change_slot_duration_menu$'),
                CallbackQueryHandler(manage_day_offs_menu, pattern='^manage_day_offs$'),
                CallbackQueryHandler(admin_panel, pattern='^admin_panel$')
            ],
            States.CHANGE_WORK_TIME: [
                CallbackQueryHandler(change_start_time_handler, pattern='^change_start_time$'),
                CallbackQueryHandler(change_end_time_handler, pattern='^change_end_time$'),
                CallbackQueryHandler(change_both_times_handler, pattern='^change_both_times$'),
                CallbackQueryHandler(back_to_work_time_menu, pattern='^back_to_work_time$'),
                CallbackQueryHandler(admin_schedule_menu, pattern='^admin_schedule$'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, save_work_time_changes),
            ],
            States.CHANGE_WORK_DAYS: [
                CallbackQueryHandler(toggle_work_day, pattern='^toggle_day_'),
                CallbackQueryHandler(save_work_days, pattern='^save_work_days$'),
                CallbackQueryHandler(admin_schedule_menu, pattern='^admin_schedule$'),
            ],
            States.CHANGE_SLOT_DURATION: [
                CallbackQueryHandler(set_slot_duration, pattern='^set_duration_'),
                CallbackQueryHandler(custom_duration_input, pattern='^custom_duration$'),
                CallbackQueryHandler(force_duration, pattern='^force_duration_'),
                CallbackQueryHandler(change_slot_duration_menu, pattern='^back_to_duration_menu$'),
                CallbackQueryHandler(admin_schedule_menu, pattern='^admin_schedule$'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_custom_duration_input),
            ],
            States.MANAGE_SERVICES: [
                CallbackQueryHandler(add_service_start, pattern='^add_service$'),
                CallbackQueryHandler(remove_service_start, pattern='^remove_service$'),
                CallbackQueryHandler(edit_service_start, pattern='^edit_service$'),
                CallbackQueryHandler(manage_service_durations, pattern='^manage_durations$'),
                CallbackQueryHandler(list_services, pattern='^list_services$'),
                CallbackQueryHandler(manage_services, pattern='^manage_services$'),
                CallbackQueryHandler(admin_panel, pattern='^admin_panel$'),
            ],
            States.ADD_SERVICE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, add_service_save),
                CallbackQueryHandler(manage_services, pattern='^manage_services$'),
            ],
            States.REMOVE_SERVICE: [
                CallbackQueryHandler(remove_service_execute, pattern='^remove_service_'),
                CallbackQueryHandler(manage_services, pattern='^manage_services$'),
            ],
            States.EDIT_SERVICE: [
                CallbackQueryHandler(edit_service_select, pattern='^edit_service_'),
                CallbackQueryHandler(manage_services, pattern='^manage_services$'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_service_save),
            ],
            States.MANAGE_DAY_OFFS: [
                CallbackQueryHandler(manage_day_offs_menu, pattern='^manage_day_offs$'),
                CallbackQueryHandler(add_day_off_start, pattern='^add_day_off$'),
                CallbackQueryHandler(remove_day_off_start, pattern='^remove_day_off$'),
                CallbackQueryHandler(remove_specific_day_off, pattern='^remove_specific_day_off_'),
                CallbackQueryHandler(handle_day_off_date_selection, pattern='^day_off_'),
                CallbackQueryHandler(handle_day_off_date_selection, pattern='^add_day_off_'),
                CallbackQueryHandler(handle_day_off_date_selection, pattern='^remove_day_off_'),
                CallbackQueryHandler(admin_schedule_menu, pattern='^admin_schedule$'),
            ],
            States.MANAGE_SERVICE_DURATIONS: [
                CallbackQueryHandler(set_service_duration_start, pattern='^set_duration_'),
                CallbackQueryHandler(manage_services, pattern='^manage_services$'),
            ],
            States.SET_SERVICE_DURATION: [
                CallbackQueryHandler(set_service_duration, pattern='^duration_'),
                CallbackQueryHandler(set_service_duration, pattern='^custom_duration_input$'),
                CallbackQueryHandler(manage_service_durations, pattern='^manage_durations$'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_custom_duration_input_service),
            ],
        },
        fallbacks=[CommandHandler('start', start)]
    )

    application.add_handler(conv_handler)

    print("Бот запущен...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    main()