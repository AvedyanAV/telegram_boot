#!/usr/bin/env python3
"""Generate a clear PDF summary of Skypro Lesson 1: Async Python basics."""

from pathlib import Path

from fpdf import FPDF

OUT_DIR = Path("/workspace/notes")
ART_DIR = Path("/opt/cursor/artifacts")
OUT_DIR.mkdir(parents=True, exist_ok=True)
ART_DIR.mkdir(parents=True, exist_ok=True)

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_M = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"


class LessonPDF(FPDF):
    def __init__(self):
        super().__init__(format="A4")
        self.set_auto_page_break(auto=True, margin=18)
        self.add_font("DejaVu", "", FONT)
        self.add_font("DejaVu", "B", FONT_B)
        self.add_font("DejaVuMono", "", FONT_M)
        self.set_margins(16, 16, 16)

    def header(self):
        if self.page_no() == 1:
            return
        self.set_font("DejaVu", "", 8)
        self.set_text_color(110, 110, 110)
        self.cell(0, 6, "Урок 1. Основы асинхронного программирования в Python", align="R")
        self.ln(4)
        self.set_draw_color(200, 200, 200)
        self.line(16, self.get_y(), 194, self.get_y())
        self.ln(6)

    def footer(self):
        self.set_y(-14)
        self.set_font("DejaVu", "", 8)
        self.set_text_color(130, 130, 130)
        self.cell(0, 8, f"{self.page_no()}", align="C")

    def title_page(self):
        self.add_page()
        self.ln(40)
        self.set_font("DejaVu", "B", 11)
        self.set_text_color(70, 100, 140)
        self.cell(0, 8, "Skypro · Курс «Разработка на FastAPI»", align="C", new_x="LMARGIN", new_y="NEXT")
        self.ln(10)
        self.set_text_color(25, 25, 25)
        self.set_font("DejaVu", "B", 22)
        self.multi_cell(0, 10, "Урок 1. Основы асинхронного\nпрограммирования в Python", align="C")
        self.ln(8)
        self.set_font("DejaVu", "", 12)
        self.set_text_color(60, 60, 60)
        self.multi_cell(
            0,
            7,
            "Краткая выжимка теории с пояснениями и примерами кода.\n"
            "Текст слегка адаптирован для более понятного чтения.",
            align="C",
        )
        self.ln(16)
        self.set_font("DejaVu", "", 10)
        self.set_text_color(90, 90, 90)
        self.multi_cell(
            0,
            6,
            "Содержание:\n"
            "1. Что такое асинхронность\n"
            "2. asyncio, async и await\n"
            "3. Event Loop и запуск задач\n"
            "4. Работа с API и библиотека aiohttp\n"
            "5. Управление сессиями\n"
            "6. Обработка ошибок\n"
            "7. Практика с решениями\n"
            "8. Итоги",
            align="C",
        )

    def h1(self, text):
        self.ln(4)
        self.set_font("DejaVu", "B", 15)
        self.set_text_color(30, 55, 95)
        self.multi_cell(0, 9, text)
        self.ln(2)

    def h2(self, text):
        self.ln(2)
        self.set_font("DejaVu", "B", 12)
        self.set_text_color(40, 70, 110)
        self.multi_cell(0, 7, text)
        self.ln(1)

    def body(self, text):
        self.set_font("DejaVu", "", 10)
        self.set_text_color(30, 30, 30)
        self.multi_cell(0, 5.5, text)
        self.ln(1.5)

    def bullet(self, text):
        self.set_font("DejaVu", "", 10)
        self.set_text_color(30, 30, 30)
        x = self.get_x()
        self.cell(5, 5.5, "•")
        self.multi_cell(0, 5.5, text)
        self.ln(0.5)

    def note(self, text):
        self.set_fill_color(240, 245, 252)
        self.set_draw_color(170, 190, 220)
        self.set_font("DejaVu", "", 9.5)
        self.set_text_color(40, 55, 80)
        y = self.get_y()
        # estimate height roughly
        self.multi_cell(0, 5.2, "Подсказка: " + text, fill=True, border=1)
        self.ln(2)

    def code(self, code: str):
        code = code.strip("\n")
        # normalize markdown-ish urls from lesson: <http://...>
        code = code.replace("<http://", "http://").replace("<https://", "https://")
        code = code.replace(">", "") if "://" in code else code
        # fix over-aggressive > removal — only strip trailing > from urls above
        # Better: do targeted replace
        lines = []
        for line in code.splitlines():
            # remove leftover angle brackets around urls if any remain
            line = line.replace("<http://", "http://").replace("<https://", "https://")
            while "http" in line and ">" in line:
                # remove first '>' that follows a url-ish token
                idx = line.find(">")
                before = line[:idx]
                if "http" in before.split()[-1] if before.split() else False or "http" in before:
                    line = before + line[idx + 1 :]
                else:
                    break
            lines.append(line)
        code = "\n".join(lines)

        self.ln(1)
        self.set_font("DejaVuMono", "", 8)
        self.set_text_color(25, 25, 25)
        self.set_fill_color(245, 245, 245)
        self.set_draw_color(210, 210, 210)

        # Ensure enough space or page break
        needed = min(40, 4 + len(code.splitlines()) * 4)
        if self.get_y() + needed > self.h - 20:
            self.add_page()

        x0 = self.l_margin
        usable = self.w - self.l_margin - self.r_margin
        # Draw as multi_cell with fill
        self.set_x(x0)
        # slight padding via empty line
        y_start = self.get_y()
        self.multi_cell(usable, 4, code, border=1, fill=True)
        self.ln(3)


