"""Automated Unicode Font Injector for RPG Maker (MV/MZ) and Unity games.

Ensures that translated texts with Latin Extended characters (e.g. Vietnamese)
render cleanly without square boxes (口口) or missing glyphs by safely injecting
Unicode fallback fonts (Segoe UI, Roboto, Arial) and preserving clean backups.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
from typing import Any

from atm.utils.logger import get_logger

logger = get_logger(__name__, "font_injector.log")

DEFAULT_FALLBACK_FONTS = [
    "Segoe UI",
    "Yu Gothic",
    "MS Gothic",
    "Microsoft YaHei",
    "Malgun Gothic",
    "Roboto",
    "Arial",
]


class FontInjector:
    """Manages non-destructive Unicode font injection and restoration."""

    BACKUP_SUFFIX = ".atm_font_backup"

    @classmethod
    def inject_rpgmaker(cls, game_dir: str | Path, fallback_fonts: list[str] | None = None) -> bool:
        """Inject Unicode fallback fonts into RPG Maker MV/MZ font configurations.
        
        Patches:
        1. fonts/gamefont.css (MV/MZ): prepends local fallback fonts to @font-face.
        2. data/System.json (MZ): ensures fallbackFonts contains Unicode fonts.
        """
        g_path = Path(game_dir)
        if not g_path.is_dir():
            return False

        fonts = fallback_fonts or DEFAULT_FALLBACK_FONTS
        injected_any = False

        # 1. RPG Maker MV / MZ CSS: fonts/gamefont.css or www/fonts/gamefont.css
        css_pattern = re.compile(
            r'(@font-face\s*\{[^}]*?font-family:\s*["\']?GameFont["\']?[^}]*?src:\s*)([^;]+)(;)',
            re.IGNORECASE | re.DOTALL,
        )

        for css_file in g_path.glob("**/fonts/gamefont.css"):
            if not css_file.is_file() or css_file.name.endswith(cls.BACKUP_SUFFIX):
                continue

            backup_file = css_file.parent / f"{css_file.name}{cls.BACKUP_SUFFIX}"
            try:
                content = css_file.read_text(encoding="utf-8-sig")

                # Avoid duplicate injection
                if any(f'local("{f}")' in content or f"local('{f}')" in content for f in fonts):
                    continue

                if not backup_file.exists() or backup_file.stat().st_size == 0:
                    shutil.copy2(css_file, backup_file)
                    logger.info("Backed up font CSS %s -> %s", css_file, backup_file)

                local_str = ", ".join(f'local("{f}")' for f in fonts) + ", "

                def _replace_src(match: re.Match[str]) -> str:
                    header, existing_src, terminator = match.groups()
                    return f"{header}{local_str}{existing_src}{terminator}"

                if css_pattern.search(content):
                    new_content = css_pattern.sub(_replace_src, content)
                else:
                    # Generic fallback: append GameFont definition with local fonts
                    append_block = (
                        f"\n/* [ATM_UNICODE_FONT_INJECT] */\n"
                        f"@font-face {{\n"
                        f"    font-family: GameFont;\n"
                        f"    src: {', '.join(f'local(\"{f}\")' for f in fonts)};\n"
                        f"}}\n"
                    )
                    new_content = content + append_block

                css_file.write_text(new_content, encoding="utf-8")
                logger.info("Successfully injected Unicode fallback fonts into %s", css_file)
                injected_any = True
            except Exception as exc:
                logger.warning("Failed to inject fonts into %s: %s", css_file, exc)

        # 2. RPG Maker MZ System.json (fallbackFonts)
        for sys_file in g_path.glob("**/data*/System.json"):
            if not sys_file.is_file() or sys_file.parent.name.endswith(("_backup", "-backup")):
                continue
            backup_file = sys_file.parent / f"{sys_file.name}{cls.BACKUP_SUFFIX}"
            try:
                data = json.loads(sys_file.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    continue

                advanced = data.get("advanced")
                if isinstance(advanced, dict):
                    cur_fallback = advanced.get("fallbackFonts", "")
                    if not any(f in cur_fallback for f in fonts):
                        if not backup_file.exists() or backup_file.stat().st_size == 0:
                            shutil.copy2(sys_file, backup_file)
                        new_fb = ", ".join(fonts) + (f", {cur_fallback}" if cur_fallback else "")
                        advanced["fallbackFonts"] = new_fb
                        sys_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
                        logger.info("Successfully injected fallbackFonts into %s", sys_file)
                        injected_any = True
            except Exception as exc:
                logger.warning("Failed to check MZ System.json for font fallback: %s", exc)

        return injected_any

    @classmethod
    def revert_rpgmaker(cls, game_dir: str | Path) -> bool:
        """Revert all injected font configurations to their vanilla backups."""
        g_path = Path(game_dir)
        if not g_path.is_dir():
            return False

        reverted_any = False

        # 1. Restore gamefont.css backups
        for backup_file in g_path.glob(f"**/fonts/*{cls.BACKUP_SUFFIX}"):
            if not backup_file.is_file():
                continue
            target_name = backup_file.name[: -len(cls.BACKUP_SUFFIX)]
            target_file = backup_file.parent / target_name
            try:
                shutil.copy2(backup_file, target_file)
                backup_file.unlink()
                logger.info("Reverted font file %s from backup %s", target_file, backup_file)
                reverted_any = True
            except Exception as exc:
                logger.warning("Failed to revert font backup %s: %s", backup_file, exc)

        # 2. Restore System.json backups
        for backup_file in g_path.glob(f"**/data*/*{cls.BACKUP_SUFFIX}"):
            if not backup_file.is_file():
                continue
            target_name = backup_file.name[: -len(cls.BACKUP_SUFFIX)]
            target_file = backup_file.parent / target_name
            try:
                shutil.copy2(backup_file, target_file)
                backup_file.unlink()
                logger.info("Reverted System.json %s from backup %s", target_file, backup_file)
                reverted_any = True
            except Exception as exc:
                logger.warning("Failed to revert System.json backup %s: %s", backup_file, exc)

        return reverted_any

    LANGUAGE_FALLBACK_FONTS: dict[str, str] = {
        "ja": "msgothic",      # MS Gothic (Standard Windows Japanese)
        "japanese": "msgothic",
        "zh": "msyh",          # Microsoft YaHei (Standard Windows Chinese Simplified)
        "zh-cn": "msyh",
        "zh-tw": "msjh",       # Microsoft JhengHei (Standard Windows Chinese Traditional)
        "chinese": "msyh",
        "ko": "malgun",        # Malgun Gothic (Standard Windows Korean)
        "korean": "malgun",
        "vi": "arial",         # Arial (Unicode Latin Extended)
        "vietnamese": "arial",
    }

    @classmethod
    def inject_unity_config(cls, cp: Any, to_lang: str) -> None:
        """Configure Unicode fallback fonts for Unity XUnity.AutoTranslator."""
        if not cp.has_section("Behaviour"):
            cp.add_section("Behaviour")

        lang_key = to_lang.lower().strip() if to_lang else "vi"
        font_name = cls.LANGUAGE_FALLBACK_FONTS.get(lang_key, "arial")

        cp.set("Behaviour", "FallbackFont", font_name)
        cp.set("Behaviour", "FallbackFontTextMeshPro", font_name)
