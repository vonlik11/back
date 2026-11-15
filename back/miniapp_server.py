"""HTTP-сервер и REST API веб-платформы / Telegram Mini App «Mark».

Текст: общий серверный RouterAI. Изображения: Recraft через RouterAI.
Контекст и память изолированы по аккаунту Mark.
"""
from __future__ import annotations

import hashlib
import hmac
import html
from html.parser import HTMLParser
import json
import base64
import mimetypes
import os
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
import secrets
import sqlite3
import shutil
from http.cookies import SimpleCookie
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from ai.progress import track, report

from ai.image_provider import ImageError, configured as images_configured, generate_image, render_brand_cover_png, image_model, get_configured_api_key
from ai.prompts import CORE_TZ_RULES, MODE_INSTRUCTIONS, MODE_LABELS, MODES, build_image_prompt, build_instructions, detect_mode
from ai.web_images import download_image, search_images

ROOT = Path(__file__).resolve().parents[1]
WEBSITE_DIR = ROOT / "website"
MEDIA_DIR = ROOT / "instance" / "media"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "BAD_REQUEST"):
        super().__init__(message)
        self.status = status
        self.code = code


class TelegramTextParser(HTMLParser):
    """Keep only Telegram-supported inline formatting and return safe HTML + plain text."""
    ALLOWED = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.html_parts = []
        self.text_parts = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.html_parts.append("<br>")
            self.text_parts.append("\n")
            return
        if tag in ("div", "p"):
            if self.text_parts and not self.text_parts[-1].endswith("\n"):
                self.html_parts.append("<br>")
                self.text_parts.append("\n")
            return
        if tag not in self.ALLOWED:
            return
        normalized = {"strong": "b", "em": "i", "ins": "u", "strike": "s", "del": "s"}.get(tag, tag)
        self.html_parts.append(f"<{normalized}>")
        self.stack.append(normalized)

    def handle_endtag(self, tag):
        if tag in ("div", "p"):
            if self.text_parts and not self.text_parts[-1].endswith("\n"):
                self.html_parts.append("<br>")
                self.text_parts.append("\n")
            return
        normalized = {"strong": "b", "em": "i", "ins": "u", "strike": "s", "del": "s"}.get(tag, tag)
        if normalized in self.stack:
            index = len(self.stack) - 1 - self.stack[::-1].index(normalized)
            for open_tag in reversed(self.stack[index:]):
                self.html_parts.append(f"</{open_tag}>")
            del self.stack[index:]

    def handle_data(self, data):
        self.html_parts.append(html.escape(data, quote=False))
        self.text_parts.append(data)

    def handle_entityref(self, name):
        self.handle_data(html.unescape(f"&{name};"))

    def handle_charref(self, name):
        self.handle_data(html.unescape(f"&#{name};"))

    def finish(self):
        for tag in reversed(self.stack):
            self.html_parts.append(f"</{tag}>")
        return "".join(self.html_parts), "".join(self.text_parts).strip()


def sanitize_telegram_text(source: str) -> tuple[str, str]:
    parser = TelegramTextParser()
    try:
        parser.feed(source or "")
        parser.close()
    except Exception:
        plain = re.sub(r"<[^>]*>", "", source or "")
        return html.escape(plain, quote=False), plain.strip()
    return parser.finish()


# ---------------------------------------------------------------- helpers

def ensure_media_dir() -> Path:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    return MEDIA_DIR


def save_media_bytes(data: bytes, ext: str = "") -> str:
    ensure_media_dir()
    ext = ext or ("png" if data.startswith(b"\x89PNG") else "jpg")
    name = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:16]}.{ext}"
    (MEDIA_DIR / name).write_bytes(data)
    return f"/api/media/{name}"


def media_path(image_url: str) -> Path | None:
    name = (image_url or "").removeprefix("/api/media/")
    if not name or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or ".." in name:
        return None
    path = MEDIA_DIR / name
    return path if path.is_file() else None


def mask_key(key: str) -> str:
    return f"{key[:7]}…{key[-4:]}" if len(key) > 12 else ""


def image_key() -> str:
    return get_configured_api_key()


def extract_facts(profile: dict) -> list[str]:
    facts = [str(x).strip() for x in profile.get("facts") or [] if str(x).strip()]
    if not facts:
        for part in re.split(r"[.\n;]+", profile.get("description") or ""):
            if len(part.strip()) >= 6:
                facts.append(part.strip())
    return facts[:10]


def verify_telegram_init_data(init_data: str, bot_token: str) -> dict | None:
    if not init_data or not bot_token:
        return None
    pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not received or not hmac.compare_digest(expected, received):
        return None
    if time.time() - int(pairs.get("auth_date", "0") or 0) > 86400:
        return None
    try:
        return json.loads(pairs.get("user", "{}"))
    except ValueError:
        return None


# ---------------------------------------------------------------- Shared AI status

def chatgpt_status(bot, chat_id: str) -> dict:
    provider = bot.ai_provider(chat_id)
    config = bot.api_credentials.provider_config(chat_id)
    personal = bot.api_credentials.has_api_key(chat_id)
    return {"connected": bool(provider), "provider": provider or "none",
            "api_provider": config.get("provider", "openai") if personal else "",
            "has_api_key": personal, "has_chatgpt_account": bot.chatgpt_connected(chat_id),
            "scope": "user" if personal or provider == "chatgpt" else "server",
            "model": config.get("model") if personal else (os.getenv("OPENAI_API_MODEL", "gpt-5.4-mini") if provider == "chatgpt" else bot.routerai_client.model_name())}


# ---------------------------------------------------------------- AI generation

def generate_text(bot, chat_id: str, user_text: str, mode: str, platform: str = "", rubric: str = "") -> str:
    extra = " ".join(x for x in (f"Целевая площадка: {platform}." if platform else "", f"Рубрика: {rubric}." if rubric else "") if x)
    try:
        return bot.openai_text(str(chat_id), user_text, extra=extra, post=mode == "post", mode=mode)
    except bot.SetupError as exc:
        raise ApiError(str(exc), 429 if "лимит" in str(exc).lower() else 502, "AI_ERROR") from None