def clean_url_in_code(code: str) -> str:
    """Remove lesson markdown angle brackets around URLs."""
    import re

    code = re.sub(r"<(https?://[^>]+)>", r"\1", code)
    return code.strip() + "\n"


def build():
    pdf = LessonPDF()
    pdf.title_page()

    # ---- 1 ----
    pdf.add_page()
    pdf.h1("1. Что такое асинхронное программирование")
    pdf.body(
        "Асинхронное программирование — подход, при котором программа не «замирает», "
        "пока ждёт медленную операцию (сеть, диск, API). Вместо блокировки она может "
        "заниматься другой полезной работой и вернуться к ожидающей задаче, когда ответ готов."
    )
    pdf.body(
        "Главная цель — лучше использовать время ожидания I/O. Это особенно важно в веб-API, "
        "чат-ботах, парсерах и сервисах, которые одновременно общаются со многими внешними системами."
    )
    pdf.h2("Где это встречается")
    pdf.bullet("Веб: страница частично уже кликабельна, пока догружаются остальные данные.")
    pdf.bullet("Мобильные приложения: интерфейс не «висит», пока идёт запрос к серверу.")
    pdf.bullet("Облако и микросервисы: один сервис не ждёт другой «впустую».")

    pdf.h2("Синхронно vs асинхронно")
    pdf.body(
        "Синхронный код выполняет шаги строго по очереди. Если запрос к серверу занимает 2 секунды, "
        "следующие 2 запроса стартуют только после него — суммарно около 6 секунд."
    )
    pdf.body(
        "Асинхронный код может запустить все три запроса почти одновременно и ждать их вместе. "
        "Если каждый занимает ~2 секунды, общее время ближе к 2 секундам, а не к 6."
    )
    pdf.note(
        "Аналогия: в банке (синхронно) вы стоите в одной очереди. В ресторане (асинхронно) "
        "вы сделали заказ и можете пока налить воду — кухня готовит «в фоне»."
    )

    pdf.h2("Синхронный пример (requests)")
    pdf.code(
        clean_url_in_code(
            """
import requests
import time

def get_data_from_server(url):
    response = requests.get(url)
    return response.text

start_time = time.time()
data1 = get_data_from_server("http://example.com/api/data1")
data2 = get_data_from_server("http://example.com/api/data2")
data3 = get_data_from_server("http://example.com/api/data3")
print(f"Time taken: {time.time() - start_time} seconds")
"""
        )
    )

    pdf.h2("Асинхронный пример (aiohttp + asyncio)")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio
import time

async def get_data_from_server_async(url):
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            return await response.text()

async def main():
    start_time = time.time()
    task1 = asyncio.create_task(
        get_data_from_server_async("http://example.com/api/data1")
    )
    task2 = asyncio.create_task(
        get_data_from_server_async("http://example.com/api/data2")
    )
    task3 = asyncio.create_task(
        get_data_from_server_async("http://example.com/api/data3")
    )

    data1 = await task1
    data2 = await task2
    data3 = await task3
    print(f"Time taken: {time.time() - start_time} seconds")

