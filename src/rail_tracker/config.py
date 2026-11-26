from pathlib import Path
import os

DB_PATH = Path(os.getenv("RAIL_DB_PATH", "data/rail.db"))
API_TOKEN = os.getenv("RAIL_API_TOKEN", "")
YANDEX_KEY = os.getenv("YANDEX_API_KEY", "")
