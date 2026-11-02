from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from atm.config.schema import GameProfile
from atm.core.deployment.process_monitor import ProcessMonitor
from atm.core.translation.translators import RateLimitError
from atm.core.translation.cache_manager import TranslationCache
from atm.core.translation.classification import (
    StringClassification,
    TranslationEntry,
    category_for,
    classify,
    count_by_classification,
    make_entry,
    parse_note_field,
)
from atm.core.translation.pipeline import (
    TranslatableString as PipelineEntry,
    TranslationPipeline,
    _transfer_casing,
)
from atm.core.translation.translation_memory import TranslationMemory
from atm.core.translation.translators import DeepLTranslator, GoogleTranslator
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.utils.logger import get_logger

logger = get_logger(__name__, "launcher.log")


def _normalise_key(key: Any) -> str | None:
    return key.casefold() if isinstance(key, str) else None


def _event_code(node: dict[Any, Any]) -> int | None:
    for key, value in node.items():
        if _normalise_key(key) == "code" and isinstance(value, int):
            return value
    return None


def _overlay_key(source_file: str, path: tuple[Any, ...]) -> str:
    stem = Path(source_file).stem
    return ".".join(str(part) for part in (stem, *path))


def visit(
    node: Any,
    path: list[Any] | None = None,
    *,
    source_file: str = "",
    schema: object | None = None,
) -> Iterator[TranslationEntry]:
    """Recursively yield only schema-confirmed player-facing strings."""

    current_path = [] if path is None else path
    yield from _visit(node, current_path, source_file=source_file, schema=schema)


def _visit(
    node: Any,
    path: list[Any],
    *,
    source_file: str,
    schema: object | None,
    event_code: int | None = None,
    inside_event_parameters: bool = False,
    speaker: str | None = None,
    context_prev: list[str] | None = None,
) -> Iterator[TranslationEntry]:
    if isinstance(node, str):
        classification, write_policy = classify(
            node,
            path,
            source_file,
            schema,
            event_code=event_code,
            inside_event_parameters=inside_event_parameters,
        )
        if classification is StringClassification.TRANSLATABLE:
            entry_speaker = speaker if event_code == 401 else None
            entry_context = context_prev if event_code == 401 else None
            yield make_entry(
                node,
                source_file,
                path,
                classification,
                write_policy,
                speaker=entry_speaker,
                context_prev=entry_context,
            )
        elif classification is StringClassification.SPECIAL:
            yield from _visit_note_field(node, path, source_file)
        return

    if isinstance(node, list):
        # Senior Lazy detection: check if this list contains RPG Maker event command objects
        is_command_list = bool(node and isinstance(node[0], dict) and ("code" in node[0] or "Code" in node[0]))
        if is_command_list:
            curr_speaker: str | None = None
            dialogue_history: list[str] = []
            for index, item in enumerate(node):
                if isinstance(item, dict):
                    cmd_code = _event_code(item)
                    if cmd_code == 101:
                        # Event 101: Show Text setup. Parameters: [faceName, faceIndex, bg, pos, speakerName]
                        params = item.get("parameters") or item.get("Parameters") or []
                        if len(params) > 4 and isinstance(params[4], str) and params[4].strip():
                            curr_speaker = params[4].strip()
                        else:
                            curr_speaker = None
                    elif cmd_code not in (401, 101, 102, 103, 104, 105):
                        # Non-dialogue commands reset speaker to prevent leakage across distant events
                        curr_speaker = None
                        if cmd_code in (0, 201, 301):
                            dialogue_history.clear()

                for entry in _visit(
                    item,
                    path + [index],
                    source_file=source_file,
                    schema=schema,
                    event_code=event_code,
                    inside_event_parameters=inside_event_parameters,
                    speaker=curr_speaker,
                    context_prev=list(dialogue_history[-2:]) if dialogue_history else None,
                ):
                    yield entry
                    if (
                        entry.classification is StringClassification.TRANSLATABLE
                        and entry.category == "dialogue"
                        and (entry.speaker is not None or (len(entry.raw_path) >= 2 and entry.raw_path[-2:] == ("parameters", 0)))
                    ):
                        dialogue_history.append(entry.original_text)
                        if len(dialogue_history) > 6:
                            dialogue_history = dialogue_history[-6:]
            return

        for index, item in enumerate(node):
            yield from _visit(
                item,
                path + [index],
                source_file=source_file,
                schema=schema,
                event_code=event_code,
                inside_event_parameters=inside_event_parameters,
                speaker=speaker,
                context_prev=context_prev,
            )
        return

    if isinstance(node, dict):
        command_code = _event_code(node)
        for key, value in node.items():
            key_name = _normalise_key(key)
            is_parameters = key_name == "parameters"
            yield from _visit(
                value,
                path + [key],
                source_file=source_file,
                schema=schema,
                event_code=command_code if is_parameters else event_code,
                inside_event_parameters=is_parameters or inside_event_parameters,
                speaker=speaker,
                context_prev=context_prev,
            )