asyncio.run(main())
"""
        )
    )

    # ---- 2 ----
    pdf.add_page()
    pdf.h1("2. asyncio, async и await")
    pdf.body(
        "asyncio — стандартная библиотека Python для конкурентного кода на синтаксисе async/await. "
        "Она хорошо подходит для I/O: HTTP, сокеты, БД-драйверы, чтение/запись файлов через "
        "асинхронные обёртки."
    )
    pdf.body(
        "I/O (input/output) — операции обмена данными с «внешним миром»: сеть, диск, БД, "
        "пользовательский ввод. Именно на ожидании ответа извне асинхронность даёт выигрыш. "
        "Для тяжёлых CPU-вычислений обычно нужны процессы/потоки, а не только asyncio."
    )

    pdf.h2("async def — объявление корутины")
    pdf.body(
        "Функция с async def называется корутиной (coroutine). Её выполнение можно приостановить "
        "и позже продолжить с того же места."
    )
    pdf.code(
        clean_url_in_code(
            """
async def fetch_data():
    pass
"""
        )
    )

    pdf.h2("await — ожидание результата")
    pdf.body(
        "await ставится перед awaitable-объектом (корутина, Task, Future). Текущая корутина "
        "приостанавливается, а event loop может переключиться на другие задачи."
    )
    pdf.code(
        clean_url_in_code(
            """
async def fetch_data():
    data = await some_async_function()
    return data
"""
        )
    )

    pdf.h2("Важные правила await")
    pdf.bullet("await можно писать только внутри async def (иначе SyntaxError).")
    pdf.bullet("await ждёт объект с протоколом awaitable (__await__).")
    pdf.bullet("Если awaited-операция упала, исключение «всплывёт» в точке await.")
    pdf.bullet("Не дробите код на слишком мелкие await без нужды — лишние переключения тоже стоят.")
    pdf.note(
        "Вызов async-функции без await (и без create_task/gather) только создаёт объект корутины, "
        "но не запускает её. Всегда планируйте выполнение явно."
    )

    # ---- 3 ----
    pdf.add_page()
    pdf.h1("3. Event Loop и способы запуска задач")
    pdf.body(
        "Event loop (цикл событий) — «диспетчер» asyncio. Он решает, какую задачу выполнять сейчас, "
        "какие ждут I/O, и когда возобновить приостановленные корутины. Task — это корутина, "
        "уже поставленная в очередь на выполнение."
    )
    pdf.h2("Минимальный запуск")
    pdf.code(
        clean_url_in_code(
            """
import asyncio

async def main():
    print("Hello")
    await asyncio.sleep(1)
    print("world")

asyncio.run(main())
"""
        )
    )
    pdf.body(
        "asyncio.run(main()) — удобная точка входа: создаёт loop, выполняет main(), "
        "корректно закрывает loop после завершения."
    )

    pdf.h2("Способ 1. await внутри другой корутины")
    pdf.body("Последовательный вызов: следующая операция начнётся после завершения предыдущей.")
    pdf.code(
        clean_url_in_code(
            """
async def fetch_details():
    data = await get_data()
    print(data)

async def main():
    await fetch_details()

asyncio.run(main())
"""
        )
    )

    pdf.h2("Способ 2. asyncio.run()")
    pdf.code(
        clean_url_in_code(
            """
async def main():
    print("Hello, async world!")
    await asyncio.sleep(1)

asyncio.run(main())
"""
        )
    )

    pdf.h2("Способ 3. asyncio.create_task()")
    pdf.body(
        "create_task планирует корутину «в фоне» текущего loop. Полезно, когда нужно запустить "
        "работу и продолжить делать что-то ещё, а результат забрать позже."
    )
    pdf.code(
        clean_url_in_code(
            """
async def background_task():
    print("Start background task")
    await asyncio.sleep(2)
    print("Finished background task")

async def main():
    task = asyncio.create_task(background_task())
    await task  # дождаться завершения

asyncio.run(main())
"""
        )
    )

    pdf.h2("Способ 4. asyncio.gather()")
    pdf.body(
        "gather запускает несколько корутин конкурентно и возвращает список результатов "
        "в том же порядке, в каком передали аргументы."
    )
    pdf.code(
        clean_url_in_code(
            """
