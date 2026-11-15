"""Backend-модуль платформы Mark (БД и HTTP API сервера Mini App / веб-интерфейса)."""
from .database import UserDatabase
from .miniapp_server import start_server

__all__ = ["UserDatabase", "start_server"]