def _visit_note_field(
    text: str, path: list[Any], source_file: str
) -> Iterator[TranslationEntry]:
    for part in parse_note_field(text):
        if part.classification is not StringClassification.TRANSLATABLE:
            continue
        note_path = (*path, "__note_line__", part.line_index)
        yield TranslationEntry(
            original_text=part.text,
            source_file=source_file,
            path=_overlay_key(source_file, note_path),
            category=category_for(source_file, path),
            classification=StringClassification.TRANSLATABLE,
            raw_path=note_path,
        )


class RPGMakerTranslator:
    """Offline translation processor for RPG Maker MV/MZ."""

    OVERLAY_FILENAME = "translation_overlay.json"
    OVERLAY_PLUGIN_FILENAME = "ATM_Overlay.js"

    def __init__(
        self,
        settings=None,
        translator_factory: Callable[[GameProfile, object], object] | None = None,
        translation_memory: object | bool | None = None,
        cache: object | bool | None = None,
    ):
        self.settings = settings if settings is not None else SettingsRepository().load()
        self._translator_factory = translator_factory
        self._translation_memory = translation_memory
        self._cache = cache

    def visit(
        self,
        node: Any,
        path: list[Any] | None = None,
        *,
        source_file: str = "",
        schema: object | None = None,
    ) -> Iterator[TranslationEntry]:
        yield from visit(node, path, source_file=source_file, schema=schema)

    def _extract_texts_from_json(self, data: Any, source_file: str = "") -> list[str]:
        return [entry.text for entry in self.visit(data, source_file=source_file)]

    def _replace_texts_in_json(self, data: Any, translated_map: dict[str, str]) -> Any:
        """Compatibility helper for older tests; production writes an overlay."""

        for entry in self.visit(data, source_file="Map001.json"):
            translated = translated_map.get(entry.text)
            if translated is not None and "__note_line__" not in entry.raw_path:
                self._set_value_at_path(data, list(entry.raw_path), translated)
        return data

    @staticmethod
    def _set_value_at_path(data: Any, path: list[Any], value: Any) -> None:
        parent = data
        for segment in path[:-1]:
            parent = parent[segment]
        parent[path[-1]] = value

    def _get_translator(self, profile: GameProfile):
        if self._translator_factory is not None:
            return self._translator_factory(profile, self.settings)

        translator_id = getattr(profile, "translator", "google")
        from atm.core.translation import get_translator
        return get_translator(translator_id, self.settings, profile=profile)

    def _detect_all_data_dirs(self, game_dir: Path) -> list[Path]:
        """Detect all RPG Maker data* folders across root and www/ using lazy pattern matching."""
        dirs = [
            p for p in game_dir.glob("**/data*")
            if p.is_dir()
            and not p.name.endswith(("_backup", "-backup"))
            and any(p.glob("*.json"))
            and p.parent.resolve() in (game_dir.resolve(), (game_dir / "www").resolve())
        ]
        dirs.sort(key=lambda p: (0 if p.name.lower() == "data" else 1, p.name.lower()))
        return dirs

    def _resolve_active_data_dir(
        self, game_dir: Path, profile: GameProfile | None = None
    ) -> tuple[Path, Path] | None:
        """Resolve active data folder and its backup directory based on game locale/config."""
        all_dirs = self._detect_all_data_dirs(game_dir)
        if not all_dirs:
            return None

        # 1. Read locale code from config files (lng.txt, lang.txt, locale.txt) or profile
        code = None
        for cfg in game_dir.glob("**/l*.txt"):
            if cfg.name.lower() in ("lng.txt", "lang.txt", "language.txt", "locale.txt"):
                try:
                    c = cfg.read_text(encoding="utf-8-sig").strip().lower()
                    if c:
                        code = c
                        break
                except Exception:
                    pass

        if not code and profile and getattr(profile, "input_lang", "auto") not in ("auto", None):
            code = str(profile.input_lang).strip().lower()

        # 2. Match data*{code}* dynamically (e.g. 'en' -> 'data_en', 'vi' -> 'data_vi', 'ja'/'jp' -> 'data')
        if code:
            for d in all_dirs:
                name = d.name.lower()
                if code in name or (code in ("ja", "jp", "japanese") and name == "data"):
                    return d, d.parent / f"{d.name}_backup"

        # 3. Default fallback: 'data' folder or first available
        for d in all_dirs:
            if d.name.lower() == "data":
                return d, d.parent / f"{d.name}_backup"

        first = all_dirs[0]
        return first, first.parent / f"{first.name}_backup"

    def _find_data_dirs(self, game_dir: Path, profile: GameProfile | None = None) -> tuple[Path, Path] | None:
        return self._resolve_active_data_dir(game_dir, profile)

    def _iter_json_files(self, backup_dir: Path) -> Iterator[Path]:
        yield from sorted(
            (path for path in backup_dir.rglob("*.json") if path.name != self.OVERLAY_FILENAME),
            key=lambda path: str(path).casefold(),
        )

    def translate_game(
        self,
        profile: GameProfile,
        progress_callback: Callable[[int, int, str, dict | None], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> bool:
        game_dir = Path(profile.exe_path).expanduser().parent
        dirs = self._find_data_dirs(game_dir, profile=profile)
        if dirs is None:
            logger.error("Cannot find RPG Maker data folder in %s", game_dir)
            return False

        data_dir, backup_dir = dirs
        if not backup_dir.exists():
            logger.info("Creating backup for RPG Maker data...")
            shutil.copytree(data_dir, backup_dir)

        if progress_callback:
            progress_callback(0, 100, "translation.preparing", {"engine": "RPG Maker"})

        extracted_entries: list[TranslationEntry] = []
        overlay_entries: dict[str, dict[str, str]] = {}
        parsed_files: dict[Path, Any] = {}
        
        for source_file in self._iter_json_files(backup_dir):
            if is_cancelled and is_cancelled():
                return False
            try:
                with source_file.open("r", encoding="utf-8-sig") as file:
                    data = json.load(file)
                    parsed_files[source_file] = data
            except Exception as error:
                logger.error("Error scanning %s: %s", source_file, error)
                continue
            relative_file = str(source_file.relative_to(backup_dir)).replace(os.sep, "/")
            extracted_entries.extend(self.visit(data, source_file=relative_file))

        logger.info("RPG Maker classification report: %s", count_by_classification(extracted_entries))
        if not extracted_entries:
            if progress_callback:
                progress_callback(100, 100, "translation.no_strings", {})
            return True

        translator = self._get_translator(profile)
        pipeline_entries = [
            PipelineEntry(
                text=entry.original_text,
                path=(entry.path,),
                category=entry.category,
                metadata={
                    "classification": entry.classification.value,
                    "speaker": entry.speaker,
                    "context_prev": entry.context_prev,
                },
            )
            for entry in extracted_entries
        ]

        translated_by_path: dict[str, str] = {}
        pipeline = TranslationPipeline(
            translator,
            cache=(
                None
                if self._cache is False
                else self._cache or getattr(translator, "cache", None) or TranslationCache()
            ),
            glossary=getattr(profile, "glossary", {}) or {},
            translation_memory=(
                None
                if self._translation_memory is False
                else self._translation_memory or TranslationMemory()
            ),
        )
        result = pipeline.run(
            pipeline_entries,
            source_lang=getattr(profile, "input_lang", None),
            target_lang=getattr(profile, "output_lang", None),
            writer=lambda entry, text: translated_by_path.__setitem__(str(entry.path[0]), text),
            is_cancelled=is_cancelled,
            progress_callback=progress_callback,
        )

        rate_limited_error = None
        if getattr(result, "rate_limited", False):
            rate_limited_error = RateLimitError("Pipeline rate limited during RPG Maker translation")
            logger.warning("Rate limit hit during RPG Maker translation. Writing partial results...")

        is_aborted = is_cancelled and is_cancelled()
        if is_aborted:
            logger.info("Translation cancelled by user. Writing partial progress to Workspace...")

        write_back_files: set[Path] = set()

        glossary_dict = getattr(profile, "glossary", {}) or {}
        for src_key, tgt_val in glossary_dict.items():
            if isinstance(src_key, str) and src_key and tgt_val:
                fake_path = f"__glossary__.{src_key}"
                overlay_entries[fake_path] = {
                    "source_file": "glossary",
                    "path": fake_path,
                    "category": "glossary",
                    "classification": "translatable",
                    "original": src_key,
                    "translation": str(tgt_val),
                }

        for entry in extracted_entries:
            translated = translated_by_path.get(entry.path)
            if not translated:
                continue

            if getattr(entry, "write_policy", None) == "write_back" or getattr(getattr(entry, "write_policy", None), "name", None) == "WRITE_BACK":
                source_file = backup_dir / entry.source_file
                if source_file in parsed_files:
                    self._set_value_at_path(parsed_files[source_file], list(entry.raw_path), translated)
                    write_back_files.add(source_file)
            else:
                overlay_entries[entry.path] = {
                    "source_file": entry.source_file,
                    "path": entry.path,
                    "category": entry.category,
                    "classification": entry.classification.value if hasattr(entry.classification, "value") else str(entry.classification),
                    "original": entry.original_text,
                    "translation": translated,
                }

        # Post-flight Guard: If user opened the game while translation was running,
        # safely wait for the process to close before writing files to prevent Windows file locks.
        if ProcessMonitor.is_game_running(profile.exe_path):
            logger.info("RPG Maker game is currently running. Waiting for process to close before write-back...")
            if progress_callback:
                progress_callback(100, 100, "translation.waiting_for_game_close", {"game": profile.game_name})
            while ProcessMonitor.is_game_running(profile.exe_path):
                if is_cancelled and is_cancelled():
                    logger.info("Translation cancelled while waiting for game to close.")
                    return False
                time.sleep(1.0)

        for source_file in write_back_files:
            relative = source_file.relative_to(backup_dir)
            dest_file = data_dir / relative
            tmp_path = dest_file.with_suffix(dest_file.suffix + ".tmp")
            tmp_path.write_text(
                json.dumps(parsed_files[source_file], ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp_path, dest_file)

        if self._translation_memory:
            try:
                tm_entries = self._translation_memory.entries()
                output_lang = getattr(profile, "output_lang", None)
                if not output_lang:
                    raise ValueError("output_lang must be provided")
                for idx, tm in enumerate(tm_entries):
                    if tm.target_lang == output_lang:
                        fake_path = f"__tm_{idx}"
                        overlay_entries[fake_path] = {
                            "source_file": "tm",
                            "path": fake_path,
                            "category": "ui",
                            "classification": "translatable",
                            "original": tm.source_text,
                            "translation": tm.translated_text,
                        }
            except Exception as e:
                logger.error(f"Failed to inject TM into overlay: {e}")

        self._deploy_overlay(game_dir, data_dir, overlay_entries)
        self._install_overlay_plugin(game_dir, data_dir)

        # Push translated lines to SQLiteGameLinesRepository for the Workspace Editor
        try:
            from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
            from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
            repo = SQLiteGameLinesRepository(os.path.join(TRANSLATIONS_DIR, "translation_cache.db"))
            
            db_items = []
            for entry in extracted_entries:
                translated = translated_by_path.get(entry.path)
                if translated:
                    db_items.append({
                        "original": entry.original_text,
                        "translated": translated,
                        "category": entry.category,
                        "source_file": entry.source_file,
                        "source_path": entry.path
                    })
                    
            if db_items:
                game_id = getattr(profile, "id", None) or "default_game"
                repo.batch_insert(game_id, db_items)
                logger.info(f"Pushed {len(db_items)} translated lines to Game DB.")
        except Exception as e:
            logger.error(f"Failed to push translated lines to Game DB: {e}")

        message = (
            f"Finished RPG Maker (or paused): {len(write_back_files)} files written back, {len(overlay_entries)} entries in overlay / "
            f"{len(extracted_entries)} total entries, unique={result.stats.unique}, "
            f"rejected={result.stats.validation_rejected}."
        )
        logger.info(message)
        if progress_callback:
            progress_callback(100, 100, "translation.success" if not rate_limited_error else "translation.rate_limited", {"updated": len(write_back_files), "total": len(extracted_entries)})
            
        if rate_limited_error:
            raise rate_limited_error
            
        if is_aborted:
            return False
            
        return True

    def sync_workspace(self, profile: GameProfile) -> dict:
        """Fast offline synchronization: applies Editor edits and Glossary to game files without calling translation APIs."""
        game_dir = Path(profile.exe_path).expanduser().parent
        dirs = self._find_data_dirs(game_dir, profile=profile)
        if dirs is None:
            logger.error("Cannot find RPG Maker data folder in %s", game_dir)
            return {"status": "error", "error": "Cannot find RPG Maker data folder"}

        data_dir, backup_dir = dirs
        if not backup_dir.exists():
            shutil.copytree(data_dir, backup_dir)

        # 1. Load glossary and build lookup dicts
        glossary_dict = getattr(profile, "glossary", {}) or {}
        lower_glossary = {k.lower(): v for k, v in glossary_dict.items() if isinstance(k, str) and isinstance(v, str)}

        # 2. Load game_lines from SQLite repository (after applying latest glossary overrides)
        from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
        repo = SQLiteGameLinesRepository(os.path.join(TRANSLATIONS_DIR, "translation_cache.db"))
        if glossary_dict:
            repo.apply_glossary_overrides(profile.id, glossary_dict)
        db_lines = repo.get_all_by_game(profile.id)

        # 3. Load cache as fallback
        cache = self._cache or TranslationCache()
        source_lang = getattr(profile, "input_lang", "auto") or "auto"
        target_lang = getattr(profile, "output_lang", "vi") or "vi"

        extracted_entries: list[TranslationEntry] = []
        overlay_entries: dict[str, dict[str, str]] = {}
        parsed_files: dict[Path, Any] = {}

        for source_file in self._iter_json_files(backup_dir):
            try:
                with source_file.open("r", encoding="utf-8-sig") as file:
                    data = json.load(file)
                    parsed_files[source_file] = data
            except Exception as error:
                logger.error("Error reading %s: %s", source_file, error)
                continue
            relative_file = str(source_file.relative_to(backup_dir)).replace(os.sep, "/")
            extracted_entries.extend(self.visit(data, source_file=relative_file))

        def resolve_text(orig: str) -> str | None:
            # Check glossary exact
            if orig in glossary_dict:
                return str(glossary_dict[orig])
            # Check glossary case-insensitive
            if orig.lower() in lower_glossary:
                return _transfer_casing(orig, str(lower_glossary[orig.lower()]))
            # Check quote-normalized glossary (e.g. '"Virgin"' vs 'Virgin')
            t = orig.strip()
            if (t.startswith('"') and t.endswith('"') and len(t) >= 2) or (t.startswith("'") and t.endswith("'") and len(t) >= 2):
                quote = t[0]
                inner = t[1:-1]
                if inner in glossary_dict:
                    return f"{quote}{glossary_dict[inner]}{quote}"
                if inner.lower() in lower_glossary:
                    val = _transfer_casing(inner, str(lower_glossary[inner.lower()]))
                    return f"{quote}{val}{quote}"

            # Check Editor db_lines
            if orig in db_lines and db_lines[orig]:
                return db_lines[orig]
            # Check quote-normalized db_lines
            if (t.startswith('"') and t.endswith('"') and len(t) >= 2) or (t.startswith("'") and t.endswith("'") and len(t) >= 2):
                quote = t[0]
                inner = t[1:-1]
                if inner in db_lines and db_lines[inner]:
                    return f"{quote}{db_lines[inner]}{quote}"

            # Check cache
            cached = cache.get(source_lang, target_lang, orig)
            if cached:
                return cached
            return None

        write_back_files: set[Path] = set()

        # Add glossary terms to overlay
        for src_key, tgt_val in glossary_dict.items():
            if isinstance(src_key, str) and src_key and tgt_val:
                fake_path = f"__glossary__.{src_key}"
                overlay_entries[fake_path] = {
                    "source_file": "glossary",
                    "path": fake_path,
                    "category": "glossary",
                    "classification": "translatable",
                    "original": src_key,
                    "translation": str(tgt_val),
                }

        applied_count = 0
        for entry in extracted_entries:
            translated = resolve_text(entry.original_text)
            if not translated:
                continue
            applied_count += 1

            if getattr(entry, "write_policy", None) == "write_back" or getattr(getattr(entry, "write_policy", None), "name", None) == "WRITE_BACK":
                source_file = backup_dir / entry.source_file
                if source_file in parsed_files:
                    self._set_value_at_path(parsed_files[source_file], list(entry.raw_path), translated)
                    write_back_files.add(source_file)
            else:
                overlay_entries[entry.path] = {
                    "source_file": entry.source_file,
                    "path": entry.path,
                    "category": entry.category,
                    "classification": entry.classification.value if hasattr(entry.classification, "value") else str(entry.classification),
                    "original": entry.original_text,
                    "translation": translated,
                }

        for source_file in write_back_files:
            relative = source_file.relative_to(backup_dir)
            dest_file = data_dir / relative
            tmp_path = dest_file.with_suffix(dest_file.suffix + ".tmp")
            tmp_path.write_text(
                json.dumps(parsed_files[source_file], ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp_path, dest_file)

        self._deploy_overlay(game_dir, data_dir, overlay_entries)
        self._install_overlay_plugin(game_dir, data_dir)

        logger.info(f"[RPG Maker Fast Sync] Synced {applied_count} strings, {len(write_back_files)} files written, {len(overlay_entries)} overlay entries.")
        return {
            "status": "success",
            "applied_count": applied_count,
            "write_back_files": len(write_back_files),
            "overlay_entries": len(overlay_entries),
        }

    def _deploy_overlay(
        self, game_dir: Path, active_data_dir: Path, overlay_entries: dict[str, dict[str, str]]
    ) -> None:
        target_file = active_data_dir / self.OVERLAY_FILENAME
        self._atomic_write_overlay(target_file, overlay_entries)

        # Mirror overlay to all detected data folders in the game to avoid 404 under any locale
        for other_dir in self._detect_all_data_dirs(game_dir):
            if other_dir.resolve() != active_data_dir.resolve():
                try:
                    dest_file = other_dir / self.OVERLAY_FILENAME
                    shutil.copy2(target_file, dest_file)
                    logger.info("Mirrored overlay to %s", other_dir)
                except Exception as e:
                    logger.warning("Could not mirror overlay to %s: %s", other_dir, e)

    def _atomic_write_overlay(
        self, overlay_path: Path, entries: dict[str, dict[str, str]]
    ) -> None:
        payload = {
            "schema_version": 1,
            "entries": entries,
        }
        tmp_path = overlay_path.with_suffix(overlay_path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        json.loads(tmp_path.read_text(encoding="utf-8"))
        os.replace(tmp_path, overlay_path)

    def _install_overlay_plugin(self, game_dir: Path, data_dir: Path) -> None:
        # 1. Also write the physical ATM_Overlay.js file for standard environments and unit test contracts
        plugins_dir = data_dir.parent / "js" / "plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        try:
            overlay_file = plugins_dir / "ATM_Overlay.js"
            overlay_code = self._overlay_plugin_source(data_dir)
            overlay_file.write_text(overlay_code, encoding="utf-8-sig")
        except Exception as e:
            logger.warning(f"Could not write ATM_Overlay.js: {e}")

        # 2. Append or update the overlay code directly in plugins.js so that environments like Chrome Extension
        # web servers or strict NW.js sandboxes don't fail with 404 or file-indexing errors.
        plugins_js_path = data_dir.parent / "js" / "plugins.js"
        if plugins_js_path.exists():
            backup_js = plugins_js_path.parent / f"{plugins_js_path.name}.atm_backup"
            if not backup_js.exists() or backup_js.stat().st_size == 0:
                try:
                    shutil.copy2(plugins_js_path, backup_js)
                    logger.info("Backed up plugins.js to %s", backup_js)
                except Exception as bke:
                    logger.warning("Could not backup plugins.js: %s", bke)
            try:
                content = plugins_js_path.read_text(encoding="utf-8-sig")
                marker = "/*:\n * @plugindesc AutoTranslatorManager display overlay"
                if marker in content:
                    base_content = content.split(marker)[0].rstrip()
                else:
                    base_content = content.rstrip()
                overlay_code = self._overlay_plugin_source(data_dir)
                new_content = base_content + "\n\n" + overlay_code
                plugins_js_path.write_text(new_content, encoding="utf-8-sig")
                logger.info("Installed/updated ATM_Overlay directly into plugins.js.")
            except Exception as e:
                logger.error(f"Failed to patch plugins.js: {e}")

    def _overlay_plugin_source(self, data_dir: Path) -> str:
        return f"""/*:
 * @plugindesc AutoTranslatorManager display overlay. Keeps RPG Maker data values unchanged.
 * @author ATM
 *
 * @help
 * Loads {self.OVERLAY_FILENAME} and swaps text in memory and during draw routines.
 * Original database strings on disk remain intact for script logic.
 */
(function() {{
  "use strict";

  // Register overlay database file
  DataManager._databaseFiles.push({{ name: '$dataATMOverlay', src: '{self.OVERLAY_FILENAME}' }});

  // Safe loading guard: hook DataManager.loadDataFile so $dataATMOverlay never crashes boot
  var _DataManager_loadDataFile = DataManager.loadDataFile;
  DataManager.loadDataFile = function(name, src) {{
      if (name === '$dataATMOverlay') {{
          var mode = (typeof LngMode !== 'undefined' && LngMode) ? String(LngMode).trim() : '';
          var candidateUrls = (mode ? ['data_' + mode + '/' + src] : []).concat(['data/' + src, src]);
          var tryLoad = function(idx) {{
              if (idx >= candidateUrls.length) {{
                  console.warn('[ATM] Overlay file not found; continuing with empty overlay.');
                  window[name] = {{ schema_version: 1, entries: {{}} }};
                  if (typeof DataManager.onLoad === 'function') {{
                      DataManager.onLoad(window[name]);
                  }}
                  return;
              }}
              var curUrl = candidateUrls[idx];
              var req = new XMLHttpRequest();
              req.open('GET', curUrl);
              req.overrideMimeType('application/json');
              req.onload = function() {{
                  if (req.status < 400 && req.responseText) {{
                      try {{
                          window[name] = JSON.parse(req.responseText);
                          if (typeof DataManager.onLoad === 'function') {{
                              DataManager.onLoad(window[name]);
                          }}
                          return;
                      }} catch (err) {{
                          console.warn('[ATM] Parse error loading overlay from ' + curUrl + ':', err);
                      }}
                  }}
                  tryLoad(idx + 1);
              }};
              req.onerror = function() {{
                  tryLoad(idx + 1);
              }};
              req.send();
          }};
          window[name] = null;
          tryLoad(0);
          return;
      }}
      return _DataManager_loadDataFile.apply(this, arguments);
  }};

  var ATMOverlay = window.ATMOverlay = window.ATMOverlay || {{}};
  ATMOverlay.byOriginal = {{}};
  ATMOverlay.byLower = {{}};
  ATMOverlay.patched = false;

  var _Scene_Boot_isReady = Scene_Boot.prototype.isReady;
  Scene_Boot.prototype.isReady = function() {{
      var ready = _Scene_Boot_isReady.call(this);
      if (ready && !ATMOverlay.patched && window.$dataATMOverlay) {{
          ATMOverlay.buildIndexes(window.$dataATMOverlay.entries);
          ATMOverlay.patchDataObjects();
          ATMOverlay.patched = true;
      }}
      return ready;
  }};

  var _DataManager_onLoad = DataManager.onLoad;
  DataManager.onLoad = function(object) {{
      _DataManager_onLoad.call(this, object);
      if (object === window.$dataATMOverlay && object.entries) {{
          ATMOverlay.buildIndexes(object.entries);
          ATMOverlay.patchDataObjects();
      }}
  }};

  ATMOverlay.buildIndexes = function(entries) {{
      if (!entries) return;
      Object.keys(entries).forEach(function(key) {{
          var item = entries[key];
          if (item && item.original && item.translation) {{
              ATMOverlay.byOriginal[item.original] = item.translation;
              ATMOverlay.byLower[item.original.toLowerCase()] = item.translation;
          }}
      }});
  }};

  var translateText = ATMOverlay.translateText = function(text) {{
      if (typeof text !== 'string') return text;
      if (Object.prototype.hasOwnProperty.call(ATMOverlay.byOriginal, text)) {{
          return ATMOverlay.byOriginal[text];
      }}
      var lowerText = text.toLowerCase();
      if (Object.prototype.hasOwnProperty.call(ATMOverlay.byLower, lowerText)) {{
          return ATMOverlay.byLower[lowerText];
      }}
      return text;
  }};

  ATMOverlay.patchDataObjects = function() {{
      // 1. Vá trực tiếp $dataSystem trong RAM để mọi menu/UI và plugin bên thứ ba nhận bản dịch
      if (window.$dataSystem) {{
          var sys = window.$dataSystem;
          if (sys.gameTitle) sys.gameTitle = translateText(sys.gameTitle);
          if (sys.currencyUnit) sys.currencyUnit = translateText(sys.currencyUnit);

          if (sys.terms) {{
              ['basic', 'params', 'messages'].forEach(function(group) {{
                  if (sys.terms[group]) {{
                      if (Array.isArray(sys.terms[group])) {{
                          for (var i = 0; i < sys.terms[group].length; i++) {{
                              if (sys.terms[group][i]) sys.terms[group][i] = translateText(sys.terms[group][i]);
                          }}
                      }} else if (typeof sys.terms[group] === 'object') {{
                          Object.keys(sys.terms[group]).forEach(function(k) {{
                              if (sys.terms[group][k]) sys.terms[group][k] = translateText(sys.terms[group][k]);
                          }});
                      }}
                  }}
              }});
          }}

          ['elements', 'skillTypes', 'weaponTypes', 'armorTypes', 'equipTypes'].forEach(function(prop) {{
              if (Array.isArray(sys[prop])) {{
                  for (var i = 0; i < sys[prop].length; i++) {{
                      if (sys[prop][i]) sys[prop][i] = translateText(sys[prop][i]);
                  }}
              }}
          }});
      }}

      // 2. Vá $dataMapInfos trong RAM
      if (window.$dataMapInfos && Array.isArray(window.$dataMapInfos)) {{
          for (var j = 0; j < window.$dataMapInfos.length; j++) {{
              var mapInfo = window.$dataMapInfos[j];
              if (mapInfo && mapInfo.name) {{
                  mapInfo.name = translateText(mapInfo.name);
              }}
          }}
      }}
  }};

  var drawText = Window_Base.prototype.drawText;
  Window_Base.prototype.drawText = function(text, x, y, maxWidth, align) {{
      return drawText.call(this, translateText(text), x, y, maxWidth, align);
  }};

  var drawTextEx = Window_Base.prototype.drawTextEx;
  Window_Base.prototype.drawTextEx = function(text, x, y) {{
      return drawTextEx.call(this, translateText(text), x, y);
  }};

  var bitmapDrawText = Bitmap.prototype.drawText;
  if (bitmapDrawText) {{
      Bitmap.prototype.drawText = function(text, x, y, maxWidth, lineHeight, align) {{
          return bitmapDrawText.call(this, translateText(text), x, y, maxWidth, lineHeight, align);
      }};
  }}

  var drawItemName = Window_Base.prototype.drawItemName;
  Window_Base.prototype.drawItemName = function(item, x, y, width) {{
      if (item && item.name) {{
          var clone = Object.create(item);
          clone.name = translateText(item.name);
          return drawItemName.call(this, clone, x, y, width);
      }}
      return drawItemName.call(this, item, x, y, width);
  }};
}})();
"""