async def fetch_data():
    await asyncio.sleep(1)
    return "data"

async def process_data():
    await asyncio.sleep(2)
    return "processed data"

async def main():
    result1, result2 = await asyncio.gather(fetch_data(), process_data())
    print(result1, result2)

asyncio.run(main())
"""
        )
    )
    pdf.note(
        "create_task / gather дают конкурентность на одном потоке. Это не «магический параллелизм "
        "на все ядра CPU», а умное переключение во время ожидания I/O."
    )

    # ---- 4 ----
    pdf.add_page()
    pdf.h1("4. Работа с API и библиотека aiohttp")
    pdf.body(
        "aiohttp — асинхронная HTTP-библиотека (клиент и сервер) поверх asyncio. "
        "Для множества одновременных HTTP-запросов она обычно удобнее связки "
        "requests + потоки."
    )
    pdf.h2("Установка")
    pdf.code("pip install aiohttp\n# или\npoetry add aiohttp\n")

    pdf.h2("Пример: погодный API")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio

async def fetch_weather(city):
    url = f"http://api.weatherapi.com/v1/current.json?key=YOUR_KEY&q={city}"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            return await response.json()

async def main():
    city = "Moscow"
    weather_data = await fetch_weather(city)
    print(
        f"Текущая температура в {city} составляет "
        f"{weather_data['current']['temp_c']}°C"
    )

asyncio.run(main())
"""
        )
    )

    pdf.h2("Несколько городов параллельно")
    pdf.code(
        clean_url_in_code(
            """
async def display_weather_info(city):
    weather_data = await fetch_weather(city)
    temp_c = weather_data["current"]["temp_c"]
    condition = weather_data["current"]["condition"]["text"]
    return f"В городе {city} сейчас {condition.lower()}, температура {temp_c}°C"

async def main_loop():
    cities = ["Moscow", "London", "New York"]
    tasks = [display_weather_info(city) for city in cities]
    weather_infos = await asyncio.gather(*tasks)
    for info in weather_infos:
        print(info)

asyncio.run(main_loop())
"""
        )
    )

    pdf.h2("GET-запрос")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio

async def fetch(url):
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            return await response.text()

async def main():
    html = await fetch("http://python.org")
    print(html)

asyncio.run(main())
"""
        )
    )

    pdf.h2("POST-запрос с JSON")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio
import json

async def post_json(url, json_data):
    async with aiohttp.ClientSession() as session:
        headers = {"Content-Type": "application/json"}
        async with session.post(
            url, data=json.dumps(json_data), headers=headers
        ) as response:
            return await response.text()
            # удобнее: return await response.json()

async def main():
    url = "https://httpbin.org/post"
    data = {"key": "value", "hello": "world"}
    print(await post_json(url, data))

asyncio.run(main())
"""
        )
    )
    pdf.body(
        "ClientSession держит пул соединений и переиспользует их. Поэтому для серии запросов "
        "лучше одна общая сессия, а не новая сессия на каждый URL."
    )

    # ---- 5 ----
    pdf.add_page()
    pdf.h1("5. Закрытие сессии в aiohttp")
    pdf.body(
        "Сессию нужно закрывать: иначе остаются открытые соединения и растёт потребление "
        "ресурсов (сокеты, память). В долгих сервисах это быстро превращается в сбои."
    )
    pdf.h2("Явное закрытие")
    pdf.code("await session.close()\n")

    pdf.h2("Лучшая практика: async with")
    pdf.body(
        "Контекстный менеджер закроет сессию автоматически — даже если внутри возникло исключение."
    )
    pdf.code(
        clean_url_in_code(
            """
async with aiohttp.ClientSession() as session:
    async with session.get("http://example.com/") as response:
        print(await response.text())
"""
        )
    )

    pdf.h2("Полный пример")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio

async def fetch_data():
    async with aiohttp.ClientSession() as session:
        async with session.get("https://api.example.com/data") as response:
            return await response.json()

async def main():
    data = await fetch_data()
    print(data)