def create_image(bot, chat_id: str, post_text: str, instruction: str = "", source: str = "generate") -> tuple[str, dict]:
    """Иллюстрация к посту: генерация по API-ключу (токены) либо лицензированное фото Wikimedia."""
    report("image", "Генерирую картинку…" if source == "generate" else "Подбираю иллюстрацию…")
    profile = (bot.workspaces.get(chat_id) or {}).get("profile") or {}
    if source == "generate":
        if not images_configured(chat_id):
            raise ApiError("Генерация изображений не настроена. Обратитесь к администратору Mark.", 409, "IMAGE_KEY_MISSING")
        prompt = build_image_prompt(profile, post_text, instruction)
        try:
            data = generate_image(prompt, chat_id)
        except ImageError as exc:
            raise ApiError(str(exc), 502, "IMAGE_ERROR") from None
        url = save_media_bytes(data)
        return url, {"kind": "generated", "image_url": url}
    if source == "web":
        query = bot.local_image_query(post_text, instruction) or "business"
        try:
            candidates = search_images(query)
            if candidates:
                chosen = candidates[0]
                url = save_media_bytes(download_image(chosen["download_url"]))
                meta = {k: v for k, v in chosen.items() if k != "download_url"}
                meta["image_url"] = url
                return url, meta
        except Exception:
            pass
        raise ApiError("Не нашёл подходящее лицензированное фото. Попробуйте генерацию.", 404, "NO_PHOTO")
    url = save_media_bytes(render_brand_cover_png(f"{profile.get('name', '')}:{post_text[:200]}:{time.time()}"), "png")
    return url, {"kind": "cover", "image_url": url}


def publish_web_draft(bot, chat_id: str, draft_id: str) -> str:
    with bot.bot_state_lock:
        workspace = bot.workspaces.get(chat_id) or {}
        draft = bot.state.get("drafts", {}).get(draft_id)
        if not draft or str(draft.get("chat_id")) != chat_id:
            raise ApiError("Черновик не найден.", 404, "DRAFT_NOT_FOUND")
        if workspace.get("paused"):
            raise ApiError("Публикации на паузе.", 409, "PAUSED")
        if draft.get("status") != "pending":
            raise ApiError("Этот пост уже обработан.", 409, "DRAFT_STATE")
        channel = workspace.get("channel", "")
        text = draft.get("text", "")
        formatted = draft.get("formatted_text") or html.escape(text, quote=False)
        image = media_path(draft.get("image_url", ""))
    if not bot.BOT_TOKEN or not channel:
        raise ApiError("Подключите Telegram-канал в профиле: бот должен быть администратором канала.", 409, "NO_CHANNEL")
    if image and bot.text_length(text) > 1024:
        raise ApiError("Для поста с картинкой сократите текст до 1024 символов.", 400, "TOO_LONG")
    try:
        info = bot.check_channel(channel)
        if image:
            sent = bot.send_photo(info["id"], image.read_bytes(), formatted, {"inline_keyboard": []}, parse_mode="HTML")
        else:
            sent = bot.tg("sendMessage", {"chat_id": info["id"], "text": formatted, "parse_mode": "HTML", "disable_web_page_preview": True})
    except bot.SetupError as exc:
        raise ApiError(str(exc), 409, "CHANNEL_ERROR") from None
    except Exception:
        raise ApiError("Telegram не подтвердил публикацию. Проверьте канал и права бота.", 502, "TELEGRAM_ERROR") from None
    with bot.bot_state_lock:
        draft["status"] = "published"
        draft["message_id"] = sent["message_id"]
        draft["channel"] = str(info["id"])
        draft["published_at"] = bot.bot_time().isoformat()
        bot.write_json(bot.STATE_FILE, bot.state)
        try:
            bot.user_database.record_post(chat_id, str(info["id"]), sent["message_id"], draft["published_at"], text)
        except Exception:
            pass
    return workspace.get("channel_label", channel)


# ---------------------------------------------------------------- workspace / state

def ensure_workspace(bot) -> str:
    with bot.bot_state_lock:
        if bot.workspaces:
            return next(iter(bot.workspaces))
        chat_id = "100001"
        profile = bot.read_json(bot.PROFILE_FILE, {})
        bot.workspaces[chat_id] = {
            "channel": "", "channel_label": "",
            "profile": {
                "name": profile.get("name") or "Моя компания",
                "description": profile.get("description") or "",
                "tone": "Экспертный, спокойный, без клише",
                "rules": "Только проверенные факты. Соблюдение ФЗ «О рекламе»: без «лучший», «№1», «100% гарантия».",
            },
            "post_style": ws.get("post_style", bot.DEFAULT_POST_STYLE),
            "post_style_label": bot.POST_STYLES.get(ws.get("post_style", bot.DEFAULT_POST_STYLE), {}).get("label", ""),
            "post_styles": [{"id": key, "label": value["label"]} for key, value in bot.POST_STYLES.items()],
            "registration": {"display_name": "Владелец", "telegram_user_id": chat_id, "registered_at": bot.bot_time().isoformat()},
        }
        bot.write_json(bot.STATE_FILE, bot.state)
        return chat_id


