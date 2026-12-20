from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import random
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SUBJECTS = ("vocab", "anatomy", "politics", "physiology")


def get_data_dir() -> Path:
    return Path(os.environ.get("MED_STUDY_DATA_DIR", "./data")).resolve()


def get_uploads_dir() -> Path:
    d = get_data_dir() / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_db_path() -> Path:
    d = get_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "study.db"


def get_config_path() -> Path:
    d = get_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "config.json"


def _hash_password(password: str, salt: str) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return dk.hex()


def load_or_init_config() -> dict[str, str]:
    cfg_path = get_config_path()
    if cfg_path.exists():
        with cfg_path.open("r", encoding="utf-8") as f:
            return json.load(f)

    default_pw = os.environ.get("APP_PASSWORD") or __import__("secrets").token_urlsafe(24)
    salt = secrets.token_hex(16)
    cfg = {
        "password_salt": salt,
        "password_hash": _hash_password(default_pw, salt),
        "session_secret": secrets.token_hex(32),
    }
    with cfg_path.open("w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return cfg


def verify_password(password: str) -> bool:
    cfg = load_or_init_config()
    expected = cfg["password_hash"]
    actual = _hash_password(password, cfg["password_salt"])
    return hmac.compare_digest(expected, actual)


def update_password(new_password: str) -> None:
    cfg = load_or_init_config()
    salt = secrets.token_hex(16)
    cfg["password_salt"] = salt
    cfg["password_hash"] = _hash_password(new_password, salt)
    cfg_path = get_config_path()
    with cfg_path.open("w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def get_ai_config() -> dict[str, str]:
    cfg = load_or_init_config()
    ai = cfg.get("ai") if isinstance(cfg.get("ai"), dict) else {}
    return {
        "base_url": str(ai.get("base_url") or "https://api.deepseek.com/v1"),
        "api_key": str(ai.get("api_key") or ""),
        "model": str(ai.get("model") or "deepseek-chat"),
    }


def save_ai_config(base_url: str, api_key: str, model: str) -> dict[str, str]:
    cfg = load_or_init_config()
    cur_ai = get_ai_config()
    new_ai = {
        "base_url": base_url.strip() or cur_ai["base_url"],
        "api_key": api_key.strip() if api_key.strip() else cur_ai["api_key"],
        "model": model.strip() or cur_ai["model"],
    }
    cfg["ai"] = new_ai
    with get_config_path().open("w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return new_ai


def normalize_word_key(text: str) -> str:
    s = str(text or "").replace("▲", "").strip()
    return " ".join(s.split()).lower()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    get_uploads_dir()
    load_or_init_config()
    conn = get_connection()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                card_type TEXT NOT NULL DEFAULT 'vocab',
                front TEXT NOT NULL,
                back TEXT NOT NULL DEFAULT '',
                extra_json TEXT NOT NULL DEFAULT '{}',
                tags TEXT NOT NULL DEFAULT '',
                ease_factor REAL NOT NULL DEFAULT 2.5,
                interval_days INTEGER NOT NULL DEFAULT 0,
                repetitions INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                stage INTEGER NOT NULL DEFAULT 0,
                last_interval_minutes INTEGER NOT NULL DEFAULT 0,
                due_at TEXT NOT NULL,
                last_reviewed_at TEXT,
                starred INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_cards_subject_due ON cards(subject, due_at);
            CREATE INDEX IF NOT EXISTS idx_cards_starred ON cards(subject, starred);

            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'user',
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS decks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_deck_plans (
                user_id INTEGER NOT NULL,
                deck_id INTEGER NOT NULL,
                target_days INTEGER NOT NULL DEFAULT 30,
                daily_new_limit INTEGER NOT NULL DEFAULT 20,
                plan_start_date TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, deck_id),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (deck_id) REFERENCES decks(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS user_card_progress (
                user_id INTEGER NOT NULL,
                card_id INTEGER NOT NULL,
                stage INTEGER NOT NULL DEFAULT 0,
                last_interval_minutes INTEGER NOT NULL DEFAULT 0,
                interval_days INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                due_at TEXT NOT NULL,
                last_reviewed_at TEXT,
                first_learned_date TEXT,
                starred INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, card_id),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_ucp_user_due ON user_card_progress(user_id, due_at);
            CREATE INDEX IF NOT EXISTS idx_ucp_user_starred ON user_card_progress(user_id, starred);

            CREATE TABLE IF NOT EXISTS user_vocab_pool (
                user_id INTEGER NOT NULL,
                word_key TEXT NOT NULL,
                display_word TEXT NOT NULL DEFAULT '',
                stage INTEGER NOT NULL DEFAULT 0,
                last_interval_minutes INTEGER NOT NULL DEFAULT 0,
                interval_days INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                due_at TEXT,
                last_reviewed_at TEXT,
                first_learned_date TEXT,
                starred INTEGER NOT NULL DEFAULT 0,
                is_known INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, word_key),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_uvp_user_due ON user_vocab_pool(user_id, is_known, stage, due_at);
            CREATE INDEX IF NOT EXISTS idx_uvp_user_known ON user_vocab_pool(user_id, is_known);

            CREATE TABLE IF NOT EXISTS review_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL DEFAULT 1,
                card_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                rating INTEGER NOT NULL,
                reviewed_at TEXT NOT NULL,
                FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_logs_reviewed_at ON review_logs(reviewed_at);

            CREATE TABLE IF NOT EXISTS daily_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                reading_date TEXT NOT NULL,
                title TEXT NOT NULL,
                words_json TEXT NOT NULL,
                english_text TEXT NOT NULL,
                chinese_text TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'builtin',
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_readings_user_date ON daily_readings(user_id, reading_date);

            CREATE TABLE IF NOT EXISTS user_neuro_profiles (
                user_id INTEGER NOT NULL,
                subject TEXT NOT NULL DEFAULT 'all',
                w_decay REAL NOT NULL DEFAULT 0.1542,
                stability_scale REAL NOT NULL DEFAULT 1.0,
                difficulty_bias REAL NOT NULL DEFAULT 0.0,
                rt_median_ms REAL NOT NULL DEFAULT 2800.0,
                rt_iqr_ms REAL NOT NULL DEFAULT 1400.0,
                fatigue_slope REAL NOT NULL DEFAULT 0.0,
                peak_hours_json TEXT NOT NULL DEFAULT '[]',
                calibrated_reviews INTEGER NOT NULL DEFAULT 0,
                calibration_stage TEXT NOT NULL DEFAULT 'cold',
                prior_log_loss REAL,
                personal_log_loss REAL,
                summary_text TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, subject),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )
        # Backward-compatible migration for existing databases
        cols = {row[1] for row in conn.execute("PRAGMA table_info(cards)").fetchall()}
        if "stage" not in cols:
            conn.execute("ALTER TABLE cards ADD COLUMN stage INTEGER NOT NULL DEFAULT 0")
        if "last_interval_minutes" not in cols:
            conn.execute("ALTER TABLE cards ADD COLUMN last_interval_minutes INTEGER NOT NULL DEFAULT 0")
        if "deck_id" not in cols:
            conn.execute("ALTER TABLE cards ADD COLUMN deck_id INTEGER")
        if "word_key" not in cols:
            conn.execute("ALTER TABLE cards ADD COLUMN word_key TEXT NOT NULL DEFAULT ''")
        if "sort_order" not in cols:
            conn.execute("ALTER TABLE cards ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_cards_deck_id ON cards(deck_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_cards_word_key ON cards(word_key);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_cards_deck_sort ON cards(deck_id, sort_order);")

        ucp_cols = {row[1] for row in conn.execute("PRAGMA table_info(user_card_progress)").fetchall()}
        if "first_learned_date" not in ucp_cols:
            conn.execute("ALTER TABLE user_card_progress ADD COLUMN first_learned_date TEXT")
        if "is_known" not in ucp_cols:
            conn.execute("ALTER TABLE user_card_progress ADD COLUMN is_known INTEGER NOT NULL DEFAULT 0")
        if "stability" not in ucp_cols:
            conn.execute("ALTER TABLE user_card_progress ADD COLUMN stability REAL NOT NULL DEFAULT 0.0")
        if "difficulty" not in ucp_cols:
            conn.execute("ALTER TABLE user_card_progress ADD COLUMN difficulty REAL NOT NULL DEFAULT 5.0")
        if "reps" not in ucp_cols:
            conn.execute("ALTER TABLE user_card_progress ADD COLUMN reps INTEGER NOT NULL DEFAULT 0")
        if "avg_rt_ms" not in ucp_cols:
            conn.execute("ALTER TABLE user_card_progress ADD COLUMN avg_rt_ms INTEGER NOT NULL DEFAULT 0")

        uvp_cols = {row[1] for row in conn.execute("PRAGMA table_info(user_vocab_pool)").fetchall()}
        if "stability" not in uvp_cols:
            conn.execute("ALTER TABLE user_vocab_pool ADD COLUMN stability REAL NOT NULL DEFAULT 0.0")
        if "difficulty" not in uvp_cols:
            conn.execute("ALTER TABLE user_vocab_pool ADD COLUMN difficulty REAL NOT NULL DEFAULT 5.0")
        if "reps" not in uvp_cols:
            conn.execute("ALTER TABLE user_vocab_pool ADD COLUMN reps INTEGER NOT NULL DEFAULT 0")
        if "avg_rt_ms" not in uvp_cols:
            conn.execute("ALTER TABLE user_vocab_pool ADD COLUMN avg_rt_ms INTEGER NOT NULL DEFAULT 0")

        log_cols = {row[1] for row in conn.execute("PRAGMA table_info(review_logs)").fetchall()}
        if "user_id" not in log_cols:
            conn.execute("ALTER TABLE review_logs ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
        if "response_time_ms" not in log_cols:
            conn.execute("ALTER TABLE review_logs ADD COLUMN response_time_ms INTEGER")
        if "retrievability_before" not in log_cols:
            conn.execute("ALTER TABLE review_logs ADD COLUMN retrievability_before REAL")
        if "stability_after" not in log_cols:
            conn.execute("ALTER TABLE review_logs ADD COLUMN stability_after REAL")
        if "stability_before" not in log_cols:
            conn.execute("ALTER TABLE review_logs ADD COLUMN stability_before REAL")
        if "elapsed_days" not in log_cols:
            conn.execute("ALTER TABLE review_logs ADD COLUMN elapsed_days REAL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_logs_user_reviewed_at ON review_logs(user_id, reviewed_at);")

        # Seed default accounts: admin (admin), demo (user)
        now_iso = datetime.now(timezone.utc).isoformat()
        default_pw = os.environ.get("APP_PASSWORD") or __import__("secrets").token_urlsafe(24)
        for uname, role in (("admin", "admin"), ("demo", "user")):
            exists = conn.execute("SELECT id FROM users WHERE username = ?", (uname,)).fetchone()
            if not exists:
                salt = secrets.token_hex(16)
                conn.execute(
                    """
                    INSERT INTO users (username, display_name, role, password_salt, password_hash, is_active, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (uname, uname, role, salt, _hash_password(default_pw, salt), now_iso),
                )

        # Ensure default starter decks exist (one per subject)
        default_deck_defs = (
            ("vocab", "示例词书 · 医学与考研核心", "系统内置示例单词书，可独立制定刷完天数计划"),
            ("anatomy", "解剖学示例模块", "系统与临床高频解剖考点"),
            ("politics", "政治示例模块", "马原/史纲/中特选择题模块"),
            ("physiology", "生理学示例模块", "核心机制与关键数值挖空"),
        )
        default_deck_ids: dict[str, int] = {}
        for subj, dname, ddesc in default_deck_defs:
            row = conn.execute("SELECT id FROM decks WHERE subject = ? ORDER BY id ASC LIMIT 1", (subj,)).fetchone()
            if not row:
                cur = conn.execute(
                    "INSERT INTO decks (subject, name, description, created_at) VALUES (?, ?, ?, ?)",
                    (subj, dname, ddesc, now_iso),
                )
                default_deck_ids[subj] = cur.lastrowid
            else:
                default_deck_ids[subj] = row["id"]

        count = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        if count == 0:
            seed_starter_cards(conn)

        # Backfill any cards without deck_id into their subject's default deck
        for subj, did in default_deck_ids.items():
            conn.execute(
                "UPDATE cards SET deck_id = ? WHERE subject = ? AND deck_id IS NULL",
                (did, subj),
            )

        # Backfill word_key for vocab cards
        vocab_no_key = conn.execute(
            "SELECT id, front FROM cards WHERE subject = 'vocab' AND (word_key IS NULL OR word_key = '')"
        ).fetchall()
        for vr in vocab_no_key:
            conn.execute("UPDATE cards SET word_key = ? WHERE id = ?", (normalize_word_key(vr["front"]), vr["id"]))

        # One-time migration: copy any existing card progress to the admin account if user_card_progress is empty
        ucp_count = conn.execute("SELECT COUNT(*) FROM user_card_progress").fetchone()[0]
        if ucp_count == 0:
            admin_row = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
            if admin_row:
                admin_id = admin_row["id"]
                today_cn = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                legacy_rows = conn.execute(
                    "SELECT id, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, starred FROM cards WHERE stage > 0 OR starred = 1"
                ).fetchall()
                for lr in legacy_rows:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO user_card_progress
                        (user_id, card_id, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, first_learned_date, starred, is_known)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                        """,
                        (
                            admin_id,
                            lr["id"],
                            lr["stage"],
                            lr["last_interval_minutes"],
                            lr["interval_days"],
                            lr["lapses"],
                            lr["due_at"],
                            lr["last_reviewed_at"],
                            today_cn if lr["stage"] > 0 else None,
                            lr["starred"],
                        ),
                    )

        # Sync any existing vocab progress from user_card_progress into user_vocab_pool
        uvp_count = conn.execute("SELECT COUNT(*) FROM user_vocab_pool").fetchone()[0]
        if uvp_count == 0:
            vocab_progs = conn.execute(
                """
                SELECT p.*, c.front, c.word_key
                FROM user_card_progress p
                JOIN cards c ON c.id = p.card_id
                WHERE c.subject = 'vocab' AND c.word_key != ''
                """
            ).fetchall()
            for vp in vocab_progs:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO user_vocab_pool
                    (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, first_learned_date, starred, is_known, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        vp["user_id"],
                        vp["word_key"],
                        vp["front"],
                        vp["stage"],
                        vp["last_interval_minutes"],
                        vp["interval_days"],
                        vp["lapses"],
                        vp["due_at"],
                        vp["last_reviewed_at"],
                        vp["first_learned_date"],
                        vp["starred"],
                        vp["is_known"] if "is_known" in vp.keys() else 0,
                        now_iso,
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def list_decks(subject: str | None = None) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        if subject and subject in SUBJECTS:
            rows = conn.execute(
                """
                SELECT d.*, COUNT(c.id) AS card_count
                FROM decks d
                LEFT JOIN cards c ON c.deck_id = d.id
                WHERE d.subject = ?
                GROUP BY d.id
                ORDER BY d.id ASC
                """,
                (subject,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT d.*, COUNT(c.id) AS card_count
                FROM decks d
                LEFT JOIN cards c ON c.deck_id = d.id
                GROUP BY d.id
                ORDER BY d.id ASC
                """
            ).fetchall()
        return [
            {
                "id": r["id"],
                "subject": r["subject"],
                "name": r["name"],
                "description": r["description"],
                "card_count": int(r["card_count"] or 0),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def create_deck(subject: str, name: str, description: str = "") -> dict[str, Any]:
    if subject not in SUBJECTS:
        raise ValueError("无效科目")
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("模块名称不能为空")
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO decks (subject, name, description, created_at) VALUES (?, ?, ?, ?)",
            (subject, clean_name, description.strip(), now_iso),
        )
        conn.commit()
        r = conn.execute("SELECT * FROM decks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {
            "id": r["id"],
            "subject": r["subject"],
            "name": r["name"],
            "description": r["description"],
            "card_count": 0,
            "created_at": r["created_at"],
        }
    finally:
        conn.close()


def delete_deck(deck_id: int) -> bool:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM cards WHERE deck_id = ?", (deck_id,))
        cur = conn.execute("DELETE FROM decks WHERE id = ?", (deck_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def shuffle_deck_cards(deck_id: int) -> int:
    conn = get_connection()
    try:
        rows = conn.execute("SELECT id FROM cards WHERE deck_id = ?", (deck_id,)).fetchall()
        ids = [r["id"] for r in rows]
        if not ids:
            return 0
        random.shuffle(ids)
        conn.executemany(
            "UPDATE cards SET sort_order = ? WHERE id = ?",
            [(idx + 1, cid) for idx, cid in enumerate(ids)],
        )
        conn.commit()
        return len(ids)
    finally:
        conn.close()


def get_default_deck_id(conn: sqlite3.Connection, subject: str) -> int:
    row = conn.execute("SELECT id FROM decks WHERE subject = ? ORDER BY id ASC LIMIT 1", (subject,)).fetchone()
    if row:
        return int(row["id"])
    now_iso = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "INSERT INTO decks (subject, name, description, created_at) VALUES (?, ?, '', ?)",
        (subject, f"{subject} 默认模块", now_iso),
    )
    return int(cur.lastrowid)


def get_or_default_plan(
    conn: sqlite3.Connection,
    user_id: int,
    deck_id: int,
    unlearned_count: int,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM user_deck_plans WHERE user_id = ? AND deck_id = ?",
        (user_id, deck_id),
    ).fetchone()
    today_cn = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    if row:
        daily = max(1, int(row["daily_new_limit"]))
        tdays = max(1, int(row["target_days"]))
        return {
            "target_days": tdays,
            "daily_new_limit": daily,
            "plan_start_date": row["plan_start_date"],
            "is_custom": True,
        }
    daily = 20 if unlearned_count >= 20 else max(5, unlearned_count) if unlearned_count > 0 else 20
    tdays = max(1, math.ceil(unlearned_count / daily)) if unlearned_count > 0 else 1
    return {
        "target_days": tdays,
        "daily_new_limit": daily,
        "plan_start_date": today_cn,
        "is_custom": False,
    }


def save_user_deck_plan(
    user_id: int,
    deck_id: int,
    target_days: int | None = None,
    daily_new_limit: int | None = None,
) -> dict[str, Any]:
    conn = get_connection()
    try:
        deck_row = conn.execute("SELECT subject FROM decks WHERE id = ?", (deck_id,)).fetchone()
        is_vocab = deck_row and deck_row["subject"] == "vocab"
        if is_vocab:
            unlearned = conn.execute(
                """
                SELECT COUNT(*) FROM cards c
                LEFT JOIN user_vocab_pool p ON p.word_key = c.word_key AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.stage, 0) = 0 AND COALESCE(p.is_known, 0) = 0
                """,
                (user_id, deck_id),
            ).fetchone()[0]
        else:
            unlearned = conn.execute(
                """
                SELECT COUNT(*) FROM cards c
                LEFT JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.stage, 0) = 0 AND COALESCE(p.is_known, 0) = 0
                """,
                (user_id, deck_id),
            ).fetchone()[0]
        unlearned = int(unlearned or 0)

        if target_days is not None and target_days >= 1:
            tdays = int(target_days)
            daily = max(1, math.ceil(unlearned / tdays)) if unlearned > 0 else 10
        elif daily_new_limit is not None and daily_new_limit >= 1:
            daily = int(daily_new_limit)
            tdays = max(1, math.ceil(unlearned / daily)) if unlearned > 0 else 1
        else:
            raise ValueError("请指定目标天数或每日新词量")

        today_cn = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        now_iso = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO user_deck_plans (user_id, deck_id, target_days, daily_new_limit, plan_start_date, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, deck_id) DO UPDATE SET
                target_days = excluded.target_days,
                daily_new_limit = excluded.daily_new_limit,
                updated_at = excluded.updated_at
            """,
            (user_id, deck_id, tdays, daily, today_cn, now_iso),
        )
        conn.commit()
        est_days = math.ceil(unlearned / daily) if unlearned > 0 else 0
        est_finish = (datetime.now(timezone(timedelta(hours=8))).date() + timedelta(days=max(0, est_days - 1))).isoformat()
        return {
            "target_days": tdays,
            "daily_new_limit": daily,
            "unlearned": unlearned,
            "est_days_remaining": est_days,
            "est_finish_date": est_finish,
        }
    finally:
        conn.close()


def _user_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
        "role": row["role"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
    }


def verify_user_credentials(username: str, password: str) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? AND is_active = 1",
            (username.strip(),),
        ).fetchone()
        if not row:
            return None
        actual = _hash_password(password, row["password_salt"])
        if not hmac.compare_digest(row["password_hash"], actual):
            return None
        return _user_to_dict(row)
    finally:
        conn.close()


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,)).fetchone()
        return _user_to_dict(row) if row else None
    finally:
        conn.close()


def create_user(username: str, password: str, display_name: str = "", role: str = "user") -> dict[str, Any]:
    uname = username.strip()
    if not uname:
        raise ValueError("用户名不能为空")
    role_val = "admin" if role == "admin" else "user"
    salt = secrets.token_hex(16)
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        exists = conn.execute("SELECT id FROM users WHERE username = ?", (uname,)).fetchone()
        if exists:
            raise ValueError("该账号已存在")
        cur = conn.execute(
            """
            INSERT INTO users (username, display_name, role, password_salt, password_hash, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (uname, display_name.strip() or uname, role_val, salt, _hash_password(password, salt), now_iso),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _user_to_dict(row)
    finally:
        conn.close()


def update_user_password(user_id: int, new_password: str) -> None:
    salt = secrets.token_hex(16)
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
            (salt, _hash_password(new_password, salt), user_id),
        )
        conn.commit()
    finally:
        conn.close()


def verify_user_password_by_id(user_id: int, password: str) -> bool:
    conn = get_connection()
    try:
        row = conn.execute("SELECT password_salt, password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return False
        actual = _hash_password(password, row["password_salt"])
        return hmac.compare_digest(row["password_hash"], actual)
    finally:
        conn.close()


def list_users_with_stats() -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT u.*,
                   (SELECT COUNT(*) FROM review_logs r WHERE r.user_id = u.id) AS total_reviews,
                   (SELECT COUNT(*) FROM user_card_progress p WHERE p.user_id = u.id AND p.stage > 0) AS learned_cards
            FROM users u
            ORDER BY u.id ASC
            """
        ).fetchall()
        result = []
        for r in rows:
            d = _user_to_dict(r)
            d["total_reviews"] = int(r["total_reviews"] or 0)
            d["learned_cards"] = int(r["learned_cards"] or 0)
            result.append(d)
        return result
    finally:
        conn.close()


def update_user_admin(
    user_id: int,
    display_name: str | None = None,
    is_active: bool | None = None,
    new_password: str | None = None,
) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        dname = display_name.strip() if display_name is not None and display_name.strip() else row["display_name"]
        active = int(is_active) if is_active is not None else row["is_active"]
        salt = row["password_salt"]
        pwhash = row["password_hash"]
        if new_password is not None and len(new_password) >= 4:
            salt = secrets.token_hex(16)
            pwhash = _hash_password(new_password, salt)
        conn.execute(
            "UPDATE users SET display_name = ?, is_active = ?, password_salt = ?, password_hash = ? WHERE id = ?",
            (dname, active, salt, pwhash, user_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _user_to_dict(updated)
    finally:
        conn.close()


def delete_user_admin(user_id: int) -> bool:
    conn = get_connection()
    try:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _starter_cards() -> list[dict[str, Any]]:
    return [
        # 1. 英语单词 (12条)
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "homeostasis",
            "back": "n. 体内平衡，稳态",
            "extra": {
                "phonetic": "/ˌhəʊmiəʊˈsteɪsɪs/",
                "pos": "n.",
                "example": "The hypothalamus plays a key role in maintaining homeostasis.",
                "example_cn": "下丘脑在维持体内稳态中起关键作用。",
                "mnemonic": "homeo(相同) + stasis(静止状态) → 保持相同稳定状态 → 稳态",
            },
            "tags": "生理高频,考研",
        },
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "susceptible",
            "back": "adj. 易受影响的；易患病的；敏感的",
            "extra": {
                "phonetic": "/səˈseptəbl/",
                "pos": "adj.",
                "example": "Older adults are more susceptible to respiratory infections.",
                "example_cn": "老年人更容易感染呼吸道疾病。",
                "mnemonic": "sus(在下面) + cept(拿/抓) + ible → 容易被抓住 → 易受感染的",
            },
            "tags": "高频,阅读",
        },
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "alleviate",
            "back": "v. 减轻，缓和（疼痛、症状）",
            "extra": {
                "phonetic": "/əˈliːvieɪt/",
                "pos": "v.",
                "example": "Analgesics are prescribed to alleviate acute postoperative pain.",
                "example_cn": "开具镇痛药是为了缓解术后急性疼痛。",
                "mnemonic": "al(加强) + levi(轻) + ate → 使变轻 → 减轻、缓解",
            },
            "tags": "医学高频,写作",
        },
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "chronic",
            "back": "adj. 慢性的；长期的",
            "extra": {
                "phonetic": "/ˈkrɒnɪk/",
                "pos": "adj.",
                "example": "Chronic inflammation can damage healthy tissues over time.",
                "example_cn": "慢性炎症会随时间推移损伤健康组织。",
                "mnemonic": "chron(时间) + ic → 拖了很长时间的 → 慢性的（反义：acute 急性的）",
            },
            "tags": "医学基础,高频",
        },
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "diagnostic",
            "back": "adj. 诊断的；特征性的",
            "extra": {
                "phonetic": "/ˌdaɪəɡˈnɒstɪk/",
                "pos": "adj.",
                "example": "Imaging provides essential diagnostic clues for clinicians.",
                "example_cn": "影像学为临床医生提供了关键的诊断线索。",
                "mnemonic": "dia(穿过) + gnos(知道) + tic → 看穿病情而知 → 诊断的",
            },
            "tags": "临床高频",
        },
        {
            "subject": "vocab",
            "category": "考研核心词汇",
            "card_type": "vocab",
            "front": "ambiguous",
            "back": "adj. 模棱两可的，含糊不清的",
            "extra": {
                "phonetic": "/æmˈbɪɡjuəs/",
                "pos": "adj.",
                "example": "The wording of the consent form should never be ambiguous.",
                "example_cn": "知情同意书的措辞绝不能模棱两可。",
                "mnemonic": "ambi(两边) + ag(走) → 两边都能走通 → 模棱两可",
            },
            "tags": "考研核心",
        },
        {
            "subject": "vocab",
            "category": "考研核心词汇",
            "card_type": "vocab",
            "front": "exacerbate",
            "back": "v. 使恶化，使加剧",
            "extra": {
                "phonetic": "/ɪɡˈzæsəbeɪt/",
                "pos": "v.",
                "example": "Lack of sleep can exacerbate anxiety and hypertension.",
                "example_cn": "睡眠不足会加剧焦虑和高血压。",
                "mnemonic": "ex(出) + acerb(酸/苦/尖锐) + ate → 变得更尖锐痛苦 → 加剧恶化",
            },
            "tags": "考研核心,写作",
        },
        {
            "subject": "vocab",
            "category": "考研核心词汇",
            "card_type": "vocab",
            "front": "ubiquitous",
            "back": "adj. 无处不在的，普遍存在的",
            "extra": {
                "phonetic": "/juːˈbɪkwɪtəs/",
                "pos": "adj.",
                "example": "ATP serves as a ubiquitous energy currency in living cells.",
                "example_cn": "ATP 在活细胞中是无处不在的能量货币。",
                "mnemonic": "ubique(拉丁语：到处) + ous → 到处都有的",
            },
            "tags": "考研阅读",
        },
        {
            "subject": "vocab",
            "category": "考研核心词汇",
            "card_type": "vocab",
            "front": "compromise",
            "back": "v./n. 妥协；损害，危及（免疫功能等）",
            "extra": {
                "phonetic": "/ˈkɒmprəmaɪz/",
                "pos": "v./n.",
                "example": "Malnutrition can severely compromise the immune system.",
                "example_cn": "营养不良会严重损害免疫系统。",
                "mnemonic": "注意熟词僻义：医学文献中常表示“损害、削弱（功能）”",
            },
            "tags": "熟词僻义,医学高频",
        },
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "metabolism",
            "back": "n. 新陈代谢",
            "extra": {
                "phonetic": "/məˈtæbəlɪzəm/",
                "pos": "n.",
                "example": "Thyroid hormones regulate the basal metabolism of the body.",
                "example_cn": "甲状腺激素调节机体的基础代谢。",
                "mnemonic": "meta(改变) + bol(抛/扔) + ism → 物质不断推陈出新 → 新陈代谢",
            },
            "tags": "生理高频",
        },
        {
            "subject": "vocab",
            "category": "考研核心词汇",
            "card_type": "vocab",
            "front": "empirical",
            "back": "adj. 以经验为依据的；实证的",
            "extra": {
                "phonetic": "/ɪmˈpɪrɪkl/",
                "pos": "adj.",
                "example": "Clinical guidelines should be grounded in empirical evidence.",
                "example_cn": "临床指南应建立在实证依据之上。",
                "mnemonic": "em(进入) + pir(尝试/经验) + ical → 来自实践经验的",
            },
            "tags": "考研阅读",
        },
        {
            "subject": "vocab",
            "category": "医学与高频核心词",
            "card_type": "vocab",
            "front": "proliferation",
            "back": "n. 增殖，大量增加，扩散",
            "extra": {
                "phonetic": "/prəˌlɪfəˈreɪʃn/",
                "pos": "n.",
                "example": "Uncontrolled cell proliferation is a hallmark of tumors.",
                "example_cn": "不受控制的细胞增殖是肿瘤的重要特征。",
                "mnemonic": "pro(向前) + lifer(产生后代) → 不断繁殖 → 增殖",
            },
            "tags": "病理高频",
        },
        # 2. 解剖学 (5条)
        {
            "subject": "anatomy",
            "category": "运动系统",
            "card_type": "anatomy_card",
            "front": "肩关节（盂肱关节）的组成及脱位好发方向？",
            "back": "由肱骨头与肩胛骨关节盂构成。因关节囊前下方最薄弱（缺乏韧带和肌腱保护），故脱位多向前下方发生。",
            "extra": {
                "image_url": "",
                "hints": "思考：关节窝浅小，上方有喙肩韧带弓保护，哪个方向最空虚？",
                "points": [
                    "典型球窝关节，全身灵活性最大、稳固性相对较差",
                    "关节盂周缘有盂唇加深关节窝",
                    "前下方无肌腱覆盖 → 临床最常见前下方脱位",
                ],
            },
            "tags": "运动系统,高频考点",
        },
        {
            "subject": "anatomy",
            "category": "神经系统",
            "card_type": "anatomy_card",
            "front": "臂丛神经损伤：正中神经、尺神经、桡神经损伤分别导致什么典型畸形？",
            "back": "正中神经损伤 →「猿手」；尺神经损伤 →「爪形手」；桡神经损伤 →「垂腕」。",
            "extra": {
                "image_url": "",
                "hints": "口诀：正中猿手、尺爪手、桡垂腕",
                "points": [
                    "正中神经：鱼际肌萎缩，拇指不能对掌 → 猿手",
                    "尺神经：骨间肌及第3、4蚓状肌瘫痪 → 爪形手",
                    "桡神经：前臂伸肌群瘫痪，不能伸腕伸指 → 垂腕",
                ],
            },
            "tags": "周围神经,必背",
        },
        {
            "subject": "anatomy",
            "category": "循环系统",
            "card_type": "anatomy_card",
            "front": "心脏四个瓣膜（二尖瓣、三尖瓣、主动脉瓣、肺动脉瓣）在体表的听诊区位置？",
            "back": "二尖瓣：心尖部（左第5肋间隙锁骨中线内侧1~2cm）；三尖瓣：胸骨下端偏右（第4/5肋间）；主动脉瓣：胸骨右缘第2肋间；肺动脉瓣：胸骨左缘第2肋间。",
            "extra": {
                "image_url": "",
                "hints": "记住「主右二、肺左二、三胸下、二心尖」",
                "points": [
                    "主动脉瓣第一听诊区：胸骨右缘第2肋间",
                    "肺动脉瓣听诊区：胸骨左缘第2肋间",
                    "二尖瓣听诊区：左锁骨中线第5肋间内侧",
                ],
            },
            "tags": "心血管,临床关联",
        },
        {
            "subject": "anatomy",
            "category": "消化系统",
            "card_type": "anatomy_card",
            "front": "胆总管与胰管的汇合部位及开口位置？",
            "back": "两者在十二指肠降部后内侧壁内斜行汇合，形成膨大的肝胰壶腹（Vater壶腹），共同开口于十二指肠大乳头。",
            "extra": {
                "image_url": "",
                "hints": "回忆胆石嵌顿为何容易诱发急性胰腺炎",
                "points": [
                    "周围有 Oddi 括约肌（肝胰壶腹括约肌）控制胆汁与胰液排出",
                    "结石嵌顿此处可导致胆汁反流入胰管",
                ],
            },
            "tags": "消化系统,重点",
        },
        {
            "subject": "anatomy",
            "category": "神经系统",
            "card_type": "anatomy_card",
            "front": "脑干内第Ⅲ~Ⅻ对脑神经出脑部位的记忆规律？",
            "back": "中脑出Ⅲ、Ⅳ；脑桥出Ⅴ、Ⅵ、Ⅶ、Ⅷ（其中Ⅴ在脑桥基底部与小脑中脚交界处，Ⅵ~Ⅷ在延髓脑桥沟）；延髓出Ⅸ、Ⅹ、Ⅺ、Ⅻ。",
            "extra": {
                "image_url": "",
                "hints": "三四中脑，五六七八桥，九十十一十二延髓找",
                "points": [
                    "滑车神经（Ⅳ）是唯一从脑干背面出脑的脑神经",
                    "延髓脑桥沟由内向外依次：展神经(Ⅵ)、面神经(Ⅶ)、前庭蜗神经(Ⅷ)",
                ],
            },
            "tags": "中枢神经,口诀",
        },
        # 3. 政治 (5条)
        {
            "subject": "politics",
            "category": "马克思主义基本原理",
            "card_type": "choice",
            "front": "【单选】马克思主义哲学区别于一切旧哲学的最主要、最显著的特点是（ ）",
            "back": "C",
            "extra": {
                "multi": False,
                "options": [
                    "A. 阶级性",
                    "B. 革命性",
                    "C. 实践性",
                    "D. 科学性",
                ],
                "answer": ["C"],
                "analysis": "实践观点是马克思主义哲学的首要的和基本的观点。实践性是马克思主义哲学区别于一切旧哲学的最主要、最显著的特点。",
            },
            "tags": "马原,高频单选",
        },
        {
            "subject": "politics",
            "category": "马克思主义基本原理",
            "card_type": "choice",
            "front": "【多选】下列关于矛盾的普遍性和特殊性辩证关系的表述，正确的有（ ）",
            "back": "ABCD",
            "extra": {
                "multi": True,
                "options": [
                    "A. 矛盾的普遍性即共性，特殊性即个性",
                    "B. 共性与个性是绝对和相对的关系",
                    "C. 共性寓于个性之中，并通过个性表现出来",
                    "D. 矛盾的共性和个性在一定条件下可以相互转化",
                ],
                "answer": ["A", "B", "C", "D"],
                "analysis": "矛盾的普遍性（共性、绝对）和特殊性（个性、相对）是辩证统一的：共性寓于个性之中，没有离开个性的共性，也没有离开共性的个性，且在一定条件下相互转化。",
            },
            "tags": "马原,辩证法,多选",
        },
        {
            "subject": "politics",
            "category": "马克思主义基本原理",
            "card_type": "choice",
            "front": "【单选】在商品经济中，形成商品价值的唯一源泉是（ ）",
            "back": "B",
            "extra": {
                "multi": False,
                "options": [
                    "A. 具体劳动",
                    "B. 抽象劳动",
                    "C. 私人劳动",
                    "D. 社会劳动",
                ],
                "answer": ["B"],
                "analysis": "具体劳动创造商品的使用价值，抽象劳动形成商品的价值实体，是价值的唯一源泉。",
            },
            "tags": "政经,高频",
        },
        {
            "subject": "politics",
            "category": "毛中特 / 新思想",
            "card_type": "choice",
            "front": "【单选】社会主义市场经济体制下，市场在资源配置中起（ ）作用。",
            "back": "C",
            "extra": {
                "multi": False,
                "options": [
                    "A. 基础性",
                    "B. 辅助性",
                    "C. 决定性",
                    "D. 主导性",
                ],
                "answer": ["C"],
                "analysis": "党的十八届三中全会以来明确提出，使市场在资源配置中起决定性作用，更好发挥政府作用。",
            },
            "tags": "中特,基础考点",
        },
        {
            "subject": "politics",
            "category": "中国近现代史纲要",
            "card_type": "choice",
            "front": "【多选】新民主主义革命的三大法宝包括（ ）",
            "back": "ABD",
            "extra": {
                "multi": True,
                "options": [
                    "A. 统一战线",
                    "B. 武装斗争",
                    "C. 土地革命",
                    "D. 党的建设",
                ],
                "answer": ["A", "B", "D"],
                "analysis": "毛泽东在《〈共产党人〉发刊词》中总结中国革命的三大法宝是：统一战线、武装斗争、党的建设。",
            },
            "tags": "史纲,必背多选",
        },
        # 4. 生理学 (5条)
        {
            "subject": "physiology",
            "category": "细胞的基本功能",
            "card_type": "cloze",
            "front": "神经细胞动作电位的去极化与复极化离子机制",
            "back": "去极化主要由 Na+ 快速内流引起；复极化主要由 K+ 外流引起。",
            "extra": {
                "cloze_text": "动作电位上升支（去极化）主要是 {{Na+快速内流}} 所致，其峰值接近 {{Na+平衡电位}}；下降支（复极化）主要是 {{K+外流}} 所致。",
                "key_values": "静息电位约 -70mV ~ -90mV（接近 K+ 平衡电位）",
            },
            "tags": "细胞生理,核心机制",
        },
        {
            "subject": "physiology",
            "category": "血液生理",
            "card_type": "cloze",
            "front": "血浆渗透压的构成及各自主要生理作用",
            "back": "晶体渗透压维持细胞内外水平衡；胶体渗透压维持血管内外水平衡。",
            "extra": {
                "cloze_text": "血浆渗透压包括晶体渗透压（主要来自 {{Na+和Cl-}}）和胶体渗透压（主要来自 {{血浆白蛋白}}）。前者维持 {{细胞内外}} 水平衡，后者维持 {{血管内外}} 水平衡。",
                "key_values": "正常人血浆总渗透压约 300 mOsm/L（280~310）",
            },
            "tags": "血液,高频对比",
        },
        {
            "subject": "physiology",
            "category": "循环生理",
            "card_type": "cloze",
            "front": "影响动脉血压的五大因素（重点区分收缩压与舒张压）",
            "back": "搏出量主要影响收缩压；外周阻力主要影响舒张压。",
            "extra": {
                "cloze_text": "心室收缩期每搏输出量增加主要使 {{收缩压}} 明显升高；外周阻力增大主要使 {{舒张压}} 明显升高；大动脉弹性贮器作用减弱时，收缩压 {{升高}}、舒张压 {{降低}}，脉压 {{增大}}。",
                "key_values": "动脉血压 = 心输出量 × 外周阻力",
            },
            "tags": "心血管生理,必考",
        },
        {
            "subject": "physiology",
            "category": "呼吸生理",
            "card_type": "cloze",
            "front": "肺泡表面活性物质的来源与生理作用",
            "back": "由肺泡Ⅱ型上皮细胞分泌，降低肺泡表面张力，维持大小肺泡稳定性。",
            "extra": {
                "cloze_text": "肺泡表面活性物质由 {{肺泡Ⅱ型上皮细胞}} 分泌，主要成分是 {{二棕榈酰卵磷脂(DPPC)}}，能 {{降低}} 肺泡表面张力，从而增大肺顺应性，防止 {{肺泡萎陷}} 和肺水肿。",
                "key_values": "缺乏时可引起新生儿呼吸窘迫综合征（NRDS）",
            },
            "tags": "呼吸生理,高频",
        },
        {
            "subject": "physiology",
            "category": "泌尿生理",
            "card_type": "cloze",
            "front": "抗利尿激素（ADH / 血管升压素）的合成、释放与作用部位",
            "back": "下丘脑视上核和室旁核合成，神经垂体释放，作用于远曲小管和集合管。",
            "extra": {
                "cloze_text": "ADH 由 {{下丘脑视上核和室旁核}} 合成，经 {{神经垂体}} 释放，主要与肾脏 {{远曲小管和集合管}} 主细胞膜上的 V2 受体结合，促进 {{水通道蛋白(AQP2)}} 嵌入管腔膜，增加水的重吸收。",
                "key_values": "血浆晶体渗透压升高是刺激 ADH 分泌的最敏感因素",
            },
            "tags": "泌尿生理,内分泌联动",
        },
    ]


def seed_starter_cards(conn: sqlite3.Connection) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for item in _starter_cards():
        conn.execute(
            """
            INSERT INTO cards (
                subject, category, card_type, front, back, extra_json, tags,
                ease_factor, interval_days, repetitions, lapses, due_at, starred, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 2.5, 0, 0, 0, ?, 0, ?)
            """,
            (
                item["subject"],
                item["category"],
                item["card_type"],
                item["front"],
                item["back"],
                json.dumps(item["extra"], ensure_ascii=False),
                item["tags"],
                now,
                now,
            ),
        )
