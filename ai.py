"""ИИ-ведущий для «Шпиона»: придумывает слова, подсказки, проверяет догадки и пишет итог партии.

Работает через бесплатный DeepSeek на TokenRouter (OpenAI-совместимый API).
Если ключа нет или модель не ответила — каждая функция возвращает None, и игра идёт без ИИ.
"""
import asyncio
import json
import logging
import os
import re

import aiohttp

log = logging.getLogger("spybot.ai")

AI_API_KEY = os.getenv("TOKENROUTER_API_KEY") or os.getenv("AI_API_KEY")
AI_URL = os.getenv("AI_URL", "https://api.tokenrouter.com/v1/chat/completions")
AI_MODEL = os.getenv("AI_MODEL", "deepseek/deepseek-v4.1-flash-1017-free")
AI_TIMEOUT = float(os.getenv("AI_TIMEOUT", 25))

THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

_session: aiohttp.ClientSession | None = None


def enabled() -> bool:
    return bool(AI_API_KEY)


async def close() -> None:
    global _session
    if _session:
        await _session.close()
        _session = None


async def ask(prompt: str, system: str = "", temperature: float = 0.8) -> str | None:
    """Текст ответа модели или None при любой ошибке."""
    global _session
    if not enabled():
        return None
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=AI_TIMEOUT))
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    payload = {"model": AI_MODEL, "messages": messages, "temperature": temperature}
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
    try:
        async with _session.post(AI_URL, headers=headers, json=payload) as resp:
            if resp.status != 200:
                log.warning("ИИ ответил HTTP %s: %s", resp.status, (await resp.text())[:300])
                return None
            data = await resp.json()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        log.warning("ИИ недоступен: %r", e)
        return None
    choices = data.get("choices") or []
    content = (choices[0].get("message") or {}).get("content") if choices else None
    content = THINK_RE.sub("", content or "").strip()
    return content or None


async def ask_json(prompt: str, temperature: float = 0.9) -> dict | None:
    text = await ask(prompt, "Отвечай только одним JSON-объектом, без пояснений и без markdown.", temperature)
    if not text:
        return None
    match = JSON_RE.search(text)
    try:
        data = json.loads(match.group(0) if match else text)
    except (ValueError, AttributeError):
        log.warning("ИИ вернул не JSON: %s", text[:200])
        return None
    return data if isinstance(data, dict) else None


async def invent_word(topic: str | None, avoid: list[str]) -> tuple[str, str] | None:
    """(слово, категория) для игры или None."""
    about = f"на тему «{topic}»" if topic else "на любую интересную тему (место, предмет, профессия, событие и т.п.)"
    avoid_text = f" Не используй эти слова: {', '.join(avoid[-30:])}." if avoid else ""
    data = await ask_json(
        f"Придумай одно секретное слово для игры «Шпион» {about}.{avoid_text} "
        "Слово должно быть на русском, из 1–3 слов, известное всем, конкретное (не абстрактное) — "
        "чтобы его можно было обсуждать намёками. "
        'Формат: {"word": "слово", "category": "короткая категория в 1–2 слова"}')
    if not data:
        return None
    word = str(data.get("word") or "").strip(" .!?\"'«»")
    category = str(data.get("category") or topic or "ИИ").strip(" .!?\"'«»")
    if not (2 <= len(word) <= 40) or len(word.split()) > 3:
        return None
    return word, category[:40]


async def spy_hint(word: str, category: str) -> str | None:
    text = await ask(
        f"Секретное слово в игре «Шпион»: «{word}» (категория: {category}). "
        "Напиши одну короткую туманную подсказку для шпиона — намёк на обстановку или ассоциацию, "
        "чтобы он мог поддержать разговор. Не называй само слово, однокоренные слова и прямые синонимы. "
        "До 15 слов, без кавычек.", temperature=0.9)
    if not text or word.lower() in text.lower():
        return None
    return text.splitlines()[0][:200]


async def same_meaning(guess: str, word: str) -> bool | None:
    """Считает ли ИИ догадку тем же словом (синоним, вариант написания). None — ИИ недоступен."""
    data = await ask_json(
        f"В игре «Шпион» загадано слово «{word}». Игрок назвал «{guess}». "
        "Это то же самое понятие (синоним, другая форма слова, сокращение, опечатка)? "
        "Более общее или соседнее понятие — НЕ засчитывается. "
        'Формат: {"same": true или false}', temperature=0)
    if not data or "same" not in data:
        return None
    return data["same"] is True or str(data["same"]).lower() == "true"


async def recap(summary: str) -> str | None:
    text = await ask(
        "Ты — ведущий игры «Шпион» в Telegram-чате. Вот как прошла партия:\n"
        f"{summary}\n\nНапиши короткий смешной итог в 2–3 предложения, по-дружески, без оскорблений. "
        "Не используй markdown.", temperature=1.0)
    return text[:600] if text else None