def serialize_state(bot, chat_id: str, owner: bool = True, account_id: str | None = None) -> dict:
    with bot.bot_state_lock:
        ws = bot.workspaces.get(chat_id) or {}
        profile = ws.get("profile") or {}
        reg = ws.get("registration") or {}
        drafts = []
        for draft_id, d in reversed(list(bot.state.get("drafts", {}).items())):
            if str(d.get("chat_id")) != chat_id or d.get("status") == "superseded":
                continue
            text = d.get("text", "")
            drafts.append({
                "id": draft_id, "text": text, "status": d.get("status", "pending"),
                "formatted_text": d.get("formatted_text", ""),
                "message_id": d.get("message_id", ""),
                "title": d.get("title") or (text.splitlines()[0][:80] if text else "Публикация"),
                "platform": d.get("platform", "Telegram"), "rubric": d.get("rubric", ""),
                "image_url": d.get("image_url", ""), "image_kind": (d.get("photo_source") or {}).get("kind", ""),
                "research_sources": d.get("research_sources", []),
                "has_telegram_photo": bool(d.get("photo_id")),
                "created_at": d.get("created_at", ""), "published_at": d.get("published_at", ""),
            })
        history = bot.state.get("chats", {}).get(chat_id, [])[-60:]
        key = image_key()
        personal_image_key = (bot.api_credentials.has_api_key(chat_id)
                              and bot.api_credentials.provider_config(chat_id).get("provider") == "routerai")
        workspace_rows = []
        if owner and account_id:
            with bot.user_database.connect() as db:
                rows = db.execute("SELECT workspace_id FROM web_workspaces WHERE user_id=? ORDER BY created_at", (account_id,)).fetchall()
            for row in rows:
                cid = str(row["workspace_id"])
                item = bot.workspaces.get(cid) or {}
                item_profile = item.get("profile") or {}
                workspace_rows.append({"chat_id": cid, "name": item_profile.get("name", cid),
                                       "industry": item_profile.get("industry", ""),
                                       "description": item_profile.get("description", "")})
        return {
            "ok": True,
            "chat_id": chat_id,
            "owner": owner,
            "workspaces": workspace_rows,
            "profile": {
                "name": profile.get("name", ""), "description": profile.get("description", ""),
                "industry": profile.get("industry", ""), "tone": profile.get("tone", ""),
                "rules": profile.get("rules", ""), "facts": extract_facts(profile),
            },
            "user": {"display_name": reg.get("display_name", ""), "email": reg.get("email", "")},
            "channel": {
                "id": ws.get("channel", ""), "label": ws.get("channel_label", "") or ws.get("channel", ""),
                "schedule": ws.get("schedule", ""), "timezone": bot.TIMEZONE, "paused": bool(ws.get("paused")),
            },
            "ai": chatgpt_status(bot, chat_id),
            "chatgpt": chatgpt_status(bot, chat_id),
            "memory": bot.user_database.memory(chat_id),
            "images": {"configured": personal_image_key or bool(key) or images_configured(chat_id),
                       "key_masked": "Личный RouterAI API" if personal_image_key else ("Общий ключ сервера" if images_configured(chat_id) else ""),
                       "model": image_model()},
            "modes": [{"id": m, "label": MODE_LABELS[m]} for m in MODES],
            "drafts": drafts,
            "chat_history": history,
            "analytics": bot.user_database.analytics(chat_id, limit=12),
        }


def save_draft(bot, chat_id: str, text: str, platform: str, rubric: str, image_url: str = "", source: dict | None = None) -> str:
    draft_id = uuid.uuid4().hex
    with bot.bot_state_lock:
        ws = bot.workspaces.get(chat_id) or {}
        draft = {
            "chat_id": chat_id, "channel": ws.get("channel", ""), "text": text,
            "title": text.splitlines()[0][:80] if text else "Публикация",
            "platform": platform, "rubric": rubric, "status": "pending",
            "created_at": bot.bot_time().isoformat(),
        }
        if image_url:
            draft["image_url"] = image_url
            draft["photo_source"] = source or {}
        with bot.research_sources_lock:
            sources = bot.research_sources.pop(str(chat_id), [])
        if sources:
            draft["research_sources"] = sources
        bot.state.setdefault("drafts", {})[draft_id] = draft
        bot.write_json(bot.STATE_FILE, bot.state)
    return draft_id


# ---------------------------------------------------------------- HTTP

