"""AI-модуль платформы Mark (промпты по ТЗ, режимы работы, генерация изображений)."""
from .prompts import (
    MODES,
    MODE_LABELS,
    CORE_TZ_RULES,
    MODE_INSTRUCTIONS,
    detect_mode,
    build_instructions,
    build_image_prompt,
)
from .image_provider import (
    DEFAULT_IMAGE_API_KEY,
    ImageError,
    configured,
    generate_image,
    generate_with_user_key,
    get_configured_api_key,
    render_brand_cover_png,
)
from .web_images import (
    WebImageError,
    search_images,
    download_image,
)

__all__ = [
    "MODES",
    "MODE_LABELS",
    "CORE_TZ_RULES",
    "MODE_INSTRUCTIONS",
    "detect_mode",
    "build_instructions",
    "build_image_prompt",
    "DEFAULT_IMAGE_API_KEY",
    "ImageError",
    "configured",
    "generate_image",
    "generate_with_user_key",
    "get_configured_api_key",
    "render_brand_cover_png",
    "WebImageError",
    "search_images",
    "download_image",
]