asyncio.run(main())
"""
        )
    )
    pdf.h2("Чем грозит «забытая» сессия")
    pdf.bullet("Исчерпание лимита открытых файлов/сокетов.")
    pdf.bullet("Замедление и нестабильность приложения.")
    pdf.bullet("Утечки памяти.")

    # ---- 6 ----
    pdf.add_page()
    pdf.h1("6. Ошибки и исключения в асинхронном коде")
    pdf.body(
        "Исключения в корутинах работают знакомо: try / except / finally. Разница в том, "
        "что ошибка «всплывает» в месте await, а при конкурентных задачах нужно явно решить, "
        "должна ли одна ошибка ронять остальные."
    )
    pdf.h2("Базовый try/except")
    pdf.code(
        clean_url_in_code(
            """
import asyncio

async def risky_function():
    raise ValueError("Что-то пошло не так")

async def main():
    try:
        await risky_function()
    except ValueError as e:
        print(f"Обработанное исключение: {e}")

asyncio.run(main())
"""
        )
    )

    pdf.h2("Ошибки сети")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio

async def fetch_data(url):
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(url) as response:
                data = await response.text()
                print(data)
        except aiohttp.ClientError as e:
            print(f"Ошибка запроса: {e}")
        except asyncio.TimeoutError:
            print("Тайм-аут запроса")

asyncio.run(fetch_data("http://example.com"))
"""
        )
    )

    pdf.h2("gather и return_exceptions=True")
    pdf.body(
        "Без return_exceptions первая ошибка может прервать gather. С флагом True ошибки "
        "возвращаются в списке результатов как объекты Exception — остальные задачи продолжают работу."
    )
    pdf.code(
        clean_url_in_code(
            """
async def task1():
    await asyncio.sleep(1)
    raise ValueError("Ошибка в задаче 1")

async def task2():
    await asyncio.sleep(2)
    print("Задача 2 выполнена")

async def main():
    t1 = asyncio.create_task(task1())
    t2 = asyncio.create_task(task2())
    results = await asyncio.gather(t1, t2, return_exceptions=True)
    print(results)

asyncio.run(main())
"""
        )
    )

    # ---- 7 practice ----
    pdf.add_page()
    pdf.h1("7. Самостоятельная практика (с решениями)")
    pdf.body(
        "Ниже — ключевые задачи урока в сжатом виде. Сначала попробуйте решить сами, "
        "затем сверьте с решением."
    )

    pdf.h2("Задача 1. Три URL одновременно")
    pdf.body("Перепишите синхронные requests-запросы на asyncio + aiohttp, чтобы они шли конкурентно.")
    pdf.code(
        clean_url_in_code(
            """
# Решение
import aiohttp
import asyncio

async def get_data(url):
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            return await response.text()

async def main():
    urls = [
        "http://example.com/data1",
        "http://example.com/data2",
        "http://example.com/data3",
    ]
    tasks = [asyncio.create_task(get_data(u)) for u in urls]
    data1, data2, data3 = await asyncio.gather(*tasks)
    print(data1, data2, data3, sep="\\n")

asyncio.run(main())
"""
        )
    )
    pdf.note(
        "Ещё лучше — одна ClientSession на все запросы (как в задаче 2), а не сессия внутри каждого get_data."
    )

    pdf.h2("Задача 2. Ошибки + среднее значение")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio

async def fetch_data(session, url):
    try:
        async with session.get(url) as response:
            response.raise_for_status()
            return await response.json()
    except aiohttp.ClientError as e:
        print(f"Ошибка при загрузке {url}: {e}")
        return None

async def process_data():
    urls = [
        "http://example.com/data1",
        "http://example.com/data2",
        "http://example.com/data3",
    ]
    async with aiohttp.ClientSession() as session:
        responses = await asyncio.gather(
            *[fetch_data(session, url) for url in urls]
        )
    numbers = [
        r["number"] for r in responses
        if r is not None and "number" in r
    ]
    if numbers:
        total = sum(numbers)
        average = total / len(numbers)
        print(f"Сумма: {total}, среднее: {average}")

asyncio.run(process_data())
"""
        )
    )

    pdf.h2("Задания 3–5. Имитация загрузки файлов")
    pdf.code(
        clean_url_in_code(
            """
import asyncio

async def download_file(url):
    try:
        if "error" in url:
            raise Exception("Ошибка загрузки")
        print(f"Началась загрузка файла с {url}")
        await asyncio.sleep(3)
        print(f"Файл с {url} загружен")
    except Exception as e:
        print(f"Ошибка при загрузке файла с {url}: {e}")