def make_handler(bot):
    with bot.user_database.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS web_sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires REAL NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS web_workspaces (user_id TEXT NOT NULL, workspace_id TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(user_id, workspace_id))")
    attempts = {}
    attempts_lock = threading.Lock()
    progress = {}
    progress_lock = threading.Lock()
    web_chatgpt_logins = {}
    web_chatgpt_lock = threading.Lock()

    def update_progress(chat_id, request_id, stage, message):
        with progress_lock:
            now = time.monotonic()
            for key in list(progress):
                if now - progress[key]["updated"] > 900:
                    progress.pop(key)
            progress[(chat_id, request_id)] = {"stage": stage, "message": message, "updated": now}

    class Handler(BaseHTTPRequestHandler):
        server_version = "Mark/2.0"

        def log_message(self, *args):
            return

        # ---- io
        def send_json(self, payload: dict, status: int = 200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if getattr(self, "session_cookie", None):
                self.send_header("Set-Cookie", self.session_cookie)
            self.end_headers()
            self.wfile.write(body)

        def send_error_json(self, exc: ApiError):
            self.send_json({"success": False, "ok": False, "error": {"code": exc.code, "message": str(exc)}}, exc.status)

        def send_file(self, path: Path, content_type: str | None = None, cache: str = "no-cache"):
            if not path.is_file():
                self.send_error_json(ApiError("Файл не найден", 404, "NOT_FOUND"))
                return
            data = path.read_bytes()
            if not content_type:
                content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(data)

        def body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 15 * 1024 * 1024:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except (ValueError, UnicodeDecodeError):
                return {}

        # ---- auth
        def identify(self) -> tuple[str, bool]:
            """Возвращает (chat_id, is_owner)."""
            tg_user = verify_telegram_init_data(self.headers.get("X-Telegram-Init-Data", ""), bot.BOT_TOKEN)
            if tg_user and tg_user.get("id"):
                chat_id = str(tg_user["id"])
                if chat_id not in bot.workspaces:
                    raise ApiError("Сначала зарегистрируйтесь в боте командой /start.", 403, "NOT_REGISTERED")
                self.account_id = None
                return chat_id, False
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
                token = cookie["mark_session"].value
            except (KeyError, ValueError):
                raise ApiError("Войдите в аккаунт Mark.", 401, "AUTH_REQUIRED") from None
            digest = hashlib.sha256(token.encode()).hexdigest()
            with bot.user_database.connect() as db:
                row = db.execute("SELECT s.user_id FROM web_sessions s JOIN users u ON u.telegram_id=s.user_id WHERE s.token_hash=? AND s.expires>?", (digest, time.time())).fetchone()
            if not row:
                raise ApiError("Сессия истекла. Войдите снова.", 401, "AUTH_REQUIRED")
            account_id = str(row["user_id"])
            bot.ensure_workspace(account_id)
            with bot.user_database.connect() as db:
                db.execute("INSERT OR IGNORE INTO web_workspaces(user_id, workspace_id, created_at) VALUES (?, ?, ?)", (account_id, account_id, time.time()))
                linked = db.execute("SELECT workspace_id FROM web_workspaces WHERE user_id=? AND workspace_id=?", (account_id, self.headers.get("X-Mark-Workspace", ""))).fetchone()
            requested = str(self.headers.get("X-Mark-Workspace", "")).strip()
            if requested:
                if not linked or requested not in bot.workspaces:
                    raise ApiError("Эта компания не подключена к вашему аккаунту.", 403, "WORKSPACE_FORBIDDEN")
                chat_id = requested
            else:
                chat_id = account_id
            self.account_id = account_id
            return chat_id, True

        def authenticate_account(self, route, data):
            now = time.time()
            with attempts_lock:
                recent = [t for t in attempts.get(self.client_address[0], []) if now - t < 60]
                if len(recent) >= 10:
                    raise ApiError("Слишком много попыток. Подождите минуту.", 429, "RATE_LIMIT")
                attempts[self.client_address[0]] = recent + [now]
            email = str(data.get("email", "")).strip().casefold()
            password = str(data.get("password", ""))
            if route == "/api/auth/register":
                if not bot.valid_email(email) or not 12 <= len(password.strip()) <= 128:
                    raise ApiError("Введите email и пароль длиной от 12 до 128 символов.")
                user_id = str(secrets.randbelow(8 * 10**14) + 10**14)
                name = str(data.get("name", "")).strip()[:80] or email.split("@")[0]
                with bot.bot_state_lock:
                    if bot.user_database.email_exists(email):
                        raise ApiError("Этот email уже зарегистрирован.", 409, "EMAIL_TAKEN")
                    bot.user_database.save(user_id, email, bot.password_record(password.strip()), display_name=name)
                    bot.workspaces[user_id] = {"channel": "", "profile": {}, "registration": {"email": email, "display_name": name, "web_account": True}}
                    bot.write_json(bot.STATE_FILE, bot.state)
                with bot.user_database.connect() as db:
                    db.execute("INSERT OR IGNORE INTO web_workspaces(user_id, workspace_id, created_at) VALUES (?, ?, ?)", (user_id, user_id, now))
            else:
                user_id = bot.user_database.authenticate(email, password)
                if not user_id:
                    raise ApiError("Неверный email или пароль.", 401, "INVALID_CREDENTIALS")
                bot.ensure_workspace(user_id)
                with bot.user_database.connect() as db:
                    db.execute("INSERT OR IGNORE INTO web_workspaces(user_id, workspace_id, created_at) VALUES (?, ?, ?)", (user_id, user_id, now))
            token = secrets.token_urlsafe(32)
            with bot.user_database.connect() as db:
                db.execute("DELETE FROM web_sessions WHERE expires < ?", (now,))
                db.execute("INSERT INTO web_sessions VALUES (?, ?, ?)", (hashlib.sha256(token.encode()).hexdigest(), user_id, now + 604800))
            secure = "; Secure" if os.getenv("COOKIE_SECURE") == "1" else ""
            self.session_cookie = f"mark_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=604800{secure}"
            self.account_id = user_id
            return user_id

        # ---- routes
        def do_GET(self):
            route = urllib.parse.urlsplit(self.path).path
            statics = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/index.html": ("index.html", "text/html; charset=utf-8"),
                "/styles.css": ("styles.css", "text/css; charset=utf-8"),
                "/app.js": ("app.js", "application/javascript; charset=utf-8"),
                "/mark-bridge.js": ("mark-bridge.js", "application/javascript; charset=utf-8"),
                "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8"),
            }
            if route in statics:
                rel, ctype = statics[route]
                self.send_file(WEBSITE_DIR / rel, ctype)
                return
            if route.startswith("/assets/"):
                asset = (WEBSITE_DIR / route.lstrip("/")).resolve()
                if asset.is_file() and WEBSITE_DIR.resolve() in asset.parents:
                    self.send_file(asset, mimetypes.guess_type(asset.name)[0] or "application/octet-stream")
                else:
                    self.send_error_json(ApiError("Файл не найден", 404, "NOT_FOUND"))
                return
            if route.startswith("/api/media/"):
                try:
                    chat_id, owner = self.identify()
                    allowed = any(str(d.get("chat_id")) == chat_id and d.get("image_url") == route for d in list(bot.state.get("drafts", {}).values()))
                    path = media_path(route) if allowed else None
                    if not path:
                        raise ApiError("Файл не найден", 404, "NOT_FOUND")
                    self.send_file(path, cache="private, no-cache")
                except ApiError as exc:
                    self.send_error_json(exc)
                return
            try:
                chat_id, owner = self.identify()
                if route == "/api/state":
                    self.send_json(serialize_state(bot, chat_id, owner, getattr(self, "account_id", None)))
                elif route == "/api/ai/chatgpt/status":
                    status_path = ROOT / ".auth" / "telegram" / chat_id / "login-status.json"
                    try:
                        login_status = json.loads(status_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        login_status = {}
                    process = web_chatgpt_logins.get(chat_id)
                    self.send_json({"ok": True, "connected": bot.chatgpt_connected(chat_id),
                                    "state": login_status.get("state", "idle"),
                                    "stage": login_status.get("stage", ""),
                                    "process_running": bool(process and process.poll() is None)})
                elif route == "/api/chat/progress":
                    request_id = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("request_id", [""])[0]
                    with progress_lock:
                        current = progress.get((chat_id, request_id))
                        result = {k: current[k] for k in ("stage", "message")} if current else {"stage": "connecting", "message": "Подключаюсь к Mark…"}
                    self.send_json({"ok": True, "progress": result})
                elif route == "/api/modes":
                    self.send_json({"ok": True, "core_rules": CORE_TZ_RULES,
                                    "modes": [{"id": m, "label": MODE_LABELS[m], "instructions": MODE_INSTRUCTIONS[m]} for m in MODES],
                                    "post_styles": [{"id": key, "label": value["label"]} for key, value in bot.POST_STYLES.items()]})
                else:
                    raise ApiError("Маршрут не найден", 404, "NOT_FOUND")
            except ApiError as exc:
                self.send_error_json(exc)

        def do_POST(self):
            route = urllib.parse.urlsplit(self.path).path
            data = self.body()
            try:
                origin = self.headers.get("Origin")
                if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                    raise ApiError("Недопустимый источник запроса.", 403, "ORIGIN")
                if route in ("/api/auth/login", "/api/auth/register"):
                    chat_id = self.authenticate_account(route, data)
                    self.send_json({"ok": True, "state": serialize_state(bot, chat_id, True, chat_id)})
                    return
                chat_id, owner = self.identify()
                handler = getattr(self, "post_" + route.removeprefix("/api/").replace("/", "_").replace("-", "_"), None)
                if not route.startswith("/api/") or handler is None:
                    raise ApiError("Маршрут не найден", 404, "NOT_FOUND")
                operation_lock = bot.workspace_lock(chat_id)
                if not operation_lock.acquire(blocking=False):
                    raise ApiError("Mark уже выполняет ваш запрос. Дождитесь завершения.", 409, "BUSY")
                try:
                    result = handler(chat_id, owner, data)
                finally:
                    operation_lock.release()
                result.setdefault("ok", True)
                if "state" not in result:
                    result["state"] = serialize_state(bot, chat_id, owner, getattr(self, "account_id", None))
                self.send_json(result)
            except ApiError as exc:
                self.send_error_json(exc)
            except Exception as exc:  # noqa: BLE001
                print(f"Web API error {route}: {type(exc).__name__}: {exc}")
                self.send_error_json(ApiError("Внутренняя ошибка сервера.", 500, "INTERNAL"))

        def post_auth_logout(self, chat_id, owner, data):
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            if "mark_session" in cookie:
                with bot.user_database.connect() as db:
                    db.execute("DELETE FROM web_sessions WHERE token_hash=?", (hashlib.sha256(cookie["mark_session"].value.encode()).hexdigest(),))
            self.session_cookie = "mark_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
            return {"state": None}

        # Legacy OAuth routes explicitly retired, including stale browser tabs.
        def post_chatgpt_login(self, chat_id, owner, data):
            raise ApiError("Вход через ChatGPT отменён. Mark использует общий RouterAI.", 410, "OAUTH_REMOVED")

        post_chatgpt_callback = post_chatgpt_login
        post_chatgpt_logout = post_chatgpt_login

        def post_ai_api_key(self, chat_id, owner, data):
            provider = str(data.get("provider", "openai"))
            if provider not in (*bot.API_PROVIDERS, "custom"):
                raise ApiError("Выберите поддерживаемого API-провайдера.", 400, "BAD_PROVIDER")
            key = str(data.get("api_key", "")).strip()
            if not 12 <= len(key) <= 500 or any(char.isspace() for char in key):
                raise ApiError("API-ключ должен быть одной строкой длиной от 12 до 500 символов.", 400, "BAD_KEY")
            if provider == "custom":
                try:
                    base_url = bot.valid_api_endpoint(str(data.get("base_url", "")))
                except bot.SetupError as exc:
                    raise ApiError(str(exc), 400, "BAD_ENDPOINT") from None
                model = str(data.get("model", "")).strip()[:160]
                if not model:
                    raise ApiError("Укажите точный ID модели.", 400, "BAD_MODEL")
                config = {"provider": "custom", "label": "Совместимый API", "base_url": base_url, "model": model}
            else:
                config = dict(bot.API_PROVIDERS[provider])
                model = str(data.get("model", "")).strip()[:160]
                if model:
                    config["model"] = model
            try:
                bot.save_api_key(chat_id, key, config)
            except bot.SetupError as exc:
                raise ApiError(str(exc), 400, "API_SETUP_FAILED") from None
            return {"message": f"{config.get('label', provider)} API подключён."}

        def post_ai_check(self, chat_id, owner, data):
            if not bot.ai_provider(chat_id):
                raise ApiError("Сначала подключите ChatGPT или API-провайдера.", 409, "AI_NOT_CONNECTED")
            try:
                bot.openai_text(chat_id, "Ответь одним словом: OK", mode="chat")
            except bot.SetupError as exc:
                raise ApiError(str(exc), 502, "AI_CHECK_FAILED") from None
            return {"message": "Подключение работает. Проверочный запрос выполнен."}

        def post_ai_chatgpt_start(self, chat_id, owner, data):
            with bot.chatgpt_logins_lock:
                telegram_login = bot.chatgpt_logins.get(chat_id)
                if telegram_login and telegram_login.poll() is None:
                    raise ApiError("Сначала завершите вход ChatGPT, который уже запущен в Telegram.", 409, "LOGIN_RUNNING")
            with web_chatgpt_lock:
                current = web_chatgpt_logins.get(chat_id)
                if current and current.poll() is None:
                    raise ApiError("Вход через ChatGPT уже запущен.", 409, "LOGIN_RUNNING")
                node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
                try:
                    process = subprocess.Popen(
                        [node, str(ROOT / "siwc.mjs"), "login-telegram", chat_id], cwd=ROOT,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        encoding="utf-8", bufsize=1,
                    )
                except OSError:
                    raise ApiError("Не удалось запустить подключение ChatGPT. Проверьте установку Node.js.", 503, "NODE_UNAVAILABLE") from None
                web_chatgpt_logins[chat_id] = process

            first_line = []
            ready = threading.Event()
            def read_login_url():
                try:
                    first_line.append(process.stdout.readline() if process.stdout else "")
                finally:
                    ready.set()
            threading.Thread(target=read_login_url, daemon=True).start()
            if not ready.wait(20):
                process.terminate()
                raise ApiError("Сервис входа ChatGPT не ответил вовремя.", 504, "LOGIN_TIMEOUT")
            try:
                payload = json.loads(first_line[0])
                url = payload.get("url", "")
                parsed_url = urllib.parse.urlsplit(url)
                if parsed_url.hostname != "auth.openai.com" or parsed_url.scheme != "https":
                    raise ValueError("Invalid OAuth URL")
            except (IndexError, ValueError, json.JSONDecodeError):
                process.terminate()
                raise ApiError("Не удалось получить ссылку авторизации ChatGPT.", 502, "LOGIN_START_FAILED") from None
            return {"url": url, "message": "Откройте ссылку и подтвердите доступ. Затем вернитесь на сайт."}

        def post_ai_disconnect(self, chat_id, owner, data):
            kind = str(data.get("kind", "all"))
            if kind not in ("api", "chatgpt", "all"):
                raise ApiError("Неизвестный тип подключения.", 400, "BAD_PROVIDER")
            directory = bot.api_credentials.account_directory(chat_id)
            if kind in ("api", "all"):
                bot.api_credentials.forget(chat_id)
                for name in ("api-key.enc", "provider.json"):
                    (directory / name).unlink(missing_ok=True)
            if kind in ("chatgpt", "all"):
                (directory / "chatgpt.enc").unlink(missing_ok=True)
                (directory / "registration.json").unlink(missing_ok=True)
            provider_file = directory / "provider"
            if kind == "all":
                provider_file.unlink(missing_ok=True)
            elif kind == "api" and not bot.chatgpt_connected(chat_id):
                provider_file.unlink(missing_ok=True)
            elif kind == "chatgpt" and bot.api_credentials.has_api_key(chat_id):
                provider_file.write_text("api", encoding="utf-8")
            elif kind == "chatgpt":
                provider_file.unlink(missing_ok=True)
            bot.routerai_client.clear_cached_clients()
            return {"message": "Подключение отключено."}

        def post_memory(self, chat_id, owner, data):
            try:
                bot.user_database.remember(chat_id, data.get("name"), data.get("value"))
            except ValueError as exc:
                raise ApiError(str(exc), 400, "BAD_MEMORY") from None
            return {}

        # ---- images key (tokens only for images)
        def post_images_key(self, chat_id, owner, data):
            raise ApiError("Подключите личный OpenAI API в Telegram-боте командой /api.", 410, "BOT_API_KEY")

        # ---- chat
        def post_chat(self, chat_id, owner, data):
            request_id = str(data.get("request_id", ""))[:80] or uuid.uuid4().hex
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
                raise ApiError("Некорректный идентификатор запроса.", 400, "BAD_REQUEST_ID")
            callback = lambda stage, message: update_progress(chat_id, request_id, stage, message)
            with track(callback):
                report("context", "Подключение установлено. Читаю данные компании…")
                try:
                    result = self.process_chat(chat_id, owner, data)
                except Exception:
                    report("error", "Не удалось завершить запрос. Подробности — в сообщении чата.")
                    raise
                report("done", "Текст готов; картинка не создана." if result.get("image_error") else "Готово")
                return result

        def process_chat(self, chat_id, owner, data):
            text = str(data.get("text", "")).strip()[:4000]
            if not text:
                raise ApiError("Напишите сообщение.", 400, "EMPTY")
            requested = str(data.get("mode", "chat"))
            mode = requested if requested in MODES and requested != "chat" else detect_mode(text, None)
            platform = str(data.get("platform", "Telegram"))[:20]
            rubric = str(data.get("rubric", ""))[:60]
            report("text", "Готовлю текст…")
            answer = generate_text(bot, chat_id, text, mode, platform, rubric)
            draft_id, image_url, image_error = "", "", ""
            if mode == "post":
                if data.get("with_image", True):
                    try:
                        image_url, source = create_image(bot, chat_id, answer, text, "generate")
                    except ApiError as exc:
                        image_error, source = str(exc), {}
                else:
                    source = {}
                report("saving", "Сохраняю черновик…")
                draft_id = save_draft(bot, chat_id, answer, platform, rubric, image_url, source)
            now = bot.bot_time().strftime("%H:%M")
            with bot.bot_state_lock:
                history = bot.state.setdefault("chats", {}).setdefault(chat_id, [])
                # The shared generation service has already saved the exchange.
                if history:
                    history[-1].update(time=now)
                    if image_error:
                        history[-1]["image_error"] = image_error
                    if draft_id:
                        history[-1].update(draft_id=draft_id, image_url=image_url)
                bot.write_json(bot.STATE_FILE, bot.state)
            return {"mode": mode, "answer": answer, "draft_id": draft_id, "image_error": image_error}

        def post_chat_clear(self, chat_id, owner, data):
            bot.user_database.clear_conversation(chat_id)
            with bot.bot_state_lock:
                bot.state.setdefault("chats", {})[chat_id] = []
                bot.write_json(bot.STATE_FILE, bot.state)
            return {}

        # ---- posts
        def post_posts_generate(self, chat_id, owner, data):
            topic = str(data.get("topic", "")).strip()[:2000]
            if not topic:
                raise ApiError("Опишите тему поста.", 400, "EMPTY")
            platform = str(data.get("platform", "Telegram"))[:20]
            rubric = str(data.get("rubric", ""))[:60]
            text = generate_text(bot, chat_id, topic, "post", platform, rubric)
            image_url, source, image_error = "", {}, ""
            if data.get("with_image", True):
                try:
                    image_url, source = create_image(bot, chat_id, text, str(data.get("image_prompt", "")) or topic, "generate")
                except ApiError as exc:
                    image_error = str(exc)
            return {"draft_id": save_draft(bot, chat_id, text, platform, rubric, image_url, source), "image_error": image_error}

        def post_posts_image(self, chat_id, owner, data):
            draft_id = str(data.get("draft_id", ""))
            with bot.bot_state_lock:
                draft = bot.state.get("drafts", {}).get(draft_id)
                if not draft or str(draft.get("chat_id")) != chat_id:
                    raise ApiError("Черновик не найден.", 404, "DRAFT_NOT_FOUND")
                text = draft.get("text", "")
            source = data.get("source", "generate")
            url, meta = create_image(bot, chat_id, text, str(data.get("instruction", "")), source if source in ("generate", "web", "cover") else "generate")
            with bot.bot_state_lock:
                draft["image_url"] = url
                draft["photo_source"] = meta
                draft.pop("photo_id", None)
                bot.write_json(bot.STATE_FILE, bot.state)
            return {"image_url": url}

        def post_posts_upload_image(self, chat_id, owner, data):
            draft_id = str(data.get("draft_id", ""))
            encoded = str(data.get("image", ""))
            if len(encoded) > 14_000_000:
                raise ApiError("Изображение должно быть меньше 10 МБ.", 413, "IMAGE_TOO_LARGE")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except ValueError:
                raise ApiError("Не удалось прочитать изображение.", 400, "BAD_IMAGE") from None
            if not 16 <= len(raw) <= 10 * 1024 * 1024:
                raise ApiError("Изображение должно быть меньше 10 МБ.", 413, "IMAGE_TOO_LARGE")
            if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                extension = "png"
            elif raw.startswith(b"\xff\xd8\xff"):
                extension = "jpg"
            else:
                raise ApiError("Поддерживаются изображения PNG и JPEG.", 400, "BAD_IMAGE")
            with bot.bot_state_lock:
                draft = bot.state.get("drafts", {}).get(draft_id)
                if not draft or str(draft.get("chat_id")) != chat_id or draft.get("status") != "pending":
                    raise ApiError("Черновик не найден или уже обработан.", 404, "DRAFT_NOT_FOUND")
                image_url = save_media_bytes(raw, extension)
                draft["image_url"] = image_url
                draft["photo_source"] = {"kind": "user", "image_url": image_url}
                draft.pop("photo_id", None)
                bot.write_json(bot.STATE_FILE, bot.state)
            return {"image_url": image_url}

        def post_drafts_action(self, chat_id, owner, data):
            draft_id = str(data.get("draft_id", ""))
            action = str(data.get("action", ""))
            if action == "approve":
                return {"message": f"Опубликовано в {publish_web_draft(bot, chat_id, draft_id)}"}
            with bot.bot_state_lock:
                draft = bot.state.get("drafts", {}).get(draft_id)
                if not draft or str(draft.get("chat_id")) != chat_id:
                    raise ApiError("Черновик не найден.", 404, "DRAFT_NOT_FOUND")
                if action == "update":
                    source = str(data.get("formatted_text", data.get("text", ""))).strip()[:7000]
                    formatted, text = sanitize_telegram_text(source)
                    if not text:
                        raise ApiError("Текст не может быть пустым.", 400, "EMPTY")
                    if len(text) > 3500:
                        raise ApiError("Текст должен быть короче 3500 символов.", 400, "TOO_LONG")
                    draft["text"] = text
                    draft["formatted_text"] = formatted
                    draft["title"] = text.splitlines()[0][:80]
                elif action == "remove_image":
                    for key in ("image_url", "photo_id", "photo_source"):
                        draft.pop(key, None)
                elif action == "reject":
                    draft["status"] = "rejected"
                else:
                    raise ApiError("Неизвестное действие.", 400, "BAD_ACTION")
                bot.write_json(bot.STATE_FILE, bot.state)
            return {}

        # ---- profile
        def post_channel_check(self, chat_id, owner, data):
            channel = (bot.workspaces.get(chat_id) or {}).get("channel")
            if not channel:
                raise ApiError("Укажите канал в паспорте компании.", 409, "NO_CHANNEL")
            try:
                info = bot.check_channel(channel)
            except bot.SetupError as exc:
                raise ApiError(str(exc), 409, "CHANNEL_ERROR") from None
            return {"message": "Telegram подтвердил права бота"}

        def post_posts_revise(self, chat_id, owner, data):
            draft = bot.state.get("drafts", {}).get(str(data.get("draft_id")))
            if not draft or str(draft.get("chat_id")) != chat_id:
                raise ApiError("Черновик не найден.", 404)
            instruction = str(data.get("instruction", "")).strip()[:2000]
            if not instruction:
                raise ApiError("Опишите изменения.")
            text = generate_text(bot, chat_id, draft["text"] + "\nПравки: " + instruction, "post")
            new_id = save_draft(bot, chat_id, text, draft.get("platform", "Telegram"), draft.get("rubric", ""), draft.get("image_url", ""), draft.get("photo_source"))
            with bot.bot_state_lock:
                if draft.get("status") == "pending":
                    draft["status"] = "superseded"
                bot.write_json(bot.STATE_FILE, bot.state)
            return {"draft_id": new_id}

        def post_posts_edit_published(self, chat_id, owner, data):
            draft_id = str(data.get("draft_id", ""))
            instruction = str(data.get("instruction", "")).strip()[:2000]
            with bot.bot_state_lock:
                draft = bot.state.get("drafts", {}).get(draft_id)
                if not draft or str(draft.get("chat_id")) != chat_id or draft.get("status") != "published":
                    raise ApiError("Опубликованный пост не найден.", 404, "PUBLISHED_POST_NOT_FOUND")
                message_id = draft.get("message_id")
                channel = str(draft.get("channel") or (bot.workspaces.get(chat_id) or {}).get("channel") or "")
                current_text = draft.get("text", "")
                has_photo = bool(draft.get("image_url") or draft.get("photo_id"))
            if not instruction:
                raise ApiError("Опишите, что изменить в опубликованном посте.", 400, "EMPTY")
            if not message_id or not channel:
                raise ApiError("У этого поста нет сохранённой ссылки на сообщение Telegram. Старые публикации нельзя редактировать из сайта.", 409, "MESSAGE_NOT_TRACKED")
            updated_text = generate_text(bot, chat_id,
                f"Исправь опубликованный текст по инструкции. Верни только готовый текст без пояснений.\n\nТекущий текст:\n{current_text}\n\nИнструкция:\n{instruction}", "post")
            if not updated_text.strip():
                raise ApiError("ИИ вернул пустой текст. Попробуйте сформулировать правку иначе.", 502, "EMPTY_AI_RESULT")
            safe_html = html.escape(updated_text.strip(), quote=False)
            if has_photo and bot.text_length(updated_text) > 1024:
                raise ApiError("Новая подпись длиннее лимита Telegram для поста с картинкой (1024 символа).", 400, "TOO_LONG")
            method = "editMessageCaption" if has_photo else "editMessageText"
            payload = {"chat_id": channel, "message_id": message_id,
                       "caption" if has_photo else "text": safe_html, "parse_mode": "HTML"}
            if not has_photo:
                payload["disable_web_page_preview"] = True
            try:
                bot.tg(method, payload)
            except (bot.TelegramError, bot.SetupError) as exc:
                raise ApiError(f"Telegram не изменил пост: {exc}", 409, "TELEGRAM_EDIT_FAILED") from None
            with bot.bot_state_lock:
                draft["text"] = updated_text.strip()
                draft["formatted_text"] = safe_html
                draft["title"] = updated_text.strip().splitlines()[0][:80]
                draft["edited_at"] = bot.bot_time().isoformat()
                bot.write_json(bot.STATE_FILE, bot.state)
            return {"message": "Опубликованный пост изменён в Telegram."}

        def post_profile(self, chat_id, owner, data):
            with bot.bot_state_lock:
                ws = bot.workspaces.setdefault(chat_id, {})
                profile = ws.setdefault("profile", {})
                if "paused" in data:
                    ws["paused"] = bool(data["paused"])
                for field, limit in (("name", 150), ("description", 2000), ("industry", 120), ("tone", 300), ("rules", 600)):
                    if field in data:
                        profile[field] = str(data[field]).strip()[:limit]
                if "post_style" in data:
                    style = str(data["post_style"])
                    if style not in bot.POST_STYLES:
                        raise ApiError("Неизвестный стиль публикаций.", 400, "BAD_STYLE")
                    ws["post_style"] = style
                if isinstance(data.get("facts"), list):
                    profile["facts"] = [str(x).strip()[:300] for x in data["facts"] if str(x).strip()][:20]
                if "display_name" in data:
                    ws.setdefault("registration", {})["display_name"] = str(data["display_name"]).strip()[:80]
                if "channel" in data:
                    raw = str(data["channel"]).strip()[:80]
                    if raw and raw != ws.get("channel_label"):
                        try:
                            address = bot.channel_address(raw)
                        except bot.SetupError as exc:
                            raise ApiError(str(exc), 400, "BAD_CHANNEL") from None
                        ws["channel"] = address
                        ws["channel_label"] = address
                    elif not raw:
                        ws["channel"] = ws["channel_label"] = ""
                if "schedule" in data:
                    value = str(data["schedule"]).strip()
                    if value in ("", "off"):
                        ws.pop("schedule", None)
                    elif re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                        ws["schedule"] = value
                    else:
                        raise ApiError("Время в формате ЧЧ:ММ.", 400, "BAD_TIME")
                bot.write_json(bot.STATE_FILE, bot.state)
            return {}

        def post_workspaces_create(self, chat_id, owner, data):
            account_id = getattr(self, "account_id", None)
            if not owner or not account_id:
                raise ApiError("Недоступно.", 403, "FORBIDDEN")
            name = str(data.get("name", "Новая компания")).strip()[:150] or "Новая компания"
            new_id = "9" + str(secrets.randbelow(8 * 10**14) + 10**14)
            with bot.bot_state_lock:
                while new_id in bot.workspaces:
                    new_id = "9" + str(secrets.randbelow(8 * 10**14) + 10**14)
                bot.workspaces[new_id] = {
                    "channel": "", "channel_label": "",
                    "profile": {"name": name, "description": "", "industry": str(data.get("industry", "")).strip()[:120]},
                    "registration": {"display_name": "Владелец", "telegram_user_id": new_id, "registered_at": bot.bot_time().isoformat()},
                }
                bot.write_json(bot.STATE_FILE, bot.state)
            with bot.user_database.connect() as db:
                db.execute("INSERT INTO web_workspaces(user_id, workspace_id, created_at) VALUES (?, ?, ?)", (account_id, new_id, time.time()))
            return {"chat_id": new_id, "state": serialize_state(bot, new_id, owner, account_id)}

    return Handler


def start_server(bot_module, port: int = 3000) -> ThreadingHTTPServer:
    ensure_media_dir()
    host = os.getenv("MINIAPP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    server = ThreadingHTTPServer((host, int(port)), make_handler(bot_module))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
