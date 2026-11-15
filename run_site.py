"""Запуск только сайта «Маркетолог°» без опроса Telegram.

Удобно для PyCharm и правок интерфейса: данные те же, что у бота
(state.json, users.sqlite3). Не запускайте одновременно с main.py на том же
токене: общий замок не даст этого сделать. В этом режиме бот не отвечает в
Telegram, не выполняет расписание и не собирает реакции и комментарии.
Полный запуск бота и сайта вместе остаётся прежним: python main.py.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

import main as bot
from miniapp_server import start_server


def acquire_lock(name):
    lock = (Path(tempfile.gettempdir()) / name).open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("Бот или сайт с этим токеном уже запущен. Остановите его (Ctrl+C / Stop в PyCharm).") from None
    return lock


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    bot_id = bot.BOT_TOKEN.partition(":")[0] or "site"
    lock = acquire_lock(f"ai-marketolog-{bot_id}.lock")
    try:
        bot.recover_pending_state()
        bot.recover_abandoned_publications()
        bot.migrate_profiles()
        if bot.BOT_TOKEN:
            try:
                bot.check_connection()
            except Exception as exc:
                print(f"Telegram недоступен ({exc}); сайт запущен без имени бота и входа через Telegram.")
        else:
            print("TELEGRAM_BOT_TOKEN не задан: вход по email работает, вход через Telegram и публикация нет.")
        port = int(bot.MINIAPP_PORT or 3000)
        server = start_server(bot, port)
        print(f"Маркетолог°: http://127.0.0.1:{server.server_port}  (Ctrl+C или Stop для остановки)")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("Сайт остановлен.")
    finally:
        lock.close()


if __name__ == "__main__":
    main()
