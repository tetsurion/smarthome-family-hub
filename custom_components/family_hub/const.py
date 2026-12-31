"""Константы Family Hub."""

from typing import Final

DOMAIN: Final = "family_hub"
VERSION: Final = "0.5.0"

DATA_DIR: Final = "family_hub"
DB_NAME: Final = "family_hub.db"
MEDIA_DIR: Final = "media"

APP_URL: Final = "/family/"
API_URL: Final = "/api/family_hub"

CONF_PHONES: Final = "phones"

ACTION_DONE: Final = "FAMILY_HUB_DONE_"
ACTION_SNOOZE: Final = "FAMILY_HUB_SNOOZE_"

MAX_IMAGE_BYTES: Final = 15 * 1024 * 1024
MAX_VIDEO_BYTES: Final = 50 * 1024 * 1024

LINK_SECONDS: Final = 10 * 60
LINK_FILES: Final = 40
