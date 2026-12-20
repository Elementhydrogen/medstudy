#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_ROOT))

from app.db import get_connection, init_db, normalize_word_key


def main() -> None:
    tsv_path = APP_ROOT / "data_import" / "zjb3500.tsv"
    if not tsv_path.is_file():
        raise SystemExit(f"Missing {tsv_path}")

    entries: list[tuple[str, str, int, str]] = []
    with tsv_path.open("r", encoding="utf-8") as f:
        for idx, raw in enumerate(f, 1):
            line = raw.rstrip("\r\n")
            if not line or (idx == 1 and line.startswith("word\t")):
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            word = parts[0].strip()
            meaning = parts[1].strip()
            must_spell = 1 if (len(parts) > 2 and parts[2].strip() == "1") else 0
            section = parts[3].strip() if len(parts) > 3 else ""
            if not word or not meaning:
                continue
            entries.append((word, meaning, must_spell, section))

    if len(entries) < 2000:
        raise SystemExit(f"Expected >= 2000 entries, got {len(entries)}")

    init_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        # Remove old starter vocab deck(s) and any existing zjb3500 deck before clean import
        old_decks = conn.execute(
            "SELECT id, name FROM decks WHERE subject = 'vocab' AND name IN ('示例词书 · 医学与考研核心', '专接本英语 3500 词汇')"
        ).fetchall()
        for od in old_decks:
            conn.execute("DELETE FROM cards WHERE deck_id = ?", (od["id"],))
            conn.execute("DELETE FROM decks WHERE id = ?", (od["id"],))

        cur = conn.execute(
            "INSERT INTO decks (subject, name, description, created_at) VALUES ('vocab', ?, ?, ?)",
            (
                "专接本英语 3500 词汇",
                "专接本大纲 3500 词及高频短语（带 ▲ 为必须会拼写词汇）",
                now_iso,
            ),
        )
        deck_id = cur.lastrowid

        for word, meaning, must_spell, section in entries:
            wkey = normalize_word_key(word)
            extra = {"must_spell": bool(must_spell)}
            tags = "必拼" if must_spell else ""
            conn.execute(
                """
                INSERT INTO cards (
                    deck_id, word_key, subject, category, card_type, front, back, extra_json, tags,
                    ease_factor, interval_days, repetitions, lapses, due_at, starred, created_at
                ) VALUES (?, ?, 'vocab', ?, 'vocab', ?, ?, ?, ?, 2.5, 0, 0, 0, ?, 0, ?)
                """,
                (
                    deck_id,
                    wkey,
                    section,
                    word,
                    meaning,
                    json.dumps(extra, ensure_ascii=False),
                    tags,
                    now_iso,
                    now_iso,
                ),
            )

        conn.commit()
        print(f"IMPORTED_OK: deck_id={deck_id}, count={len(entries)}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