async def main():
    urls = [
        "http://example.com/file1",
        "http://example.com/error_file",
        "http://example.com/file2",
    ]
    await asyncio.gather(*(download_file(u) for u in urls))

asyncio.run(main())
"""
        )
    )

    pdf.h2("Задания 6–7. Синхронный цикл → gather")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio
import time

async def fetch_url(session, url):
    async with session.get(url) as response:
        return await response.text()

async def fetch_all(urls):
    start = time.time()
    async with aiohttp.ClientSession() as session:
        results = await asyncio.gather(
            *[fetch_url(session, url) for url in urls]
        )
    print(f"Длительность: {time.time() - start}")
    return results

async def main():
    urls = [
        "https://example.com",
        "https://example.org",
        "https://example.net",
    ]
    results = await fetch_all(urls)
    for r in results:
        print(r[:100])

asyncio.run(main())
"""
        )
    )

    pdf.h2("Задание 8. Две корутины параллельно")
    pdf.code(
        clean_url_in_code(
            """
import asyncio

async def print_with_delay(value, delay):
    await asyncio.sleep(delay)
    print(f"Значение: {value} после задержки {delay} секунд")

async def main():
    await asyncio.gather(
        print_with_delay("Первое значение", 2),
        print_with_delay("Второе значение", 3),
    )

asyncio.run(main())
"""
        )
    )

    pdf.h2("Задание 9. Скачать и сохранить в файл по hostname")
    pdf.code(
        clean_url_in_code(
            """
import aiohttp
import asyncio
from urllib.parse import urlparse

async def fetch_and_save_url(session, url):
    try:
        async with session.get(url) as response:
            response.raise_for_status()
            content = await response.text()
            hostname = urlparse(url).hostname
            if not hostname:
                print(f"Не удалось определить хост: {url}")
                return
            filename = f"{hostname}.txt"
            with open(filename, "w", encoding="utf-8") as f:
                f.write(content)
            print(f"Сохранено {url} -> {filename}")
    except Exception as e:
        print(f"Ошибка {url}: {e}")

async def main():
    urls = [
        "https://example.com",
        "https://example.org",
        "https://example.net",
    ]
    async with aiohttp.ClientSession() as session:
        await asyncio.gather(
            *[fetch_and_save_url(session, u) for u in urls]
        )

asyncio.run(main())
"""
        )
    )

    # ---- 8 ----
    pdf.add_page()
    pdf.h1("8. Итоги урока")
    pdf.bullet(
        "Асинхронность помогает не блокировать программу на ожидании I/O и повышает отзывчивость."
    )
    pdf.bullet(
        "Синхронный код идёт строго по шагам; асинхронный может ждать несколько операций одновременно."
    )
    pdf.bullet("asyncio + async/await — базовый инструмент асинхронного Python.")
    pdf.bullet("async объявляет корутину, await приостанавливает её до готовности результата.")
    pdf.bullet("Event loop планирует задачи; create_task и gather запускают их конкурентно.")
    pdf.bullet("aiohttp — асинхронный HTTP-клиент/сервер; сессии закрывайте через async with.")
    pdf.bullet("Ошибки обрабатывайте через try/except; в gather полезен return_exceptions=True.")

    pdf.ln(6)
    pdf.h2("Шпаргалка")
    pdf.code(
        clean_url_in_code(
            """
# объявить корутину
async def work():
    await asyncio.sleep(1)

# точка входа
asyncio.run(work())

# конкурентно
await asyncio.gather(work(), work())

# задача в фоне
task = asyncio.create_task(work())
await task

# HTTP
async with aiohttp.ClientSession() as session:
    async with session.get(url) as resp:
        data = await resp.json()
"""
        )
    )

    pdf.ln(4)
    pdf.body(
        "Источник: Skypro, курс «Разработка на FastAPI», "
        "урок «Основы асинхронного программирования в Python». "
        "Выжимка подготовлена для личного конспекта; формулировки частично упрощены."
    )

    out1 = OUT_DIR / "Урок1_Основы_асинхронного_программирования_Python.pdf"
    out2 = ART_DIR / "Урок1_Основы_асинхронного_программирования_Python.pdf"
    pdf.output(str(out1))
    pdf.output(str(out2))
    print("Wrote", out1)
    print("Wrote", out2)
    print("pages", pdf.page_no())


if __name__ == "__main__":
    build()
