import sqlite3
import time
import contextlib
import threading
from typing import Optional, List, Iterator, Dict, Any


from atm.utils.logger import get_logger

logger = get_logger(__name__, "launcher.log")

def _escape_like(text: str) -> str:
    """Escape các ký tự đặc biệt của LIKE trong SQLite với ESCAPE '\\'."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

class SQLiteTranslationCache:
    """Thread-safe SQLite repository for translation cache with WAL and busy_timeout."""
    
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.total_changes
            except (sqlite3.ProgrammingError, sqlite3.OperationalError):
                conn = None
        if conn is None:
            c = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False, isolation_level=None)
            c.execute("PRAGMA auto_vacuum=FULL;")
            c.execute("PRAGMA journal_mode=WAL;")
            c.execute("PRAGMA synchronous=NORMAL;")
            c.execute("PRAGMA busy_timeout=30000;")
            self._local.conn = c
        return self._local.conn

    @contextlib.contextmanager
    def transaction(self):
        conn = self._get_connection()
        began = False
        try:
            conn.execute("BEGIN IMMEDIATE;")
            began = True
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if began:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error as rb_err:
                    logger.debug("Rollback error suppressed: %s", rb_err)
            raise

    def _init_db(self):
        with self.transaction() as conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS cache (
                    source_lang TEXT NOT NULL,
                    target_lang TEXT NOT NULL,
                    category TEXT NOT NULL,
                    original TEXT NOT NULL,
                    translated TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    last_accessed_at REAL NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (source_lang, target_lang, category, original)
                )
            ''')
            # Thêm index cho last_accessed_at để dọn dẹp nhanh hơn
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cache_accessed ON cache(last_accessed_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cache_original ON cache(original)")

    def get(self, source_lang: str, target_lang: str, category: str, original: str, debounce_seconds: float = 300.0) -> Optional[str]:
        # Avoid explicit transaction block for SELECT to prevent SQLite from creating 
        # a new journal/lock for every single read operation in a tight loop.
        conn = self._get_connection()
        try:
            cursor = conn.execute("""
                SELECT translated, last_accessed_at, hit_count 
                FROM cache 
                WHERE source_lang = ? AND target_lang = ? AND category = ? AND original = ?
            """, (source_lang, target_lang, category, original))
            
            row = cursor.fetchone()
            if row:
                translated, last_accessed_at, hit_count = row
                now = time.time()
                # Chỉ cập nhật lại nếu thời gian truy cập vượt quá thời gian debounce
                if now - last_accessed_at > debounce_seconds:
                    # Update without locking the main thread with a transaction
                    try:
                        conn.execute("""
                            UPDATE cache SET last_accessed_at = ?, hit_count = ?
                            WHERE source_lang = ? AND target_lang = ? AND category = ? AND original = ?
                        """, (now, hit_count + 1, source_lang, target_lang, category, original))
                    except sqlite3.OperationalError as e:
                        logger.debug(f"Failed to update cache hit count (non-critical): {e}")
                        
                return translated
            return None
        except sqlite3.Error as e:
            logger.error(f"SQLite GET error: {e}")
            return None

    def set(self, source_lang: str, target_lang: str, category: str, original: str, translated: str):
        now = time.time()
        with self.transaction() as conn:
            conn.execute('''
                INSERT INTO cache (source_lang, target_lang, category, original, translated, created_at, last_accessed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_lang, target_lang, category, original) DO UPDATE SET 
                    translated = excluded.translated,
                    last_accessed_at = excluded.last_accessed_at
            ''', (source_lang, target_lang, category, original, translated, now, now))

    def set_batch(self, entries: List[tuple[str, str, str, str, str]]):
        """entries is a list of (source_lang, target_lang, category, original, translated)"""
        now = time.time()
        with self.transaction() as conn:
            conn.executemany('''
                INSERT INTO cache (source_lang, target_lang, category, original, translated, created_at, last_accessed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_lang, target_lang, category, original) DO UPDATE SET 
                    translated = excluded.translated,
                    last_accessed_at = excluded.last_accessed_at
            ''', [(sl, tl, cat, orig, trans, now, now) for sl, tl, cat, orig, trans in entries])

    def count(self) -> int:
        conn = self._get_connection()
        cursor = conn.execute("SELECT COUNT(*) FROM cache")
        return cursor.fetchone()[0]

    def prune_old_entries(self, days_old: int = 30, limit: int = 1000) -> int:
        cutoff_time = time.time() - (days_old * 24 * 3600)
        with self.transaction() as conn:
            cursor = conn.execute('''
                DELETE FROM cache
                WHERE rowid IN (
                    SELECT rowid FROM cache
                    WHERE last_accessed_at < ?
                    LIMIT ?
                )
            ''', (cutoff_time, limit))
            return cursor.rowcount

    def clear(self, keep_count: int = 0, clear_game_lines: bool = False):
        with self.transaction() as conn:
            if keep_count <= 0:
                conn.execute("DELETE FROM cache")
                if clear_game_lines:
                    table_exists = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='game_lines'"
                    ).fetchone()
                    if table_exists:
                        conn.execute("DELETE FROM game_lines")
            else:
                conn.execute('''
                    DELETE FROM cache
                    WHERE rowid NOT IN (
                        SELECT rowid FROM cache
                        ORDER BY last_accessed_at DESC
                        LIMIT ?
                    )
                ''', (keep_count,))
        
        # Close connection and run VACUUM + wal_checkpoint(TRUNCATE) on a dedicated connection
        if hasattr(self._local, "conn") and self._local.conn is not None:
            try:
                self._local.conn.close()
            except Exception:
                pass
            self._local.conn = None

        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        try:
            try:
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError as e:
                logger.warning(f"Non-critical cache maintenance warning (VACUUM/checkpoint): {e}")
        finally:
            conn.close()

    def run_integrity_check(self) -> bool:
        conn = self._get_connection()
        cursor = conn.execute("PRAGMA integrity_check;")
        result = cursor.fetchone()
        return bool(result and result[0] == "ok")

    def invalidate_by_term(self, source_lang: str, target_lang: str, term: str) -> int:
        """Xóa các bản dịch chứa term (từ vựng) bị thay đổi trong Glossary."""
        if not isinstance(term, str) or not term.strip():
            return 0
        pattern = f"%{_escape_like(term)}%"
        with self.transaction() as conn:
            cursor = conn.execute("""
                DELETE FROM cache
                WHERE source_lang = ? AND target_lang = ? AND original LIKE ? ESCAPE '\\'
            """, (source_lang, target_lang, pattern))
            return cursor.rowcount

    def batch_invalidate_by_terms(self, source_lang: str, target_lang: str, terms: list) -> int:
        """Batch-delete cache entries containing ANY of the given terms in a SINGLE transaction.
        
        Args:
            source_lang: The source language code (e.g. 'auto')
            target_lang: The target language code (e.g. 'vi')
            terms: List of string terms to invalidate
        Returns:
            Number of rows deleted
        """
        valid_terms = [t.strip() for t in terms if isinstance(t, str) and t.strip()]
        if not valid_terms:
            return 0
            
        total_deleted = 0
        CHUNK_SIZE = 500
        with self.transaction() as conn:
            for i in range(0, len(valid_terms), CHUNK_SIZE):
                chunk = valid_terms[i:i + CHUNK_SIZE]
                like_clauses = " OR ".join(["original LIKE ? ESCAPE '\\'" for _ in chunk])
                query = f"DELETE FROM cache WHERE source_lang = ? AND target_lang = ? AND ({like_clauses})"
                
                params = [source_lang, target_lang]
                params.extend([f"%{_escape_like(term)}%" for term in chunk])
                
                cursor = conn.execute(query, params)
                total_deleted += cursor.rowcount
        return total_deleted

    def batch_delete_exact(self, originals: list) -> int:
        """Delete exact cache entries based on a list of original strings."""
        if not originals:
            return 0
            
        total_deleted = 0
        CHUNK_SIZE = 500
        with self.transaction() as conn:
            for i in range(0, len(originals), CHUNK_SIZE):
                chunk = originals[i:i + CHUNK_SIZE]
                placeholders = ",".join(["?" for _ in chunk])
                query = f"DELETE FROM cache WHERE original IN ({placeholders})"
                cursor = conn.execute(query, chunk)
                total_deleted += cursor.rowcount
        return total_deleted

    def iter_all(self, chunk_size: int = 1000) -> Iterator[tuple[str, str, str, str, str]]:
        """Duyệt toàn bộ cache mà không giữ write transaction lock."""
        conn = self._get_connection()
        cursor = conn.execute("SELECT source_lang, target_lang, category, original, translated FROM cache")
        while True:
            rows = cursor.fetchmany(chunk_size)
            if not rows:
                break
            for row in rows:
                yield row

    def search(self, q: str, page: int = 1, limit: int = 50) -> Dict[str, Any]:
        """Tìm kiếm cache hỗ trợ phân trang và escape wildcard mà không giữ write transaction."""
        offset = (page - 1) * limit
        conn = self._get_connection()
        if q:
            q_like = f"%{_escape_like(q)}%"
            cursor = conn.execute('''
                SELECT COUNT(*) FROM cache 
                WHERE (original LIKE ? ESCAPE '\\') OR (translated LIKE ? ESCAPE '\\')
            ''', (q_like, q_like))
            total = cursor.fetchone()[0]
            
            cursor = conn.execute('''
                SELECT source_lang, target_lang, category, original, translated 
                FROM cache 
                WHERE (original LIKE ? ESCAPE '\\') OR (translated LIKE ? ESCAPE '\\')
                ORDER BY original, category, source_lang, target_lang
                LIMIT ? OFFSET ?
            ''', (q_like, q_like, limit, offset))
        else:
            cursor = conn.execute("SELECT COUNT(*) FROM cache")
            total = cursor.fetchone()[0]
            
            cursor = conn.execute('''
                SELECT source_lang, target_lang, category, original, translated 
                FROM cache 
                ORDER BY original, category, source_lang, target_lang
                LIMIT ? OFFSET ?
            ''', (limit, offset))
            
        items = []
        for row in cursor.fetchall():
            items.append({
                "source_lang": row[0],
                "target_lang": row[1],
                "category": row[2],
                "original": row[3],
                "translated": row[4]
            })
            
        return {
            "items": items,
            "total": total,
            "page": page,
            "limit": limit
        }
