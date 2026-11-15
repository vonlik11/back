from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AUTH_ROOT = ROOT / ".auth" / "telegram"
_cache = {}


def account_directory(user_id) -> Path:
    value = str(user_id)
    if not re.fullmatch(r"[1-9][0-9]{0,15}", value):
        raise ValueError("Invalid account id")
    return AUTH_ROOT / value


def has_openai_api_key(user_id) -> bool:
    try:
        return (account_directory(user_id) / "api-key.enc").is_file()
    except ValueError:
        return False


def has_api_key(user_id) -> bool:
    try:
        return (account_directory(user_id) / "api-key.enc").is_file()
    except ValueError:
        return False


def provider_config(user_id) -> dict:
    try:
        path = account_directory(user_id) / "provider.json"
        config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (ValueError, OSError, json.JSONDecodeError):
        config = {}
    if not config and has_openai_api_key(user_id):
        return {"provider": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-5.4-mini"}
    return config if isinstance(config, dict) else {}


def remember(user_id, key: str) -> None:
    _cache[str(user_id)] = key


def forget(user_id=None) -> None:
    if user_id is None:
        _cache.clear()
    else:
        _cache.pop(str(user_id), None)


def get_openai_api_key(user_id) -> str:
    user_id = str(user_id)
    if user_id in _cache:
        return _cache[user_id]
    if not has_openai_api_key(user_id):
        return ""
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    try:
        result = subprocess.run(
            [node, str(ROOT / "siwc.mjs"), "read-api-key", user_id],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Не удалось открыть сохранённый API-ключ. Проверьте Node.js и попробуйте подключить ключ заново.") from None
    key = result.stdout.strip()
    if result.returncode or not key:
        raise RuntimeError("Не удалось расшифровать API-ключ. Подключите его заново командой /api.")
    _cache[user_id] = key
    return key


def get_api_key(user_id) -> str:
    return get_openai_api_key(user_id)


def run_helper(command: str, user_id, payload: dict, timeout: int):
    account_directory(user_id)
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    try:
        result = subprocess.run(
            [node, str(ROOT / "siwc.mjs"), command, str(user_id)],
            cwd=ROOT, input=json.dumps(payload, ensure_ascii=False), capture_output=True,
            text=True, encoding="utf-8", timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("API-сервис не ответил. Повторите запрос позже.") from None
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "API-сервис отклонил запрос.")
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError):
        raise RuntimeError("API-сервис вернул некорректный ответ.") from None
