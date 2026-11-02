import json
import os
from typing import Dict, Any, List
from atm.utils.logger import get_logger

logger = get_logger(__name__, "launcher.log")

from atm.utils.paths import get_translations_dir

TRANSLATIONS_DIR = get_translations_dir()

class TranslationRepository:
    """Quản lý Lịch sử Dịch (TXT files) và Metadata."""
    
    def __init__(self) -> None:
        if not os.path.exists(TRANSLATIONS_DIR):
            os.makedirs(TRANSLATIONS_DIR, exist_ok=True)
            
    def get_game_translation_dir(self, game_name: str) -> str:
        safe_name = "".join(c for c in str(game_name or '') if c.isalnum() or c in (' ', '_')).strip().replace(' ', '_')
        if not safe_name or safe_name.replace('_', '') == '':
            import hashlib
            fallback_hash = hashlib.md5(str(game_name or '').encode('utf-8', errors='ignore')).hexdigest()[:8]
            safe_name = f"game_{fallback_hash}"
        game_dir = os.path.join(TRANSLATIONS_DIR, safe_name)
        if os.path.abspath(game_dir) == os.path.abspath(TRANSLATIONS_DIR):
            raise ValueError("Resolved game directory cannot be the root translations directory")
        if not os.path.exists(game_dir):
            os.makedirs(game_dir, exist_ok=True)
            os.makedirs(os.path.join(game_dir, "history"), exist_ok=True)
        return game_dir
