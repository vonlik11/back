"""Small OpenAI-compatible client for RouterAI chat completions."""

from __future__ import annotations

import os
import json
import re
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI, APIConnectionError, APIStatusError, APITimeoutError
from ai.calculator import calculate
from ai.progress import report

BASE_URL = "https://routerai.ru/api/v1"
DEFAULT_MODEL = "openai/gpt-6-luna"

# Load the project .env for standalone use; existing process environment wins.
load_dotenv(Path(__file__).with_name(".env"))


@lru_cache(maxsize=32)
def _client(api_key: str, base_url: str) -> OpenAI:
    if not api_key:
        raise RuntimeError("Подключите API-ключ в боте командой /api.")
    return OpenAI(api_key=api_key, base_url=base_url, timeout=90.0, max_retries=2)


def configured() -> bool:
    return bool(os.getenv("ROUTERAI_API_KEY", "").strip())


def clear_cached_clients() -> None:
    _client.cache_clear()


def model_name() -> str:
    return os.getenv("MODEL_NAME", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def _tool(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}}


TOOLS = [
    _tool("calculate", "Точный расчёт. Числа, скобки, + - * / **; проценты выражай делением на 100.",
          {"expression": {"type": "string"}}, ["expression"]),
    _tool("remember_company", "Сохрани явно сообщённый пользователем факт компании или его предпочтение. Для исправления используй прежнее name. Удаление по явной просьбе: value пустая строка. Не сохраняй гипотезы, секреты и собственные ответы.",
          {"name": {"type": "string"}, "value": {"type": "string"}}, ["name", "value"]),
    _tool("search_history", "Найди прошлые сообщения этой компании, если в текущем контексте не хватает сведений. Запрос — слово или короткая фраза.",
          {"query": {"type": "string"}}, ["query"]),
]


