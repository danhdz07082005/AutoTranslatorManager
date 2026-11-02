import os
import threading
import pytest
from atm.config.schema import GameProfile, AppSettings
from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
from atm.storage.repositories.profile_repository import ProfileRepository
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.storage.repositories.job_repository import JobRepository, TranslationJob
from atm.core.jobs.manager import JobStatus
from atm.core.translation.cache_manager import TranslationCache
from atm.core.translation.translation_memory import TranslationMemory


class TestSQLiteGameLinesRepository:
    def test_crud_upsert_and_sibling_sync(self, tmp_path):
        db_path = str(tmp_path / "test_lines.db")
        repo = SQLiteGameLinesRepository(db_path)
        game_id = "game_test_1"

        # Insert two sibling rows with same original text in different categories
        repo.insert_or_ignore(game_id, "Hello", "Chào", category="dialogue")
        repo.insert_or_ignore(game_id, "Hello", "Chào", category="ui")
        repo.insert_or_ignore(game_id, "World", "Thế giới", category="dialogue")

        assert repo.count_by_game(game_id) == 3

        # Single update on one sibling must synchronize the other sibling
        listing = repo.list_by_game(game_id, page=1, limit=10)
        hello_items = [it for it in listing["items"] if it["original"] == "Hello"]
        assert len(hello_items) == 2

        first_id = hello_items[0]["id"]
        assert repo.update(first_id, game_id, "Xin chào", expected_version=1) is True
        # Stale version must fail with False (optimistic locking)
        assert repo.update(first_id, game_id, "Stale", expected_version=1) is False

        # Both siblings must now be "Xin chào" with version 2
        updated_list = repo.list_by_game(game_id, page=1, limit=10)
        for it in updated_list["items"]:
            if it["original"] == "Hello":
                assert it["translated"] == "Xin chào"
                assert it["version"] == 2

    def test_batch_update_conflicts_and_sibling_sync(self, tmp_path):
        db_path = str(tmp_path / "test_batch.db")
        repo = SQLiteGameLinesRepository(db_path)
        gid = "game_batch"

        repo.batch_insert(gid, [
            {"original": "Line A", "translated": "Dòng A", "category": "dialogue"},
            {"original": "Line A", "translated": "Dòng A", "category": "system"},
            {"original": "Line B", "translated": "Dòng B", "category": "dialogue"},
        ])

        items = repo.list_by_game(gid)["items"]
        line_a_dialogue = next(i for i in items if i["original"] == "Line A" and i["category"] == "dialogue")
        line_b = next(i for i in items if i["original"] == "Line B")

        res = repo.batch_update(gid, [
            (line_a_dialogue["id"], "Dòng A Mới", 1),
            (line_b["id"], "Conflict B", 99),          # Version mismatch
            (999999, "Missing ID", 1),                 # Non-existent ID
        ])
        assert len(res["saved"]) == 1
        assert len(res["conflicts"]) == 1
        assert len(res["errors"]) == 1

        # Verify sibling of Line A in 'system' category also synced
        all_map = repo.get_all_by_game(gid)
        assert all_map["Line A"] == "Dòng A Mới"

    def test_pagination_bounds_and_wildcard_escaping(self, tmp_path):
        db_path = str(tmp_path / "test_page.db")
        repo = SQLiteGameLinesRepository(db_path)
        gid = "game_page"

        repo.insert_or_ignore(gid, "100% Complete_Now", "Hoàn thành 100%", category="ui")
        repo.insert_or_ignore(gid, "1000 Coins", "1000 Xu", category="ui")

        # SQL LIKE wildcard '% ' and '_' must be escaped literally
        search_res = repo.list_by_game(gid, page=1, limit=10, query="100%")
        assert search_res["total"] == 1
        assert search_res["items"][0]["original"] == "100% Complete_Now"

        # Invalid/negative page and limit must be clamped safely to >= 1
        clamped_res = repo.list_by_game(gid, page=0, limit=-5)
        assert clamped_res["page"] >= 1
        assert clamped_res["limit"] >= 1
        assert len(clamped_res["items"]) >= 1

    def test_multithreaded_sqlite_concurrency(self, tmp_path):
        db_path = str(tmp_path / "stress.db")
        repo = SQLiteGameLinesRepository(db_path)
        gid = "stress_game"
        errors = []

        def writer(tid: int):
            try:
                for i in range(15):
                    repo.insert_or_ignore(gid, f"src_{tid}_{i}", f"dst_{tid}_{i}", category="dialogue")
            except Exception as e:
                errors.append(e)

        def reader():
            try:
                for _ in range(10):
                    repo.list_by_game(gid, page=1, limit=20)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(t,)) for t in range(15)] + [
            threading.Thread(target=reader) for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert repo.count_by_game(gid) == 15 * 15


class TestCacheMemoryAndJsonRepositories:
    def test_translation_cache_manual_priority_and_invalidation(self):
        cache = TranslationCache()
        cache.set("ja", "vi", "Hero", "Anh hùng", category="dialogue")
        assert cache.get("ja", "vi", "Hero", category="dialogue") == "Anh hùng"

        # Manual override takes highest priority across categories
        cache.set("ja", "vi", "Hero", "Dũng sĩ", category=TranslationCache.MANUAL_CATEGORY)
        assert cache.get("ja", "vi", "Hero", category="dialogue") == "Dũng sĩ"

        # Term invalidation removes matching entries
        deleted = cache.invalidate_by_term("ja", "vi", "Hero")
        assert deleted >= 1
        assert cache.get("ja", "vi", "Hero", category="dialogue") is None

    def test_translation_memory_remember_suggest_and_forget(self):
        tm = TranslationMemory()
        tm.remember("Open the door", "Mở cánh cửa ra", "en", "vi", category="dialogue")
        suggestions = tm.suggest("Open the door!", "en", "vi", category="dialogue", threshold=0.7)
        assert len(suggestions) >= 1
        assert suggestions[0].translated_text == "Mở cánh cửa ra"

        tm.forget("Open the door", category="dialogue")
        assert tm.suggest("Open the door", "en", "vi", category="dialogue", threshold=0.9) == []

    def test_profile_settings_and_job_zombie_recovery(self, tmp_path):
        p_repo = ProfileRepository()
        prof = GameProfile(game_name="MyRPG", exe_path="C:/RPG/Game.exe", engine="RPG Maker")
        p_repo.save(prof)
        loaded = p_repo.get_by_id(prof.id)
        assert loaded is not None and loaded.game_name == "MyRPG"

        s_repo = SettingsRepository()
        s = s_repo.load()
        s.dark_mode = False
        s_repo.save(s)
        assert s_repo.load().dark_mode is False

        j_repo = JobRepository(storage_dir=str(tmp_path / "jobs"))
        j_repo.save(TranslationJob(game_id=prof.id, status="running", progress=10, total=100))
        recovered = j_repo.recover_interrupted_jobs()
        assert recovered == 1
        job_after = j_repo.load(prof.id)
        assert job_after.status == JobStatus.INTERRUPTED
        assert job_after.code == "INTERRUPTED_BY_RESTART"