def complete(instructions: str, prompt: str, *, memory_store=None, workspace_id=None,
             api_key: str | None = None, base_url: str | None = None, model: str | None = None) -> str:
    """Generate a response with a user's API key or the configured server key."""
    personal_key = (api_key or "").strip()
    endpoint = (base_url or BASE_URL).strip()
    selected_model = (model or model_name()).strip()
    if not personal_key:
        personal_key = os.getenv("ROUTERAI_API_KEY", "").strip()
    if not personal_key:
        raise RuntimeError("Подключите личный OpenAI API в Telegram командой /api.")
    client = _client(personal_key, endpoint)
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": prompt}]
    tools = TOOLS if memory_store is not None else TOOLS[:1]
    try:
        for turn in range(6):
            report("text", "Готовлю текст — ожидаю ответ модели…" if turn == 0 else "Собираю ответ с учётом результатов…")
            request = {
                "model": selected_model, "messages": messages,
                "tools": tools, "tool_choice": "auto" if turn < 5 else "none",
            }
            if endpoint.rstrip("/") == "https://api.openai.com/v1":
                request["max_completion_tokens"] = int(os.getenv("OPENAI_API_MAX_TOKENS", os.getenv("ROUTERAI_MAX_TOKENS", "2400")))
                if os.getenv("OPENAI_REASONING_EFFORT"):
                    request["reasoning_effort"] = os.environ["OPENAI_REASONING_EFFORT"]
            elif endpoint.rstrip("/") == BASE_URL:
                request["max_tokens"] = int(os.getenv("ROUTERAI_MAX_TOKENS", "2400"))
                if os.getenv("ROUTERAI_REASONING_EFFORT"):
                    request["reasoning"] = {"effort": os.environ["ROUTERAI_REASONING_EFFORT"]}
            else:
                request["max_tokens"] = int(os.getenv("ROUTERAI_MAX_TOKENS", "2400"))
            response = client.chat.completions.create(**request)
            if not response.choices:
                raise RuntimeError("Mark получил пустой ответ от RouterAI. Повторите запрос.")
            choice = response.choices[0]
            message = choice.message
            if not message.tool_calls:
                if choice.finish_reason == "length":
                    raise RuntimeError("Ответ Mark превысил лимит длины. Уточните запрос или увеличьте ROUTERAI_MAX_TOKENS на сервере.")
                if not message.content or not message.content.strip():
                    raise RuntimeError("Mark получил пустой ответ от RouterAI. Повторите запрос.")
                return message.content.strip()
            messages.append(message.model_dump(exclude_none=True))
            for index, call in enumerate(message.tool_calls):
                try:
                    if index >= 20:
                        raise ValueError("Too many tool calls")
                    args = json.loads(call.function.arguments)
                    if call.function.name == "calculate":
                        report("calculate", "Проверяю расчёты…")
                        result = calculate(args["expression"])
                    elif call.function.name == "remember_company" and memory_store is not None:
                        report("memory", "Обновляю память компании…")
                        memory_store.remember(workspace_id, args["name"], args["value"])
                        result = "Факт сохранён" if args["value"].strip() else "Факт удалён"
                    elif call.function.name == "search_history" and memory_store is not None:
                        report("history", "Ищу сведения в прошлых сообщениях…")
                        result = memory_store.search_messages(workspace_id, args["query"])
                    else:
                        raise ValueError("Unknown tool")
                except (ValueError, KeyError, TypeError, ArithmeticError, SyntaxError) as exc:
                    result = {"error": str(exc)}
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, ensure_ascii=False)})
    except APITimeoutError:
        service = "OpenAI API" if endpoint.rstrip("/") == "https://api.openai.com/v1" else "RouterAI"
        raise RuntimeError(f"{service} не ответил вовремя. Повторите запрос.") from None
    except APIConnectionError:
        service = "OpenAI API" if endpoint.rstrip("/") == "https://api.openai.com/v1" else "RouterAI"
        raise RuntimeError(f"Сервер Mark не смог подключиться к {service}. Повторите позже.") from None
    except APIStatusError as exc:
        if endpoint.rstrip("/") == "https://api.openai.com/v1":
            errors = {401: "OpenAI отклонил личный API-ключ. Подключите актуальный ключ через /api.",
                      403: "У ключа OpenAI нет доступа к выбранной модели или API.",
                      429: "OpenAI ограничил запрос. Проверьте баланс и лимиты API-проекта."}
            raise RuntimeError(errors.get(exc.status_code, f"OpenAI API вернул HTTP {exc.status_code}. Повторите позже.")) from None
        errors = {401: "Проверьте общий ROUTERAI_API_KEY на сервере.", 402: "Пополните баланс RouterAI.",
                  403: "RouterAI отклонил доступ к модели.", 404: "Проверьте MODEL_NAME на сервере.",
                  429: "RouterAI ограничил частоту запросов. Повторите позже."}
        if exc.status_code == 400:
            detail = getattr(exc, "body", None)
            if isinstance(detail, dict):
                detail = detail.get("error", detail)
                if isinstance(detail, dict):
                    detail = detail.get("message") or detail.get("code") or detail
            detail = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[ключ скрыт]", str(detail or "проверьте ID модели и поддерживаемые параметры"))
            raise RuntimeError(f"RouterAI отклонил запрос (HTTP 400): {detail[:240]}") from None
        raise RuntimeError(errors.get(exc.status_code, f"Ошибка RouterAI (HTTP {exc.status_code}). Повторите позже.")) from None
    raise RuntimeError("Mark не завершил обработку инструментов. Разделите задачу на несколько запросов.")


def _complete(instructions: str, prompt: str) -> str:
    return complete(instructions, prompt)


def brainstorm(topic: str) -> str:
    """Generate ten distinct, practical post ideas for the supplied topic."""
    if not topic or not topic.strip():
        raise ValueError("topic must not be empty")
    return _complete(
        "Ты — опытный контент-маркетолог. Отвечай по-русски, кратко и конкретно. "
        "Не выдумывай факты, которых нет в запросе.",
        f"Предложи ровно 10 разных идей для постов на тему: {topic.strip()}. "
        "Для каждой укажи короткий заголовок и суть в одном предложении. Пронумеруй список.",
    )


def write_post(idea: str, tone: str) -> str:
    """Write a social post for an idea in the requested brand tone."""
    if not idea or not idea.strip():
        raise ValueError("idea must not be empty")
    if not tone or not tone.strip():
        raise ValueError("tone must not be empty")
    return _complete(
        "Ты — редактор социальных сетей. Пиши естественно и по-русски. "
        "Не добавляй неподтверждённые цифры, обещания, цены или факты.",
        f"Напиши готовый пост по идее: {idea.strip()}\nТон бренда: {tone.strip()}. "
        "Дай только текст поста, без пояснений и выдуманных фактов.",
    )


def analyze(data_text: str) -> str:
    """Summarize findings from user-provided data without inventing metrics."""
    if not data_text or not data_text.strip():
        raise ValueError("data_text must not be empty")
    return _complete(
        "Ты — аналитик маркетинга. Отвечай кратко и по-русски. "
        "Опирайся только на предоставленные данные; явно отмечай, если данных недостаточно.",
        f"Сделай краткие выводы по данным ниже. Выдели наблюдения и возможные следующие шаги.\n\n{data_text.strip()}",
    )
