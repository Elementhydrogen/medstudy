from __future__ import annotations

import csv
import hashlib
import hmac
import io
import ipaddress
import json
import secrets
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import math
import random
import re
import urllib.error
import urllib.parse
import urllib.request
from app.db import (
    SUBJECTS,
    create_deck,
    create_user,
    delete_deck,
    delete_user_admin,
    get_ai_config,
    get_connection,
    get_data_dir,
    get_default_deck_id,
    get_or_default_plan,
    get_uploads_dir,
    get_user_by_id,
    init_db,
    list_decks,
    list_users_with_stats,
    load_or_init_config,
    normalize_word_key,
    save_ai_config,
    save_user_deck_plan,
    shuffle_deck_cards,
    update_user_admin,
    update_user_password,
    verify_user_credentials,
    verify_user_password_by_id,
)
from app.ebbinghaus import (
    estimate_retention,
    preview_ebbinghaus,
    schedule_ebbinghaus,
    stage_label,
)
from app.neuromem import (
    estimate_retention_neuromem,
    optimize_user_decay,
    preview_neuromem,
    schedule_neuromem,
)
try:
    from app.neuro_personalizer import (
        SUBJECT_PROFILES,
        calibrate_user_brain,
        get_subject_profile,
        update_online_rt_ema,
    )
except ImportError:
    from neuro_personalizer import (
        SUBJECT_PROFILES,
        calibrate_user_brain,
        get_subject_profile,
        update_online_rt_ema,
    )
from app.queue_engine import rank_study_candidates

APP_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = APP_DIR / "static"
SESSION_COOKIE = "med_study_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600
ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

app = FastAPI(
    title="MedStudy API",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

@app.middleware("http")
async def csrf_origin_guard(request: Request, call_next):
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        host = (request.headers.get("host") or "").split(":")[0].lower()
        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        if origin:
            orig_host = (urllib.parse.urlparse(origin).hostname or "").lower()
            if not host or orig_host != host:
                return JSONResponse(status_code=403, content={"detail": "Forbidden origin"})
        elif referer:
            ref_host = (urllib.parse.urlparse(referer).hostname or "").lower()
            if not host or ref_host != host:
                return JSONResponse(status_code=403, content={"detail": "Forbidden referer"})
    return await call_next(request)

# In-memory login brute-force protection: ip / username -> list of failed timestamps
_LOGIN_FAILS: dict[str, list[float]] = {}
_USER_FAILS: dict[str, list[float]] = {}


def _evict_fail_map(m: dict[str, list[float]], now_ts: float) -> None:
    if len(m) <= 2000:
        return
    expired = [k for k, ts in m.items() if not ts or (now_ts - ts[-1] >= _LOGIN_WINDOW_SEC)]
    for k in expired:
        m.pop(k, None)
    if len(m) > 2000:
        for k in list(m.keys())[: len(m) // 2]:
            m.pop(k, None)
_LOGIN_WINDOW_SEC = 900
_LOGIN_MAX_FAILS = 5
_USER_MAX_FAILS = 12


def _client_ip(request: Request) -> str:
    x_real_ip = (request.headers.get("x-real-ip") or "").strip()
    if x_real_ip:
        return x_real_ip
    return request.client.host if request.client else "unknown"


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def _sign_token(user_id: int, issued_at: int) -> str:
    secret = load_or_init_config()["session_secret"].encode("utf-8")
    payload = f"v2:{user_id}:{issued_at}".encode("utf-8")
    sig = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return f"v2:{user_id}:{issued_at}:{sig}"


def _verify_token(token: str | None) -> int | None:
    if not token:
        return None
    parts = token.split(":")
    if len(parts) != 4 or parts[0] != "v2":
        return None
    try:
        user_id = int(parts[1])
        issued_at = int(parts[2])
    except ValueError:
        return None
    if int(time.time()) - issued_at > SESSION_TTL_SECONDS:
        return None
    expected = _sign_token(user_id, issued_at)
    return user_id if hmac.compare_digest(expected, token) else None


def get_current_user(request: Request) -> dict[str, Any]:
    token = request.cookies.get(SESSION_COOKIE)
    user_id = _verify_token(token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return user


def require_admin(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def _compute_elapsed_days(last_reviewed_at: str | None, now: datetime) -> float:
    if not last_reviewed_at:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(last_reviewed_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now - dt).total_seconds() / 86400.0)
    except ValueError:
        return 0.0


def _load_user_neuro_profile(conn: Any, user_id: int, subject: str = "all") -> dict[str, Any]:
    prof: dict[str, Any] = dict(get_subject_profile(subject if subject in SUBJECT_PROFILES else "vocab"))
    prof.update({
        "w_decay": 0.1542,
        "stability_scale": 1.0,
        "difficulty_bias": 0.0,
        "rt_median_ms": float(prof.get("rt_baseline_ms", 2800.0)),
        "rt_iqr_ms": 1400.0,
        "fatigue_slope": 0.0,
        "peak_hours": [],
        "calibrated_reviews": 0,
        "calibration_stage": "cold",
        "prior_log_loss": None,
        "personal_log_loss": None,
        "brain_summary": "",
        "updated_at": None,
        "profile_source": "default",
    })
    chosen = None
    if subject and subject != "all":
        subj_row = conn.execute(
            "SELECT * FROM user_neuro_profiles WHERE user_id = ? AND subject = ?",
            (user_id, subject),
        ).fetchone()
        if subj_row and int(subj_row["calibrated_reviews"] or 0) >= 15:
            chosen = subj_row
    if chosen is None:
        all_row = conn.execute(
            "SELECT * FROM user_neuro_profiles WHERE user_id = ? AND subject = 'all'",
            (user_id,),
        ).fetchone()
        if all_row:
            chosen = all_row

    if chosen is not None:
        try:
            peak_hours = json.loads(chosen["peak_hours_json"] or "[]")
            if not isinstance(peak_hours, list):
                peak_hours = []
        except json.JSONDecodeError:
            peak_hours = []
        prof.update({
            "w_decay": float(chosen["w_decay"]),
            "stability_scale": float(chosen["stability_scale"]),
            "difficulty_bias": float(chosen["difficulty_bias"]),
            "rt_median_ms": float(chosen["rt_median_ms"]),
            "rt_iqr_ms": float(chosen["rt_iqr_ms"]),
            "fatigue_slope": float(chosen["fatigue_slope"]),
            "peak_hours": peak_hours,
            "calibrated_reviews": int(chosen["calibrated_reviews"] or 0),
            "calibration_stage": str(chosen["calibration_stage"] or "cold"),
            "prior_log_loss": chosen["prior_log_loss"],
            "personal_log_loss": chosen["personal_log_loss"],
            "brain_summary": str(chosen["summary_text"] or ""),
            "updated_at": chosen["updated_at"],
            "profile_source": str(chosen["subject"]),
        })
    return prof


def _upsert_neuro_profile(conn: Any, user_id: int, subject: str, cal: dict[str, Any], now_iso: str) -> None:
    conn.execute(
        """
        INSERT INTO user_neuro_profiles (
            user_id, subject, w_decay, stability_scale, difficulty_bias,
            rt_median_ms, rt_iqr_ms, fatigue_slope, peak_hours_json,
            calibrated_reviews, calibration_stage, prior_log_loss, personal_log_loss,
            summary_text, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, subject) DO UPDATE SET
            w_decay = excluded.w_decay,
            stability_scale = excluded.stability_scale,
            difficulty_bias = excluded.difficulty_bias,
            rt_median_ms = excluded.rt_median_ms,
            rt_iqr_ms = excluded.rt_iqr_ms,
            fatigue_slope = excluded.fatigue_slope,
            peak_hours_json = excluded.peak_hours_json,
            calibrated_reviews = excluded.calibrated_reviews,
            calibration_stage = excluded.calibration_stage,
            prior_log_loss = excluded.prior_log_loss,
            personal_log_loss = excluded.personal_log_loss,
            summary_text = excluded.summary_text,
            updated_at = excluded.updated_at
        """,
        (
            user_id,
            subject,
            float(cal.get("w_decay", 0.1542)),
            float(cal.get("stability_scale", 1.0)),
            float(cal.get("difficulty_bias", 0.0)),
            float(cal.get("rt_median_ms", 2800.0)),
            float(cal.get("rt_iqr_ms", 1400.0)),
            float(cal.get("fatigue_slope", 0.0)),
            json.dumps(cal.get("peak_hours") or []),
            int(cal.get("calibrated_reviews", 0)),
            str(cal.get("calibration_stage", "cold")),
            cal.get("prior_log_loss"),
            cal.get("personal_log_loss"),
            str(cal.get("brain_summary") or ""),
            now_iso,
        ),
    )


def _fetch_recent_review_logs(conn: Any, user_id: int, limit: int = 1500) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM (
            SELECT id, card_id, subject, rating, reviewed_at, response_time_ms,
                   retrievability_before, stability_before, stability_after, elapsed_days
            FROM review_logs
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
        ) sub
        ORDER BY id ASC
        """,
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def _run_user_calibration(conn: Any, user_id: int) -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    logs = _fetch_recent_review_logs(conn, user_id, limit=1500)
    all_cal = calibrate_user_brain(logs, subject="all")
    _upsert_neuro_profile(conn, user_id, "all", all_cal, now_iso)
    for subj in SUBJECT_PROFILES:
        subj_count = sum(1 for lg in logs if lg.get("subject") == subj)
        if subj_count >= 10:
            subj_cal = calibrate_user_brain(logs, subject=subj)
            _upsert_neuro_profile(conn, user_id, subj, subj_cal, now_iso)
    conn.commit()
    return all_cal


def _row_to_card(
    row: Any,
    now: datetime | None = None,
    user_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    extra = {}
    try:
        extra = json.loads(row["extra_json"] or "{}")
    except json.JSONDecodeError:
        extra = {}
    subj = row["subject"]
    stage = int(row["stage"] if "stage" in row.keys() else 0)
    last_interval_minutes = int(
        row["last_interval_minutes"] if "last_interval_minutes" in row.keys() else 0
    )
    stability = float(row["stability"]) if "stability" in row.keys() and row["stability"] is not None else 0.0
    difficulty = float(row["difficulty"]) if "difficulty" in row.keys() and row["difficulty"] is not None else 5.0
    reps = int(row["reps"]) if "reps" in row.keys() and row["reps"] is not None else 0
    lapses = int(row["lapses"]) if "lapses" in row.keys() and row["lapses"] is not None else 0
    avg_rt_ms = int(row["avg_rt_ms"]) if "avg_rt_ms" in row.keys() and row["avg_rt_ms"] is not None else 0
    card_state = {
        "stability": stability,
        "difficulty": difficulty,
        "reps": reps,
        "lapses": lapses,
        "last_reviewed_at": row["last_reviewed_at"],
    }
    ret_pct = (
        int(round(estimate_retention_neuromem(
            card_state, now=now, user_profile=user_profile, subject=subj
        ) * 100))
        if stability > 0
        else estimate_retention(stage, row["last_reviewed_at"], last_interval_minutes, now)
    )
    raw_preview = preview_neuromem(
        card_state,
        now=now,
        user_profile=user_profile,
        subject=subj,
    )
    preview_map = {g: v["interval_label"] for g, v in raw_preview.items()}
    subj_prof = get_subject_profile(subj)
    calibration_stage = str((user_profile or {}).get("calibration_stage") or "cold")
    rt_baseline_ms = int(
        round(float((user_profile or {}).get("rt_baseline_ms") or subj_prof.get("rt_baseline_ms", 2800)))
    )
    return {
        "id": row["id"],
        "deck_id": row["deck_id"] if "deck_id" in row.keys() else None,
        "subject": subj,
        "category": row["category"],
        "card_type": row["card_type"],
        "front": row["front"],
        "back": row["back"],
        "extra": extra,
        "tags": row["tags"],
        "ease_factor": row["ease_factor"],
        "interval_days": row["interval_days"],
        "repetitions": row["repetitions"],
        "lapses": lapses,
        "stage": stage,
        "last_interval_minutes": last_interval_minutes,
        "stage_label": stage_label(stage),
        "stability": round(stability, 2),
        "difficulty": round(difficulty, 2),
        "reps": reps,
        "retention_pct": ret_pct,
        "ebbinghaus_preview": preview_map,
        "neuro": {
            "stability": round(stability, 2),
            "difficulty": round(difficulty, 2),
            "reps": reps,
            "avg_rt_ms": avg_rt_ms,
            "calibration_stage": calibration_stage,
            "rt_baseline_ms": rt_baseline_ms,
            "subject_label": str(subj_prof.get("label") or subj),
            "specialty_tag": str(subj_prof.get("specialty_tag") or ""),
        },
        "due_at": row["due_at"],
        "last_reviewed_at": row["last_reviewed_at"],
        "first_learned_date": row["first_learned_date"] if "first_learned_date" in row.keys() else None,
        "starred": bool(row["starred"]),
        "is_known": bool(row["is_known"]) if "is_known" in row.keys() else False,
        "word_key": row["word_key"] if "word_key" in row.keys() else "",
        "created_at": row["created_at"],
    }


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(min_length=4, max_length=128)


class AdminUserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=4, max_length=128)
    display_name: str = ""
    role: str = "user"


class AdminUserUpdate(BaseModel):
    display_name: str | None = None
    is_active: bool | None = None
    new_password: str | None = None


class ReviewRequest(BaseModel):
    card_id: int
    rating: int = Field(ge=1, le=4)
    starred: bool | None = None
    response_time_ms: int | None = None
    session_step: int = 0


class KnownRequest(BaseModel):
    card_id: int
    is_known: bool = True


class UndoRequest(BaseModel):
    card_id: int
    prev: dict[str, Any] | None = None
    log_id: int | None = None


class PoolKnownRequest(BaseModel):
    word_key: str = Field(min_length=1)
    is_known: bool = True


class ReadingGenerateRequest(BaseModel):
    force: bool = False


class AIConfigUpdate(BaseModel):
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"


class DeckCreate(BaseModel):
    subject: str
    name: str = Field(min_length=1, max_length=100)
    description: str = ""


class DeckPlanUpdate(BaseModel):
    target_days: int | None = Field(default=None, ge=1, le=365)
    daily_new_limit: int | None = Field(default=None, ge=1, le=1000)


class CardCreate(BaseModel):
    subject: str
    deck_id: int | None = None
    category: str = ""
    card_type: str | None = None
    front: str = Field(min_length=1)
    back: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)
    tags: str = ""
    starred: bool = False


class CardUpdate(BaseModel):
    subject: str | None = None
    category: str | None = None
    card_type: str | None = None
    front: str | None = None
    back: str | None = None
    extra: dict[str, Any] | None = None
    tags: str | None = None
    starred: bool | None = None


class BatchImportRequest(BaseModel):
    subject: str | None = None
    deck_id: int | None = None
    new_deck_name: str | None = None
    format: str = "json"  # json | csv
    cards: list[dict[str, Any]] | None = None
    csv_text: str | None = None


def _default_card_type(subject: str) -> str:
    return {
        "vocab": "vocab",
        "anatomy": "anatomy_card",
        "politics": "choice",
        "physiology": "cloze",
    }.get(subject, "vocab")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/auth/status")
def auth_status(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    token = request.cookies.get(SESSION_COOKIE)
    uid = _verify_token(token)
    user = get_user_by_id(uid) if uid is not None else None
    return {"authenticated": user is not None, "user": user}


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ip = _client_ip(request)
    username_key = (payload.username or "").strip().lower()
    now_ts = time.time()
    recent = [t for t in _LOGIN_FAILS.get(ip, []) if now_ts - t < _LOGIN_WINDOW_SEC]
    user_recent = [t for t in _USER_FAILS.get(username_key, []) if now_ts - t < _LOGIN_WINDOW_SEC]
    if len(recent) >= _LOGIN_MAX_FAILS or len(user_recent) >= _USER_MAX_FAILS:
        _evict_fail_map(_LOGIN_FAILS, now_ts)
        _LOGIN_FAILS[ip] = recent
        if username_key:
            _USER_FAILS[username_key] = user_recent
        raise HTTPException(status_code=429, detail="登录失败次数过多，请 15 分钟后再试")

    user = verify_user_credentials(payload.username, payload.password)
    if not user:
        time.sleep(0.4)
        recent.append(now_ts)
        _evict_fail_map(_LOGIN_FAILS, now_ts)
        _LOGIN_FAILS[ip] = recent
        if username_key:
            user_recent.append(now_ts)
            _USER_FAILS[username_key] = user_recent
        raise HTTPException(status_code=401, detail="账号或密码错误（或账号已停用）")

    _LOGIN_FAILS.pop(ip, None)
    if username_key:
        _USER_FAILS.pop(username_key, None)
    token = _sign_token(user["id"], int(now_ts))
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=(request.headers.get("x-forwarded-proto", "").lower() == "https"),
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )
    return {"authenticated": True, "user": user}


@app.post("/api/auth/logout")
def logout(response: Response) -> dict[str, bool]:
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"authenticated": False}


@app.post("/api/auth/change-password")
def change_password(
    payload: ChangePasswordRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, str]:
    if not verify_user_password_by_id(user["id"], payload.old_password):
        raise HTTPException(status_code=400, detail="原密码不正确")
    update_user_password(user["id"], payload.new_password)
    return {"status": "updated"}


@app.get("/api/admin/users")
def admin_list_users(_: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    return {"users": list_users_with_stats()}


@app.post("/api/admin/users")
def admin_create_user(
    payload: AdminUserCreate,
    _: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    try:
        u = create_user(payload.username, payload.password, payload.display_name, payload.role)
        return {"user": u}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/decks/{deck_id}/shuffle")
def api_shuffle_deck(
    deck_id: int,
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    count = shuffle_deck_cards(deck_id)
    if count == 0:
        raise HTTPException(status_code=404, detail="模块为空或不存在")
    return {"shuffled": count}


@app.post("/api/decks/{deck_id}/smooth-backlog")
def api_smooth_backlog(
    deck_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    uid = user["id"]
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    conn = get_connection()
    try:
        deck_row = conn.execute("SELECT subject FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if not deck_row:
            raise HTTPException(status_code=404, detail="模块不存在")
        is_vocab = deck_row["subject"] == "vocab"

        if is_vocab:
            rows = conn.execute(
                """
                SELECT p.word_key AS k
                FROM cards c
                JOIN user_vocab_pool p ON p.word_key = c.word_key AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage >= 3 AND p.due_at <= ?
                ORDER BY p.due_at ASC
                """,
                (uid, deck_id, now_iso),
            ).fetchall()
            keys = [r["k"] for r in rows]
            for i, k in enumerate(keys):
                day_offset = i % 3
                new_due = (now + timedelta(days=day_offset)).isoformat()
                conn.execute(
                    "UPDATE user_vocab_pool SET due_at = ? WHERE user_id = ? AND word_key = ?",
                    (new_due, uid, k),
                )
        else:
            rows = conn.execute(
                """
                SELECT p.card_id AS k
                FROM cards c
                JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage >= 3 AND p.due_at <= ?
                ORDER BY p.due_at ASC
                """,
                (uid, deck_id, now_iso),
            ).fetchall()
            keys = [r["k"] for r in rows]
            for i, k in enumerate(keys):
                day_offset = i % 3
                new_due = (now + timedelta(days=day_offset)).isoformat()
                conn.execute(
                    "UPDATE user_card_progress SET due_at = ? WHERE user_id = ? AND card_id = ?",
                    (new_due, uid, k),
                )

        conn.commit()
        return {"smoothed": len(keys)}
    finally:
        conn.close()


@app.put("/api/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    payload: AdminUserUpdate,
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    if user_id == admin["id"] and payload.is_active is False:
        raise HTTPException(status_code=400, detail="不能停用当前登录的管理员账号")
    if payload.new_password is not None and len(payload.new_password) < 4:
        raise HTTPException(status_code=400, detail="新密码至少 4 位")
    updated = update_user_admin(
        user_id,
        display_name=payload.display_name,
        is_active=payload.is_active,
        new_password=payload.new_password,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="账号不存在")
    return {"user": updated}


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, str]:
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前登录的管理员账号")
    if not delete_user_admin(user_id):
        raise HTTPException(status_code=404, detail="账号不存在")
    return {"status": "deleted"}


@app.get("/api/decks")
def api_list_decks(
    subject: str | None = Query(None),
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return {"decks": list_decks(subject)}


@app.post("/api/decks")
def api_create_deck(
    payload: DeckCreate,
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        deck = create_deck(payload.subject, payload.name, payload.description)
        return {"deck": deck}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/decks/{deck_id}/shuffle")
def api_shuffle_deck(
    deck_id: int,
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    count = shuffle_deck_cards(deck_id)
    if count == 0:
        raise HTTPException(status_code=404, detail="模块为空或不存在")
    return {"shuffled": count}


@app.post("/api/decks/{deck_id}/smooth-backlog")
def api_smooth_backlog(
    deck_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    uid = user["id"]
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    conn = get_connection()
    try:
        deck_row = conn.execute("SELECT subject FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if not deck_row:
            raise HTTPException(status_code=404, detail="模块不存在")
        is_vocab = deck_row["subject"] == "vocab"

        if is_vocab:
            rows = conn.execute(
                """
                SELECT p.word_key AS k
                FROM cards c
                JOIN user_vocab_pool p ON p.word_key = c.word_key AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage >= 3 AND p.due_at <= ?
                ORDER BY p.due_at ASC
                """,
                (uid, deck_id, now_iso),
            ).fetchall()
            keys = [r["k"] for r in rows]
            for i, k in enumerate(keys):
                day_offset = i % 3
                new_due = (now + timedelta(days=day_offset)).isoformat()
                conn.execute(
                    "UPDATE user_vocab_pool SET due_at = ? WHERE user_id = ? AND word_key = ?",
                    (new_due, uid, k),
                )
        else:
            rows = conn.execute(
                """
                SELECT p.card_id AS k
                FROM cards c
                JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage >= 3 AND p.due_at <= ?
                ORDER BY p.due_at ASC
                """,
                (uid, deck_id, now_iso),
            ).fetchall()
            keys = [r["k"] for r in rows]
            for i, k in enumerate(keys):
                day_offset = i % 3
                new_due = (now + timedelta(days=day_offset)).isoformat()
                conn.execute(
                    "UPDATE user_card_progress SET due_at = ? WHERE user_id = ? AND card_id = ?",
                    (new_due, uid, k),
                )

        conn.commit()
        return {"smoothed": len(keys)}
    finally:
        conn.close()


@app.delete("/api/decks/{deck_id}")
def api_delete_deck(
    deck_id: int,
    _: dict[str, Any] = Depends(require_admin),
) -> dict[str, str]:
    if not delete_deck(deck_id):
        raise HTTPException(status_code=404, detail="模块不存在")
    return {"status": "deleted"}


@app.put("/api/decks/{deck_id}/plan")
def api_update_deck_plan(
    deck_id: int,
    payload: DeckPlanUpdate,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        plan = save_user_deck_plan(
            user_id=user["id"],
            deck_id=deck_id,
            target_days=payload.target_days,
            daily_new_limit=payload.daily_new_limit,
        )
        return {"plan": plan}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/decks/{deck_id}/shuffle")
def api_shuffle_deck(
    deck_id: int,
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    count = shuffle_deck_cards(deck_id)
    if count == 0:
        raise HTTPException(status_code=404, detail="模块为空或不存在")
    return {"shuffled": count}


@app.post("/api/decks/{deck_id}/smooth-backlog")
def api_smooth_backlog(
    deck_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, int]:
    uid = user["id"]
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    conn = get_connection()
    try:
        deck_row = conn.execute("SELECT subject FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if not deck_row:
            raise HTTPException(status_code=404, detail="模块不存在")
        is_vocab = deck_row["subject"] == "vocab"

        if is_vocab:
            rows = conn.execute(
                """
                SELECT p.word_key AS k
                FROM cards c
                JOIN user_vocab_pool p ON p.word_key = c.word_key AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage >= 3 AND p.due_at <= ?
                ORDER BY p.due_at ASC
                """,
                (uid, deck_id, now_iso),
            ).fetchall()
            keys = [r["k"] for r in rows]
            for i, k in enumerate(keys):
                day_offset = i % 3
                new_due = (now + timedelta(days=day_offset)).isoformat()
                conn.execute(
                    "UPDATE user_vocab_pool SET due_at = ? WHERE user_id = ? AND word_key = ?",
                    (new_due, uid, k),
                )
        else:
            rows = conn.execute(
                """
                SELECT p.card_id AS k
                FROM cards c
                JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
                WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage >= 3 AND p.due_at <= ?
                ORDER BY p.due_at ASC
                """,
                (uid, deck_id, now_iso),
            ).fetchall()
            keys = [r["k"] for r in rows]
            for i, k in enumerate(keys):
                day_offset = i % 3
                new_due = (now + timedelta(days=day_offset)).isoformat()
                conn.execute(
                    "UPDATE user_card_progress SET due_at = ? WHERE user_id = ? AND card_id = ?",
                    (new_due, uid, k),
                )

        conn.commit()
        return {"smoothed": len(keys)}
    finally:
        conn.close()


def _compute_deck_stats(
    conn: Any,
    uid: int,
    deck_id: int,
    now: datetime,
    today_cn_str: str,
) -> dict[str, Any]:
    now_iso = now.isoformat()
    deck_row = conn.execute("SELECT subject FROM decks WHERE id = ?", (deck_id,)).fetchone()
    is_vocab = deck_row and deck_row["subject"] == "vocab"

    if is_vocab:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 1 THEN 1 ELSE 0 END) AS known_count,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) > 0 THEN 1 ELSE 0 END) AS learned,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) = 0 THEN 1 ELSE 0 END) AS unlearned,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) >= 6 THEN 1 ELSE 0 END) AS mastered,
                SUM(CASE WHEN COALESCE(p.starred, 0) = 1 THEN 1 ELSE 0 END) AS starred,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.lapses, 0) >= 2 THEN 1 ELSE 0 END) AS leech_count,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) IN (1, 2) AND p.due_at <= ? THEN 1 ELSE 0 END) AS due_short,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) >= 3 AND p.due_at <= ? THEN 1 ELSE 0 END) AS due_review,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) IN (1, 2) AND p.due_at > ? THEN 1 ELSE 0 END) AS waiting_short,
                SUM(CASE WHEN p.first_learned_date = ? THEN 1 ELSE 0 END) AS today_new_done
            FROM cards c
            LEFT JOIN user_vocab_pool p ON p.word_key = c.word_key AND p.user_id = ?
            WHERE c.deck_id = ?
            """,
            (now_iso, now_iso, now_iso, today_cn_str, uid, deck_id),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 1 THEN 1 ELSE 0 END) AS known_count,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) > 0 THEN 1 ELSE 0 END) AS learned,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) = 0 THEN 1 ELSE 0 END) AS unlearned,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) >= 6 THEN 1 ELSE 0 END) AS mastered,
                SUM(CASE WHEN COALESCE(p.starred, 0) = 1 THEN 1 ELSE 0 END) AS starred,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.lapses, 0) >= 2 THEN 1 ELSE 0 END) AS leech_count,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) IN (1, 2) AND p.due_at <= ? THEN 1 ELSE 0 END) AS due_short,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) >= 3 AND p.due_at <= ? THEN 1 ELSE 0 END) AS due_review,
                SUM(CASE WHEN COALESCE(p.is_known, 0) = 0 AND COALESCE(p.stage, 0) IN (1, 2) AND p.due_at > ? THEN 1 ELSE 0 END) AS waiting_short,
                SUM(CASE WHEN p.first_learned_date = ? THEN 1 ELSE 0 END) AS today_new_done
            FROM cards c
            LEFT JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
            WHERE c.deck_id = ?
            """,
            (now_iso, now_iso, now_iso, today_cn_str, uid, deck_id),
        ).fetchone()

    tz_cn = timezone(timedelta(hours=8))
    today_start_utc = datetime.combine(
        datetime.now(tz_cn).date(), datetime.min.time(), tzinfo=tz_cn
    ).astimezone(timezone.utc).isoformat()
    today_recap_count = conn.execute(
        """
        SELECT COUNT(DISTINCT c.id)
        FROM cards c
        JOIN review_logs r ON r.card_id = c.id
        WHERE c.deck_id = ? AND r.user_id = ? AND r.reviewed_at >= ?
        """,
        (deck_id, uid, today_start_utc),
    ).fetchone()[0]

    total = int(row["total"] or 0)
    known_count = int(row["known_count"] or 0)
    learned = int(row["learned"] or 0)
    unlearned = int(row["unlearned"] or 0)
    mastered = int(row["mastered"] or 0)
    starred = int(row["starred"] or 0)
    leech_count = int(row["leech_count"] or 0)
    due_short = int(row["due_short"] or 0)
    due_review = int(row["due_review"] or 0)
    waiting_short = int(row["waiting_short"] or 0)
    today_new_done = int(row["today_new_done"] or 0)

    plan = get_or_default_plan(conn, uid, deck_id, unlearned)
    daily_new_limit = plan["daily_new_limit"]
    today_new_left = min(unlearned, max(0, daily_new_limit - today_new_done))
    est_days = math.ceil(unlearned / daily_new_limit) if unlearned > 0 else 0
    est_finish_date = (
        datetime.now(timezone(timedelta(hours=8))).date() + timedelta(days=max(0, est_days - 1))
    ).isoformat()

    if is_vocab:
        next_short_row = conn.execute(
            """
            SELECT p.due_at
            FROM cards c
            JOIN user_vocab_pool p ON p.word_key = c.word_key AND p.user_id = ?
            WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage IN (1, 2) AND p.due_at > ?
            ORDER BY p.due_at ASC
            LIMIT 1
            """,
            (uid, deck_id, now_iso),
        ).fetchone()
    else:
        next_short_row = conn.execute(
            """
            SELECT p.due_at
            FROM cards c
            JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
            WHERE c.deck_id = ? AND COALESCE(p.is_known, 0) = 0 AND p.stage IN (1, 2) AND p.due_at > ?
            ORDER BY p.due_at ASC
            LIMIT 1
            """,
            (uid, deck_id, now_iso),
        ).fetchone()

    next_short_due_at = next_short_row["due_at"] if next_short_row else None
    next_short_in_seconds = None
    if next_short_due_at:
        try:
            dt_due = datetime.fromisoformat(next_short_due_at)
            if dt_due.tzinfo is None:
                dt_due = dt_due.replace(tzinfo=timezone.utc)
            next_short_in_seconds = max(0, int((dt_due - now).total_seconds()))
        except ValueError:
            next_short_in_seconds = None

    return {
        "total": total,
        "known_count": known_count,
        "learned": learned,
        "unlearned": unlearned,
        "mastered": mastered,
        "starred": starred,
        "leech_count": leech_count,
        "today_recap_count": int(today_recap_count or 0),
        "due_short": due_short,
        "due_review": due_review,
        "waiting_short": waiting_short,
        "next_short_due_at": next_short_due_at,
        "next_short_in_seconds": next_short_in_seconds,
        "today_new_done": today_new_done,
        "daily_new_limit": daily_new_limit,
        "today_new_left": today_new_left,
        "target_days": plan["target_days"],
        "est_days_remaining": est_days,
        "est_finish_date": est_finish_date,
        "is_custom_plan": plan["is_custom"],
    }


@app.get("/api/dashboard")
def get_dashboard(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    tz_cn = timezone(timedelta(hours=8))
    today_local = datetime.now(tz_cn).date()
    today_cn_str = today_local.isoformat()
    uid = user["id"]

    conn = get_connection()
    try:
        deck_rows = conn.execute("SELECT * FROM decks ORDER BY id ASC").fetchall()
        decks_out: list[dict[str, Any]] = []
        subjects_summary: dict[str, dict[str, int]] = {
            s: {"total": 0, "due": 0, "due_short": 0, "due_review": 0, "new_count": 0, "starred": 0, "mastered": 0}
            for s in SUBJECTS
        }
        total_cards = 0
        total_due = 0

        for dr in deck_rows:
            st = _compute_deck_stats(conn, uid, dr["id"], now, today_cn_str)
            subj = dr["subject"]
            decks_out.append({
                "id": dr["id"],
                "subject": subj,
                "name": dr["name"],
                "description": dr["description"],
                **st,
            })
            if subj in subjects_summary:
                ss = subjects_summary[subj]
                ss["total"] += st["total"]
                ss["due_short"] += st["due_short"]
                ss["due_review"] += st["due_review"]
                ss["due"] += st["due_short"] + st["due_review"] + st["today_new_left"]
                ss["new_count"] += st["unlearned"]
                ss["starred"] += st["starred"]
                ss["mastered"] += st["mastered"]
            total_cards += st["total"]
            total_due += st["due_short"] + st["due_review"] + st["today_new_left"]

        day_counts: dict[Any, int] = {today_local + timedelta(days=i): 0 for i in range(7)}
        due_rows = conn.execute(
            """
            SELECT due_at, stage FROM user_card_progress WHERE user_id = ? AND stage > 0 AND COALESCE(is_known, 0) = 0
            UNION ALL
            SELECT due_at, stage FROM user_vocab_pool WHERE user_id = ? AND stage > 0 AND COALESCE(is_known, 0) = 0 AND due_at IS NOT NULL
            """,
            (uid, uid),
        ).fetchall()
        for r in due_rows:
            try:
                dt_local = datetime.fromisoformat(r["due_at"]).astimezone(tz_cn).date()
            except ValueError:
                continue
            if dt_local <= today_local:
                day_counts[today_local] += 1
            elif dt_local in day_counts:
                day_counts[dt_local] += 1

        upcoming_7days = []
        for i in range(7):
            d_obj = today_local + timedelta(days=i)
            label = "今天" if i == 0 else ("明天" if i == 1 else d_obj.strftime("%m/%d"))
            upcoming_7days.append({
                "date": d_obj.strftime("%m-%d"),
                "label": label,
                "count": day_counts[d_obj],
            })

        log_rows = conn.execute(
            "SELECT reviewed_at FROM review_logs WHERE user_id = ? ORDER BY reviewed_at DESC LIMIT 2000",
            (uid,),
        ).fetchall()
        review_dates: set[Any] = set()
        today_reviews = 0
        for r in log_rows:
            try:
                dt = datetime.fromisoformat(r["reviewed_at"]).astimezone(tz_cn).date()
            except ValueError:
                continue
            review_dates.add(dt)
            if dt == today_local:
                today_reviews += 1

        streak_days = 0
        cursor_day = today_local
        if cursor_day not in review_dates and (cursor_day - timedelta(days=1)) in review_dates:
            cursor_day = cursor_day - timedelta(days=1)
        while cursor_day in review_dates:
            streak_days += 1
            cursor_day -= timedelta(days=1)

        return {
            "today_reviews": today_reviews,
            "streak_days": streak_days,
            "total_cards": total_cards,
            "total_due": total_due,
            "subjects": subjects_summary,
            "decks": decks_out,
            "upcoming_7days": upcoming_7days,
        }
    finally:
        conn.close()


_CARD_SELECT_WITH_PROG = """
SELECT
    c.id, c.deck_id, c.word_key, c.subject, c.category, c.card_type, c.front, c.back, c.extra_json, c.tags,
    c.ease_factor, c.created_at,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.stage ELSE p.stage END, 0) AS stage,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.last_interval_minutes ELSE p.last_interval_minutes END, 0) AS last_interval_minutes,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.interval_days ELSE p.interval_days END, 0) AS interval_days,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.stage ELSE p.stage END, 0) AS repetitions,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.lapses ELSE p.lapses END, 0) AS lapses,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.due_at ELSE p.due_at END, c.created_at) AS due_at,
    CASE WHEN c.subject = 'vocab' THEN vp.last_reviewed_at ELSE p.last_reviewed_at END AS last_reviewed_at,
    CASE WHEN c.subject = 'vocab' THEN vp.first_learned_date ELSE p.first_learned_date END AS first_learned_date,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.starred ELSE p.starred END, 0) AS starred,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.is_known ELSE p.is_known END, 0) AS is_known,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.stability ELSE p.stability END, 0.0) AS stability,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.difficulty ELSE p.difficulty END, 5.0) AS difficulty,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.reps ELSE p.reps END, 0) AS reps,
    COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.avg_rt_ms ELSE p.avg_rt_ms END, 0) AS avg_rt_ms
FROM cards c
LEFT JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ?
LEFT JOIN user_vocab_pool vp ON vp.word_key = c.word_key AND vp.user_id = ? AND c.subject = 'vocab'
"""

_IS_KNOWN_EXPR = "COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.is_known ELSE p.is_known END, 0)"
_STAGE_EXPR = "COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.stage ELSE p.stage END, 0)"
_DUE_EXPR = "COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.due_at ELSE p.due_at END, c.created_at)"
_STARRED_EXPR = "COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.starred ELSE p.starred END, 0)"
_LAST_REV_EXPR = "CASE WHEN c.subject = 'vocab' THEN vp.last_reviewed_at ELSE p.last_reviewed_at END"
_LAPSES_EXPR = "COALESCE(CASE WHEN c.subject = 'vocab' THEN vp.lapses ELSE p.lapses END, 0)"
_FIRST_LEARNED_EXPR = "CASE WHEN c.subject = 'vocab' THEN vp.first_learned_date ELSE p.first_learned_date END"


def _attach_distractors(conn: Any, card_dict: dict[str, Any]) -> None:
    if card_dict["subject"] != "vocab":
        return
    deck_backs = [
        r["back"]
        for r in conn.execute(
            "SELECT DISTINCT back FROM cards WHERE deck_id = ? AND back != ''",
            (card_dict["deck_id"],),
        ).fetchall()
    ]
    pool = [b for b in deck_backs if b != card_dict["back"]]
    if len(pool) < 3:
        subj_backs = [
            r["back"]
            for r in conn.execute(
                "SELECT DISTINCT back FROM cards WHERE subject = 'vocab' AND back != ''"
            ).fetchall()
        ]
        for b in subj_backs:
            if b != card_dict["back"] and b not in pool:
                pool.append(b)
    card_dict["distractors"] = random.sample(pool, min(3, len(pool))) if pool else []


@app.get("/api/study/next")
def get_next_study_card(
    deck_id: int = Query(...),
    mode: str = Query("plan"),  # plan | starred | all
    strategy: str = Query("mix"),  # mix | review_only | today_recap | leech
    step: int = Query(0, ge=0),
    allow_extra_new: bool = Query(False),
    early_short: bool = Query(False),
    exclude_id: int | None = Query(None),
    recent_ids: str = Query(""),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    tz_cn = timezone(timedelta(hours=8))
    today_cn_date = datetime.now(tz_cn).date()
    today_cn_str = today_cn_date.isoformat()
    today_start_utc = datetime.combine(today_cn_date, datetime.min.time(), tzinfo=tz_cn).astimezone(timezone.utc).isoformat()
    uid = user["id"]

    conn = get_connection()
    try:
        deck_row = conn.execute("SELECT * FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if not deck_row:
            raise HTTPException(status_code=404, detail="模块不存在")

        stats = _compute_deck_stats(conn, uid, deck_id, now, today_cn_str)
        picked_row = None
        reason = None

        def pick_due_review():
            rows = conn.execute(
                f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND {_STAGE_EXPR} >= 3 AND {_DUE_EXPR} <= ? ORDER BY due_at ASC, c.id ASC LIMIT 50",
                (uid, uid, deck_id, now_iso),
            ).fetchall()
            if not rows:
                return None
            recent_fronts: list[str] = []
            if recent_ids:
                r_ids = [int(x) for x in recent_ids.split(",") if x.strip().isdigit()][:5]
                if r_ids:
                    placeholders = ",".join("?" for _ in r_ids)
                    r_rows = conn.execute(
                        f"SELECT id, front FROM cards WHERE id IN ({placeholders})",
                        r_ids,
                    ).fetchall()
                    id_to_front = {int(rr["id"]): str(rr["front"] or "") for rr in r_rows}
                    recent_fronts = [id_to_front[rid] for rid in r_ids if rid in id_to_front]
            candidates = [dict(r) for r in rows]
            ranked = rank_study_candidates(candidates, recent_fronts, now=now)
            top_id = int(ranked[0]["id"])
            for r in rows:
                if int(r["id"]) == top_id:
                    return r
            return rows[0]

        def pick_new():
            return conn.execute(
                f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND {_STAGE_EXPR} = 0 ORDER BY c.sort_order ASC, c.id ASC LIMIT 1",
                (uid, uid, deck_id),
            ).fetchone()

        if mode == "starred":
            picked_row = conn.execute(
                f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_STARRED_EXPR} = 1 AND (? IS NULL OR c.id != ?) ORDER BY due_at ASC, c.id ASC LIMIT 1",
                (uid, uid, deck_id, exclude_id, exclude_id),
            ).fetchone()
            if not picked_row and exclude_id is not None:
                picked_row = conn.execute(
                    f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_STARRED_EXPR} = 1 ORDER BY due_at ASC, c.id ASC LIMIT 1",
                    (uid, uid, deck_id),
                ).fetchone()
            reason = "starred"
        elif mode == "all":
            picked_row = conn.execute(
                f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND (? IS NULL OR c.id != ?) ORDER BY COALESCE({_LAST_REV_EXPR}, '') ASC, c.sort_order ASC, c.id ASC LIMIT 1",
                (uid, uid, deck_id, exclude_id, exclude_id),
            ).fetchone()
            if not picked_row and exclude_id is not None:
                picked_row = conn.execute(
                    f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 ORDER BY c.sort_order ASC, c.id ASC LIMIT 1",
                    (uid, uid, deck_id),
                ).fetchone()
            reason = "all"
        elif strategy == "today_recap":
            picked_row = conn.execute(
                f"""
                {_CARD_SELECT_WITH_PROG}
                WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0
                  AND ({_FIRST_LEARNED_EXPR} = ? OR c.id IN (SELECT card_id FROM review_logs WHERE user_id = ? AND reviewed_at >= ?))
                  AND (? IS NULL OR c.id != ?)
                ORDER BY {_LAPSES_EXPR} DESC, COALESCE({_LAST_REV_EXPR}, '') ASC, c.id ASC
                LIMIT 1
                """,
                (uid, uid, deck_id, today_cn_str, uid, today_start_utc, exclude_id, exclude_id),
            ).fetchone()
            if not picked_row and exclude_id is not None:
                picked_row = conn.execute(
                    f"""
                    {_CARD_SELECT_WITH_PROG}
                    WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0
                      AND ({_FIRST_LEARNED_EXPR} = ? OR c.id IN (SELECT card_id FROM review_logs WHERE user_id = ? AND reviewed_at >= ?))
                    ORDER BY {_LAPSES_EXPR} DESC, c.id ASC
                    LIMIT 1
                    """,
                    (uid, uid, deck_id, today_cn_str, uid, today_start_utc),
                ).fetchone()
            reason = "today_recap"
        elif strategy == "leech":
            picked_row = conn.execute(
                f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND {_LAPSES_EXPR} >= 2 AND (? IS NULL OR c.id != ?) ORDER BY {_LAPSES_EXPR} DESC, due_at ASC, c.id ASC LIMIT 1",
                (uid, uid, deck_id, exclude_id, exclude_id),
            ).fetchone()
            if not picked_row and exclude_id is not None:
                picked_row = conn.execute(
                    f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND {_LAPSES_EXPR} >= 2 ORDER BY {_LAPSES_EXPR} DESC, c.id ASC LIMIT 1",
                    (uid, uid, deck_id),
                ).fetchone()
            reason = "leech"
        else:
            # 1. 真实到期的短期巩固 (5分钟 / 30分钟) —— 优先级最高，时间一到立即插队
            picked_row = conn.execute(
                f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND {_STAGE_EXPR} IN (1, 2) AND {_DUE_EXPR} <= ? ORDER BY due_at ASC, c.id ASC LIMIT 1",
                (uid, uid, deck_id, now_iso),
            ).fetchone()
            if picked_row:
                reason = "due_short"
            elif strategy == "review_only":
                picked_row = pick_due_review()
                if picked_row:
                    reason = "due_review"
            else:
                # 科学混排 (3 旧带 1 新)
                can_new = stats["today_new_left"] > 0 or allow_extra_new
                rev_candidate = pick_due_review()
                new_candidate = pick_new() if can_new else None
                if rev_candidate and new_candidate:
                    if step % 4 == 3:
                        picked_row = new_candidate
                        reason = "new"
                    else:
                        picked_row = rev_candidate
                        reason = "due_review"
                elif rev_candidate:
                    picked_row = rev_candidate
                    reason = "due_review"
                elif new_candidate:
                    picked_row = new_candidate
                    reason = "new"

            if not picked_row and stats["waiting_short"] > 0:
                if early_short:
                    picked_row = conn.execute(
                        f"{_CARD_SELECT_WITH_PROG} WHERE c.deck_id = ? AND {_IS_KNOWN_EXPR} = 0 AND {_STAGE_EXPR} IN (1, 2) AND {_DUE_EXPR} > ? ORDER BY due_at ASC, c.id ASC LIMIT 1",
                        (uid, uid, deck_id, now_iso),
                    ).fetchone()
                    reason = "early_short"
                else:
                    return {
                        "status": "waiting",
                        "reason": "waiting_short",
                        "card": None,
                        "deck": dict(deck_row),
                        "stats": stats,
                    }

        if not picked_row:
            return {
                "status": "done",
                "reason": "done",
                "card": None,
                "deck": dict(deck_row),
                "stats": stats,
            }

        user_profile = _load_user_neuro_profile(conn, uid, picked_row["subject"])
        card_dict = _row_to_card(picked_row, now, user_profile=user_profile)
        _attach_distractors(conn, card_dict)
        return {
            "status": "card",
            "reason": reason,
            "card": card_dict,
            "deck": dict(deck_row),
            "stats": stats,
        }
    finally:
        conn.close()


@app.post("/api/study/review")
def submit_review(
    payload: ReviewRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    today_cn_str = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    conn = get_connection()
    try:
        card_row = conn.execute("SELECT id, deck_id, subject, front, word_key FROM cards WHERE id = ?", (payload.card_id,)).fetchone()
        if not card_row:
            raise HTTPException(status_code=404, detail="卡片不存在")

        is_vocab = card_row["subject"] == "vocab"
        wkey = card_row["word_key"] or normalize_word_key(card_row["front"])

        if is_vocab:
            prog_row = conn.execute(
                "SELECT * FROM user_vocab_pool WHERE user_id = ? AND word_key = ?",
                (uid, wkey),
            ).fetchone()
        else:
            prog_row = conn.execute(
                "SELECT * FROM user_card_progress WHERE user_id = ? AND card_id = ?",
                (uid, payload.card_id),
            ).fetchone()

        cur_stage = int(prog_row["stage"]) if prog_row else 0
        cur_lapses = int(prog_row["lapses"]) if prog_row else 0
        cur_starred = int(prog_row["starred"]) if prog_row else 0
        prev_snapshot = dict(prog_row) if prog_row else None
        first_learned = (
            prog_row["first_learned_date"]
            if prog_row and prog_row["first_learned_date"]
            else today_cn_str
        )

        now = datetime.now(timezone.utc)
        cur_stability = float(prog_row["stability"]) if prog_row and "stability" in prog_row.keys() and prog_row["stability"] else 0.0
        if cur_stability <= 0.0 and cur_stage > 0:
            cur_stability = max(0.25, float(prog_row["last_interval_minutes"] or 60) / 1440.0)
        cur_difficulty = float(prog_row["difficulty"]) if prog_row and "difficulty" in prog_row.keys() and prog_row["difficulty"] else 5.0
        cur_reps = int(prog_row["reps"]) if prog_row and "reps" in prog_row.keys() and prog_row["reps"] is not None else cur_stage
        prev_avg_rt = int(prog_row["avg_rt_ms"]) if prog_row and "avg_rt_ms" in prog_row.keys() and prog_row["avg_rt_ms"] else 0

        # Load user's personalized neuro profile for this subject
        user_profile = _load_user_neuro_profile(conn, uid, card_row["subject"])
        elapsed_days = _compute_elapsed_days(prog_row["last_reviewed_at"] if prog_row else None, now)

        # Compute user rolling median RT from recent review_logs
        rt_rows = conn.execute(
            "SELECT response_time_ms FROM review_logs WHERE user_id = ? AND response_time_ms IS NOT NULL ORDER BY id DESC LIMIT 100",
            (uid,),
        ).fetchall()
        rt_vals = sorted(int(r["response_time_ms"]) for r in rt_rows if r["response_time_ms"])
        user_median_rt = float(rt_vals[len(rt_vals) // 2]) if rt_vals else float(user_profile.get("rt_median_ms") or 2800.0)

        # Compute deck exam_date from user_deck_plans (plan_start_date + target_days)
        exam_date_dt = None
        if card_row["deck_id"]:
            plan_row = conn.execute(
                "SELECT target_days, plan_start_date FROM user_deck_plans WHERE user_id = ? AND deck_id = ?",
                (uid, card_row["deck_id"]),
            ).fetchone()
            if plan_row and plan_row["plan_start_date"] and plan_row["target_days"]:
                try:
                    start_d = datetime.fromisoformat(plan_row["plan_start_date"]).date()
                    exam_d = start_d + timedelta(days=int(plan_row["target_days"]))
                    exam_date_dt = datetime.combine(exam_d, datetime.max.time(), tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc)
                except ValueError:
                    exam_date_dt = None

        card_state = {
            "stability": cur_stability,
            "difficulty": cur_difficulty,
            "reps": cur_reps,
            "lapses": cur_lapses,
            "last_reviewed_at": prog_row["last_reviewed_at"] if prog_row else None,
        }
        sched = schedule_neuromem(
            card_state,
            rating=payload.rating,
            now=now,
            response_time_ms=payload.response_time_ms,
            user_median_rt_ms=user_median_rt,
            session_step=payload.session_step,
            exam_date=exam_date_dt,
            user_profile=user_profile,
            subject=card_row["subject"],
        )
        new_avg_rt = (
            int(round(0.7 * prev_avg_rt + 0.3 * payload.response_time_ms))
            if payload.response_time_ms and prev_avg_rt > 0
            else (int(payload.response_time_ms) if payload.response_time_ms else prev_avg_rt)
        )
        starred_val = int(payload.starred) if payload.starred is not None else cur_starred

        if is_vocab:
            conn.execute(
                """
                INSERT INTO user_vocab_pool
                    (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, first_learned_date, starred, is_known, updated_at, stability, difficulty, reps, avg_rt_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, word_key) DO UPDATE SET
                    display_word = excluded.display_word,
                    stage = excluded.stage,
                    last_interval_minutes = excluded.last_interval_minutes,
                    interval_days = excluded.interval_days,
                    lapses = excluded.lapses,
                    due_at = excluded.due_at,
                    last_reviewed_at = excluded.last_reviewed_at,
                    first_learned_date = COALESCE(user_vocab_pool.first_learned_date, excluded.first_learned_date),
                    starred = excluded.starred,
                    is_known = 0,
                    updated_at = excluded.updated_at,
                    stability = excluded.stability,
                    difficulty = excluded.difficulty,
                    reps = excluded.reps,
                    avg_rt_ms = excluded.avg_rt_ms
                """,
                (
                    uid,
                    wkey,
                    card_row["front"],
                    sched["stage"],
                    sched["interval_minutes"],
                    sched["interval_days"],
                    sched["lapses"],
                    sched["due_at"],
                    sched["last_reviewed_at"],
                    first_learned,
                    starred_val,
                    now.isoformat(),
                    sched["stability"],
                    sched["difficulty"],
                    sched["reps"],
                    new_avg_rt,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO user_card_progress
                    (user_id, card_id, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, first_learned_date, starred, is_known, stability, difficulty, reps, avg_rt_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                ON CONFLICT(user_id, card_id) DO UPDATE SET
                    stage = excluded.stage,
                    last_interval_minutes = excluded.last_interval_minutes,
                    interval_days = excluded.interval_days,
                    lapses = excluded.lapses,
                    due_at = excluded.due_at,
                    last_reviewed_at = excluded.last_reviewed_at,
                    first_learned_date = COALESCE(user_card_progress.first_learned_date, excluded.first_learned_date),
                    starred = excluded.starred,
                    is_known = 0,
                    stability = excluded.stability,
                    difficulty = excluded.difficulty,
                    reps = excluded.reps,
                    avg_rt_ms = excluded.avg_rt_ms
                """,
                (
                    uid,
                    payload.card_id,
                    sched["stage"],
                    sched["interval_minutes"],
                    sched["interval_days"],
                    sched["lapses"],
                    sched["due_at"],
                    sched["last_reviewed_at"],
                    first_learned,
                    starred_val,
                    sched["stability"],
                    sched["difficulty"],
                    sched["reps"],
                    new_avg_rt,
                ),
            )

        log_cur = conn.execute(
            "INSERT INTO review_logs (user_id, card_id, subject, rating, reviewed_at, response_time_ms, retrievability_before, stability_before, stability_after, elapsed_days) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
                payload.card_id,
                card_row["subject"],
                payload.rating,
                now.isoformat(),
                payload.response_time_ms,
                sched["retrievability_before"],
                cur_stability,
                sched["stability"],
                round(elapsed_days, 4),
            ),
        )
        total_reviews = int(
            conn.execute("SELECT COUNT(*) FROM review_logs WHERE user_id = ?", (uid,)).fetchone()[0] or 0
        )

        # Update online RT EMA in user_neuro_profiles ('all')
        if payload.response_time_ms and payload.response_time_ms > 0:
            all_prof_row = conn.execute(
                "SELECT rt_median_ms FROM user_neuro_profiles WHERE user_id = ? AND subject = 'all'",
                (uid,),
            ).fetchone()
            prev_rt_med = float(all_prof_row["rt_median_ms"]) if all_prof_row else 2800.0
            new_rt_ema = float(
                update_online_rt_ema(prev_rt_med, payload.response_time_ms, total_reviews, subject=card_row["subject"])
            )
            if all_prof_row:
                conn.execute(
                    "UPDATE user_neuro_profiles SET rt_median_ms = ?, updated_at = ? WHERE user_id = ? AND subject = 'all'",
                    (new_rt_ema, now.isoformat(), uid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_neuro_profiles (user_id, subject, rt_median_ms, updated_at)
                    VALUES (?, 'all', ?, ?)
                    """,
                    (uid, new_rt_ema, now.isoformat()),
                )

        auto_calibrated = False
        if total_reviews in (10, 20, 35, 50) or (total_reviews >= 50 and total_reviews % 25 == 0):
            _run_user_calibration(conn, uid)
            user_profile = _load_user_neuro_profile(conn, uid, card_row["subject"])
            auto_calibrated = True
        else:
            conn.commit()

        updated = conn.execute(
            f"{_CARD_SELECT_WITH_PROG} WHERE c.id = ?",
            (uid, uid, payload.card_id),
        ).fetchone()
        return {
            "card": _row_to_card(updated, now, user_profile=user_profile),
            "interval_label": sched["interval_label"],
            "stage": sched["stage"],
            "stage_label": sched["stage_label"],
            "stability": sched["stability"],
            "difficulty": sched["difficulty"],
            "fluency_tag": sched["fluency_tag"],
            "sleep_bonus_applied": sched["sleep_bonus_applied"],
            "deadline_compressed": sched["deadline_compressed"],
            "prev_snapshot": prev_snapshot,
            "log_id": log_cur.lastrowid,
            "auto_calibrated": auto_calibrated,
        }
    finally:
        conn.close()


def _build_neuro_stats_payload(conn: Any, uid: int) -> dict[str, Any]:
    vp_agg = conn.execute(
        "SELECT COUNT(*) AS cnt, AVG(stability) AS avg_s, AVG(difficulty) AS avg_d FROM user_vocab_pool WHERE user_id = ? AND stability > 0",
        (uid,),
    ).fetchone()
    ucp_agg = conn.execute(
        "SELECT COUNT(*) AS cnt, AVG(stability) AS avg_s, AVG(difficulty) AS avg_d FROM user_card_progress WHERE user_id = ? AND stability > 0",
        (uid,),
    ).fetchone()
    cnt = int(vp_agg["cnt"] or 0) + int(ucp_agg["cnt"] or 0)
    avg_s = (
        ((vp_agg["avg_s"] or 0) * (vp_agg["cnt"] or 0) + (ucp_agg["avg_s"] or 0) * (ucp_agg["cnt"] or 0)) / cnt
        if cnt > 0
        else 0.0
    )
    avg_d = (
        ((vp_agg["avg_d"] or 5.0) * (vp_agg["cnt"] or 0) + (ucp_agg["avg_d"] or 5.0) * (ucp_agg["cnt"] or 0)) / cnt
        if cnt > 0
        else 5.0
    )
    rt_rows = conn.execute(
        "SELECT response_time_ms FROM review_logs WHERE user_id = ? AND response_time_ms IS NOT NULL ORDER BY id DESC LIMIT 100",
        (uid,),
    ).fetchall()
    rt_vals = sorted(int(r["response_time_ms"]) for r in rt_rows if r["response_time_ms"])
    median_rt = rt_vals[len(rt_vals) // 2] if rt_vals else None
    total_logs = int(
        conn.execute("SELECT COUNT(*) FROM review_logs WHERE user_id = ?", (uid,)).fetchone()[0] or 0
    )

    logs = _fetch_recent_review_logs(conn, uid, limit=1500)
    cal = calibrate_user_brain(logs, subject="all")
    all_prof = _load_user_neuro_profile(conn, uid, "all")
    has_persisted = all_prof.get("updated_at") is not None

    prior_ll = all_prof.get("prior_log_loss") if has_persisted else cal.get("prior_log_loss")
    personal_ll = all_prof.get("personal_log_loss") if has_persisted else cal.get("personal_log_loss")
    if prior_ll and personal_ll and prior_ll > 0:
        improvement_pct = round((float(prior_ll) - float(personal_ll)) / float(prior_ll) * 100.0, 1)
    else:
        improvement_pct = float(cal.get("improvement_pct") or 0.0)

    profile_payload = {
        "w_decay": round(float(all_prof["w_decay"] if has_persisted else cal.get("w_decay", 0.1542)), 4),
        "stability_scale": round(float(all_prof["stability_scale"] if has_persisted else cal.get("stability_scale", 1.0)), 4),
        "difficulty_bias": round(float(all_prof["difficulty_bias"] if has_persisted else cal.get("difficulty_bias", 0.0)), 4),
        "rt_median_ms": round(float(all_prof["rt_median_ms"] if has_persisted else cal.get("rt_median_ms", 2800.0)), 1),
        "calibration_stage": all_prof["calibration_stage"] if has_persisted else cal.get("calibration_stage", "cold"),
        "calibrated_reviews": int(all_prof["calibrated_reviews"] if has_persisted else cal.get("calibrated_reviews", 0)),
        "next_auto_at": cal.get("next_auto_at", 10),
        "prior_log_loss": prior_ll,
        "personal_log_loss": personal_ll,
        "improvement_pct": improvement_pct,
        "peak_hours": all_prof["peak_hours"] if has_persisted else cal.get("peak_hours", []),
        "brain_summary": all_prof["brain_summary"] if (has_persisted and all_prof.get("brain_summary")) else cal.get("brain_summary", ""),
        "updated_at": all_prof.get("updated_at"),
    }

    subjects_list: list[dict[str, Any]] = []
    for subj_key in ("vocab", "anatomy", "politics", "physiology"):
        sp = get_subject_profile(subj_key)
        if subj_key == "vocab":
            s_agg = conn.execute(
                "SELECT COUNT(*) AS cnt, AVG(stability) AS avg_s, AVG(difficulty) AS avg_d FROM user_vocab_pool WHERE user_id = ? AND stability > 0",
                (uid,),
            ).fetchone()
        else:
            s_agg = conn.execute(
                """
                SELECT COUNT(*) AS cnt, AVG(p.stability) AS avg_s, AVG(p.difficulty) AS avg_d
                FROM user_card_progress p
                JOIN cards c ON c.id = p.card_id
                WHERE p.user_id = ? AND c.subject = ? AND p.stability > 0
                """,
                (uid, subj_key),
            ).fetchone()
        s_cnt = int(s_agg["cnt"] or 0)
        s_avg_s = float(s_agg["avg_s"] or 0.0) if s_cnt > 0 else 0.0
        s_avg_d = float(s_agg["avg_d"] or 5.0) if s_cnt > 0 else 5.0

        s_reviews = int(
            conn.execute(
                "SELECT COUNT(*) FROM review_logs WHERE user_id = ? AND subject = ?",
                (uid, subj_key),
            ).fetchone()[0]
            or 0
        )
        s_rt_rows = conn.execute(
            "SELECT response_time_ms FROM review_logs WHERE user_id = ? AND subject = ? AND response_time_ms IS NOT NULL ORDER BY id DESC LIMIT 100",
            (uid, subj_key),
        ).fetchall()
        s_rt_vals = sorted(int(r["response_time_ms"]) for r in s_rt_rows if r["response_time_ms"])
        s_median_rt = s_rt_vals[len(s_rt_vals) // 2] if s_rt_vals else None
        s_prof = _load_user_neuro_profile(conn, uid, subj_key)
        subjects_list.append({
            "key": subj_key,
            "name": sp.get("label", subj_key),
            "specialty_tag": sp.get("specialty_tag", ""),
            "tracked": s_cnt,
            "avg_stability": round(s_avg_s, 2),
            "avg_difficulty": round(s_avg_d, 2),
            "median_rt_ms": s_median_rt,
            "rt_baseline_ms": sp.get("rt_baseline_ms", 2800),
            "reviews": s_reviews,
            "calibration_stage": s_prof.get("calibration_stage", "cold"),
            "target_retention": sp.get("target_retention", 0.9),
        })

    return {
        "tracked_cards": cnt,
        "avg_stability_days": round(avg_s, 2),
        "avg_difficulty": round(avg_d, 2),
        "median_rt_ms": median_rt,
        "total_reviews": total_logs,
        "profile": profile_payload,
        "curve_points": cal.get("curve_points", []),
        "subjects": subjects_list,
    }


@app.get("/api/neuro/stats")
def get_neuro_stats(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    uid = user["id"]
    conn = get_connection()
    try:
        return _build_neuro_stats_payload(conn, uid)
    finally:
        conn.close()


@app.post("/api/neuro/calibrate")
def calibrate_neuro_profile(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    uid = user["id"]
    conn = get_connection()
    try:
        _run_user_calibration(conn, uid)
        payload = _build_neuro_stats_payload(conn, uid)
        payload["calibrated_now"] = True
        return payload
    finally:
        conn.close()


@app.post("/api/study/known")
def mark_card_known(
    payload: KnownRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        card_row = conn.execute("SELECT id, deck_id, subject, front, word_key FROM cards WHERE id = ?", (payload.card_id,)).fetchone()
        if not card_row:
            raise HTTPException(status_code=404, detail="卡片不存在")

        is_known_int = 1 if payload.is_known else 0
        if card_row["subject"] == "vocab":
            wkey = card_row["word_key"] or normalize_word_key(card_row["front"])
            prev_row = conn.execute(
                "SELECT * FROM user_vocab_pool WHERE user_id = ? AND word_key = ?",
                (uid, wkey),
            ).fetchone()
            prev_snapshot = dict(prev_row) if prev_row else None
            conn.execute(
                """
                INSERT INTO user_vocab_pool
                    (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, is_known, updated_at)
                VALUES (?, ?, ?, 0, 0, 0, 0, ?, ?, ?)
                ON CONFLICT(user_id, word_key) DO UPDATE SET
                    is_known = excluded.is_known,
                    updated_at = excluded.updated_at
                """,
                (uid, wkey, card_row["front"], now_iso, is_known_int, now_iso),
            )
        else:
            prev_row = conn.execute(
                "SELECT * FROM user_card_progress WHERE user_id = ? AND card_id = ?",
                (uid, payload.card_id),
            ).fetchone()
            prev_snapshot = dict(prev_row) if prev_row else None
            conn.execute(
                """
                INSERT INTO user_card_progress
                    (user_id, card_id, stage, last_interval_minutes, interval_days, lapses, due_at, is_known)
                VALUES (?, ?, 0, 0, 0, 0, ?, ?)
                ON CONFLICT(user_id, card_id) DO UPDATE SET is_known = excluded.is_known
                """,
                (uid, payload.card_id, now_iso, is_known_int),
            )
        conn.commit()
        return {"card_id": payload.card_id, "is_known": bool(is_known_int), "prev_snapshot": prev_snapshot}
    finally:
        conn.close()


@app.post("/api/study/undo")
def undo_last_study(
    payload: UndoRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    now = datetime.now(timezone.utc)
    conn = get_connection()
    try:
        card_row = conn.execute("SELECT id, deck_id, subject, front, word_key FROM cards WHERE id = ?", (payload.card_id,)).fetchone()
        if not card_row:
            raise HTTPException(status_code=404, detail="卡片不存在")

        is_vocab = card_row["subject"] == "vocab"
        wkey = card_row["word_key"] or normalize_word_key(card_row["front"])

        if payload.prev is None:
            if is_vocab:
                conn.execute("DELETE FROM user_vocab_pool WHERE user_id = ? AND word_key = ?", (uid, wkey))
            else:
                conn.execute("DELETE FROM user_card_progress WHERE user_id = ? AND card_id = ?", (uid, payload.card_id))
        else:
            p = payload.prev
            if is_vocab:
                conn.execute(
                    """
                    INSERT INTO user_vocab_pool
                        (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, first_learned_date, starred, is_known, updated_at, stability, difficulty, reps, avg_rt_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, word_key) DO UPDATE SET
                        stage = excluded.stage,
                        last_interval_minutes = excluded.last_interval_minutes,
                        interval_days = excluded.interval_days,
                        lapses = excluded.lapses,
                        due_at = excluded.due_at,
                        last_reviewed_at = excluded.last_reviewed_at,
                        first_learned_date = excluded.first_learned_date,
                        starred = excluded.starred,
                        is_known = excluded.is_known,
                        updated_at = excluded.updated_at,
                        stability = excluded.stability,
                        difficulty = excluded.difficulty,
                        reps = excluded.reps,
                        avg_rt_ms = excluded.avg_rt_ms
                    """,
                    (
                        uid,
                        wkey,
                        p.get("display_word") or card_row["front"],
                        int(p.get("stage") or 0),
                        int(p.get("last_interval_minutes") or 0),
                        int(p.get("interval_days") or 0),
                        int(p.get("lapses") or 0),
                        p.get("due_at"),
                        p.get("last_reviewed_at"),
                        p.get("first_learned_date"),
                        int(p.get("starred") or 0),
                        int(p.get("is_known") or 0),
                        now.isoformat(),
                        float(p.get("stability") or 0.0),
                        float(p.get("difficulty") if p.get("difficulty") is not None else 5.0),
                        int(p.get("reps") or 0),
                        int(p.get("avg_rt_ms") or 0),
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_card_progress
                        (user_id, card_id, stage, last_interval_minutes, interval_days, lapses, due_at, last_reviewed_at, first_learned_date, starred, is_known, stability, difficulty, reps, avg_rt_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, card_id) DO UPDATE SET
                        stage = excluded.stage,
                        last_interval_minutes = excluded.last_interval_minutes,
                        interval_days = excluded.interval_days,
                        lapses = excluded.lapses,
                        due_at = excluded.due_at,
                        last_reviewed_at = excluded.last_reviewed_at,
                        first_learned_date = excluded.first_learned_date,
                        starred = excluded.starred,
                        is_known = excluded.is_known,
                        stability = excluded.stability,
                        difficulty = excluded.difficulty,
                        reps = excluded.reps,
                        avg_rt_ms = excluded.avg_rt_ms
                    """,
                    (
                        uid,
                        payload.card_id,
                        int(p.get("stage") or 0),
                        int(p.get("last_interval_minutes") or 0),
                        int(p.get("interval_days") or 0),
                        int(p.get("lapses") or 0),
                        p.get("due_at") or now.isoformat(),
                        p.get("last_reviewed_at"),
                        p.get("first_learned_date"),
                        int(p.get("starred") or 0),
                        int(p.get("is_known") or 0),
                        float(p.get("stability") or 0.0),
                        float(p.get("difficulty") if p.get("difficulty") is not None else 5.0),
                        int(p.get("reps") or 0),
                        int(p.get("avg_rt_ms") or 0),
                    ),
                )

        if payload.log_id is not None:
            conn.execute("DELETE FROM review_logs WHERE id = ? AND user_id = ?", (payload.log_id, uid))

        conn.commit()
        restored = conn.execute(
            f"{_CARD_SELECT_WITH_PROG} WHERE c.id = ?",
            (uid, uid, payload.card_id),
        ).fetchone()
        user_profile = _load_user_neuro_profile(conn, uid, card_row["subject"])
        card_dict = _row_to_card(restored, now, user_profile=user_profile)
        _attach_distractors(conn, card_dict)
        return {"card": card_dict}
    finally:
        conn.close()


@app.get("/api/dict/{card_id}")
def lookup_card_dictionary(
    card_id: int,
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    conn = get_connection()
    try:
        row = conn.execute("SELECT id, subject, front, extra_json FROM cards WHERE id = ?", (card_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="卡片不存在")
        try:
            extra = json.loads(row["extra_json"] or "{}")
        except json.JSONDecodeError:
            extra = {}

        if extra.get("phonetic") and extra.get("example"):
            return {"phonetic": extra["phonetic"], "example": extra["example"], "cached": True}

        # Clean base word for lookup
        raw = str(row["front"] or "").replace("▲", "").strip()
        raw = re.sub(r"\(.*?\)", "", raw).strip()
        raw = re.sub(r"\s+\d+$", "", raw).strip()
        word = raw.split("/")[0].strip()

        if not word or not re.fullmatch(r"[A-Za-z][A-Za-z'-]{0,48}", word):
            return {"phonetic": extra.get("phonetic", ""), "example": extra.get("example", ""), "not_found": True}

        url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(word, safe='')}"
        req = urllib.request.Request(url, headers={"User-Agent": "MedStudy/1.0"})
        phonetic = extra.get("phonetic", "")
        example = extra.get("example", "")

        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, list) and data:
                    entry = data[0]
                    if not phonetic:
                        phonetic = entry.get("phonetic") or ""
                        if not phonetic:
                            for ph in entry.get("phonetics") or []:
                                if ph.get("text"):
                                    phonetic = ph["text"]
                                    break
                    if not example:
                        for m in entry.get("meanings") or []:
                            for d in m.get("definitions") or []:
                                if d.get("example"):
                                    example = d["example"]
                                    break
                            if example:
                                break
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return {"phonetic": phonetic, "example": example, "not_found": True}

        if phonetic or example:
            if phonetic:
                extra["phonetic"] = phonetic
            if example:
                extra["example"] = example
            conn.execute(
                "UPDATE cards SET extra_json = ? WHERE id = ?",
                (json.dumps(extra, ensure_ascii=False), card_id),
            )
            conn.commit()
            return {"phonetic": phonetic, "example": example, "cached": False}

        return {"phonetic": "", "example": "", "not_found": True}
    finally:
        conn.close()


@app.get("/api/tts")
def get_tts_audio(
    text: str = Query(..., min_length=1, max_length=240),
    accent: str = Query("us"),
    _: dict[str, Any] = Depends(get_current_user),
) -> Response:
    clean = " ".join(text.replace("▲", "").split())
    if not clean or len(clean) > 240:
        raise HTTPException(status_code=400, detail="无效朗读文本")

    t = 1 if accent.lower() in ("uk", "en-gb", "gb") else 2
    tts_dir = get_data_dir() / "tts_cache"
    tts_dir.mkdir(parents=True, exist_ok=True)
    cache_key = hashlib.sha256(f"{t}:{clean}".encode("utf-8")).hexdigest()
    cache_path = tts_dir / f"{cache_key}.mp3"

    headers = {
        "Cache-Control": "public, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    }

    if cache_path.exists() and cache_path.stat().st_size > 200:
        return Response(content=cache_path.read_bytes(), media_type="audio/mpeg", headers=headers)

    url = f"https://dict.youdao.com/dictvoice?audio={urllib.parse.quote(clean, safe='')}&type={t}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            audio_bytes = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HTTPException(status_code=502, detail="语音服务暂时不可用") from exc

    if len(audio_bytes) <= 200:
        raise HTTPException(status_code=502, detail="语音服务暂时不可用")

    cache_path.write_bytes(audio_bytes)
    return Response(content=audio_bytes, media_type="audio/mpeg", headers=headers)


@app.get("/api/vocab-pool")
def get_vocab_pool(
    status: str = Query("all"),  # all | known | learning | starred
    q: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    now = datetime.now(timezone.utc)
    conn = get_connection()
    try:
        sum_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN is_known = 1 THEN 1 ELSE 0 END) AS known,
                SUM(CASE WHEN is_known = 0 AND stage > 0 THEN 1 ELSE 0 END) AS learning,
                SUM(CASE WHEN is_known = 0 AND stage >= 6 THEN 1 ELSE 0 END) AS mastered,
                SUM(CASE WHEN starred = 1 THEN 1 ELSE 0 END) AS starred
            FROM user_vocab_pool
            WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()

        clauses = ["user_id = ?"]
        params: list[Any] = [uid]
        if status == "known":
            clauses.append("is_known = 1")
        elif status == "learning":
            clauses.append("is_known = 0 AND stage > 0")
        elif status == "starred":
            clauses.append("starred = 1")

        if q and q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(word_key LIKE ? OR display_word LIKE ?)")
            params.extend([like, like])

        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"SELECT * FROM user_vocab_pool WHERE {where_sql} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()

        user_profile = _load_user_neuro_profile(conn, uid, "vocab")
        items = []
        for r in rows:
            stab = float(r["stability"]) if "stability" in r.keys() and r["stability"] is not None else 0.0
            if r["is_known"]:
                ret_pct = None
            elif stab > 0:
                ret_pct = int(round(estimate_retention_neuromem(
                    {"stability": stab, "last_reviewed_at": r["last_reviewed_at"]},
                    now=now,
                    user_profile=user_profile,
                    subject="vocab",
                ) * 100))
            else:
                ret_pct = estimate_retention(
                    int(r["stage"] or 0), r["last_reviewed_at"], int(r["last_interval_minutes"] or 0), now
                )
            items.append({
                "word_key": r["word_key"],
                "display_word": r["display_word"] or r["word_key"],
                "stage": int(r["stage"] or 0),
                "stage_label": "已熟知" if r["is_known"] else stage_label(int(r["stage"] or 0)),
                "retention_pct": ret_pct,
                "is_known": bool(r["is_known"]),
                "starred": bool(r["starred"]),
                "last_reviewed_at": r["last_reviewed_at"],
            })

        return {
            "summary": {
                "total": int(sum_row["total"] or 0),
                "known": int(sum_row["known"] or 0),
                "learning": int(sum_row["learning"] or 0),
                "mastered": int(sum_row["mastered"] or 0),
                "starred": int(sum_row["starred"] or 0),
            },
            "items": items,
        }
    finally:
        conn.close()


@app.post("/api/vocab-pool/known")
def toggle_vocab_pool_known(
    payload: PoolKnownRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    wkey = normalize_word_key(payload.word_key)
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO user_vocab_pool
                (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, is_known, updated_at)
            VALUES (?, ?, ?, 0, 0, 0, 0, ?, ?, ?)
            ON CONFLICT(user_id, word_key) DO UPDATE SET
                is_known = excluded.is_known,
                updated_at = excluded.updated_at
            """,
            (uid, wkey, payload.word_key.strip(), now_iso, int(payload.is_known), now_iso),
        )
        conn.commit()
        return {"word_key": wkey, "is_known": payload.is_known}
    finally:
        conn.close()


def _today_cn_bounds() -> tuple[str, str]:
    tz_cn = timezone(timedelta(hours=8))
    today_date = datetime.now(tz_cn).date()
    today_start_utc = datetime.combine(today_date, datetime.min.time(), tzinfo=tz_cn).astimezone(timezone.utc).isoformat()
    return today_date.isoformat(), today_start_utc


def _get_today_vocab_words(conn: Any, uid: int, today_cn_str: str, today_start_utc: str) -> list[dict[str, str]]:
    rows = conn.execute(
        """
        SELECT DISTINCT c.id, c.front, c.back, c.extra_json, c.word_key
        FROM cards c
        LEFT JOIN user_vocab_pool vp ON vp.word_key = c.word_key AND vp.user_id = ?
        WHERE c.subject = 'vocab'
          AND (
              vp.first_learned_date = ?
              OR c.id IN (
                  SELECT card_id FROM review_logs
                  WHERE user_id = ? AND subject = 'vocab' AND reviewed_at >= ?
              )
          )
        ORDER BY c.id DESC
        LIMIT 35
        """,
        (uid, today_cn_str, uid, today_start_utc),
    ).fetchall()

    seen_keys: set[str] = set()
    words: list[dict[str, str]] = []
    for r in rows:
        wkey = r["word_key"] or normalize_word_key(r["front"])
        if wkey in seen_keys:
            continue
        seen_keys.add(wkey)
        try:
            extra = json.loads(r["extra_json"] or "{}")
        except json.JSONDecodeError:
            extra = {}
        words.append({
            "word": str(r["front"]).replace("▲", "").strip(),
            "word_key": wkey,
            "meaning": str(r["back"] or "").strip(),
            "example": str(extra.get("example") or "").strip(),
        })
    return words


def _build_builtin_reading(words: list[dict[str, str]], today_cn_str: str) -> tuple[str, str, str, str]:
    title = f"今日词汇语境微阅读 ({today_cn_str})"
    en_parts: list[str] = [
        "In today's study journey, we explore a set of key expressions that frequently appear in exams and daily life."
    ]
    cn_parts: list[str] = [
        "在今天的学习旅程中，我们一起串联复习这些高频核心词汇与表达："
    ]

    for idx, item in enumerate(words, 1):
        w = item["word"]
        m = item["meaning"]
        ex = item["example"]
        if ex and w.lower() in ex.lower():
            highlighted_ex = re.sub(re.escape(w), f"**{w}**", ex, count=1, flags=re.IGNORECASE)
            en_parts.append(highlighted_ex)
        else:
            templates = [
                f"When facing new challenges, it is helpful to remember **{w}** in real context.",
                f"During careful reading, pay close attention to how **{w}** connects ideas together.",
                f"In everyday communication and writing, using **{w}** accurately makes your point much clearer.",
                f"Another important item from today's list is **{w}**, which deserves steady review.",
            ]
            en_parts.append(templates[idx % len(templates)])
        cn_parts.append(f"• {w}：{m}")

    en_parts.append("Reviewing these words in complete sentences helps turn short-term memory into lasting fluency.")
    cn_parts.append("在完整句子中回看今日单词，能把短期记忆更快转化为长期语感。")
    return title, " ".join(en_parts), "\n".join(cn_parts), "builtin"


def _generate_reading_content(words: list[dict[str, str]], today_cn_str: str) -> tuple[str, str, str, str]:
    ai_cfg = get_ai_config()
    api_key = ai_cfg.get("api_key") or ""
    if api_key:
        word_lines = "\n".join(f"- {w['word']} ({w['meaning']})" for w in words)
        prompt = (
            "You are an expert English teacher for Chinese medical & college-upgrade exam students.\n"
            "Write a cohesive, engaging, natural English short passage (160-280 words) on an inspiring campus, "
            "health, or daily-life theme that naturally uses EVERY SINGLE word/phrase from the list below.\n"
            "Wrap each target word/phrase from the list in **double asterisks** like **word**.\n"
            "Return ONLY valid JSON with exact keys: title (string), english_text (string), chinese_text (fluent Chinese translation).\n\n"
            f"Words:\n{word_lines}"
        )
        body = json.dumps({
            "model": ai_cfg.get("model") or "deepseek-chat",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.7,
        }).encode("utf-8")
        base_url = ai_cfg.get("base_url") or "https://api.deepseek.com/v1"
        try:
            validated_base = _validate_ai_base_url(base_url)
            endpoint = f"{validated_base.rstrip('/')}/chat/completions"
            req = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                content = data["choices"][0]["message"]["content"].strip()
                content = re.sub(r"^```(?:json)?\s*", "", content)
                content = re.sub(r"\s*```$", "", content)
                parsed = json.loads(content)
                title = str(parsed.get("title") or f"今日 AI 定制阅读 ({today_cn_str})")
                en = str(parsed.get("english_text") or "").strip()
                cn = str(parsed.get("chinese_text") or "").strip()
                if en and cn:
                    return title, en, cn, "ai"
        except Exception:
            pass

    return _build_builtin_reading(words, today_cn_str)


def _reading_row_to_dict(row: Any) -> dict[str, Any]:
    try:
        words = json.loads(row["words_json"] or "[]")
    except json.JSONDecodeError:
        words = []
    return {
        "id": row["id"],
        "reading_date": row["reading_date"],
        "title": row["title"],
        "words": words,
        "english_text": row["english_text"],
        "chinese_text": row["chinese_text"],
        "source": row["source"],
        "created_at": row["created_at"],
    }


@app.get("/api/readings")
def list_daily_readings(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    uid = user["id"]
    today_cn_str, today_start_utc = _today_cn_bounds()
    ai_cfg = get_ai_config()
    conn = get_connection()
    try:
        today_words = _get_today_vocab_words(conn, uid, today_cn_str, today_start_utc)
        rows = conn.execute(
            "SELECT * FROM daily_readings WHERE user_id = ? ORDER BY reading_date DESC, id DESC LIMIT 30",
            (uid,),
        ).fetchall()
        return {
            "today_word_count": len(today_words),
            "today_date": today_cn_str,
            "ai_configured": bool(ai_cfg.get("api_key")),
            "readings": [_reading_row_to_dict(r) for r in rows],
        }
    finally:
        conn.close()


@app.post("/api/readings/generate")
def generate_daily_reading(
    payload: ReadingGenerateRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    today_cn_str, today_start_utc = _today_cn_bounds()
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        today_words = _get_today_vocab_words(conn, uid, today_cn_str, today_start_utc)
        if not today_words:
            raise HTTPException(status_code=400, detail="今天还没有背过英语单词，先去背几个再来生成阅读吧！")

        existing = conn.execute(
            "SELECT * FROM daily_readings WHERE user_id = ? AND reading_date = ? ORDER BY id DESC LIMIT 1",
            (uid, today_cn_str),
        ).fetchone()
        if existing and not payload.force:
            return {"reading": _reading_row_to_dict(existing)}

        title, en_text, cn_text, source = _generate_reading_content(today_words, today_cn_str)
        if existing:
            conn.execute("DELETE FROM daily_readings WHERE user_id = ? AND reading_date = ?", (uid, today_cn_str))

        cur = conn.execute(
            """
            INSERT INTO daily_readings (user_id, reading_date, title, words_json, english_text, chinese_text, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uid,
                today_cn_str,
                title,
                json.dumps(today_words, ensure_ascii=False),
                en_text,
                cn_text,
                source,
                now_iso,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM daily_readings WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"reading": _reading_row_to_dict(row)}
    finally:
        conn.close()


@app.get("/api/admin/ai-config")
def admin_get_ai_config(_: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    cfg = get_ai_config()
    key = cfg["api_key"]
    masked = f"{key[:4]}...{key[-4:]}" if len(key) >= 10 else ("已配置" if key else "")
    return {
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "api_key_masked": masked,
        "has_key": bool(key),
    }


def _validate_ai_base_url(url: str) -> str:
    cleaned = (url or "").strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise HTTPException(status_code=400, detail="AI Base URL 必须使用 https:// 协议")
    host = (parsed.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        raise HTTPException(status_code=400, detail="AI Base URL 主机名无效")
    try:
        addr_infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HTTPException(status_code=400, detail=f"AI Base URL 域名解析失败: {exc}") from exc
    if not addr_infos:
        raise HTTPException(status_code=400, detail="AI Base URL 域名未解析到有效地址")
    for info in addr_infos:
        ip_str = info[4][0].split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="AI Base URL 解析到无效 IP") from exc
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
        ):
            raise HTTPException(status_code=400, detail="AI Base URL 禁止指向内网或保留地址")
    return cleaned


@app.put("/api/admin/ai-config")
def admin_put_ai_config(
    payload: AIConfigUpdate,
    _: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    validated_url = _validate_ai_base_url(payload.base_url)
    saved = save_ai_config(validated_url, payload.api_key, payload.model)
    return {
        "base_url": saved["base_url"],
        "model": saved["model"],
        "has_key": bool(saved["api_key"]),
    }


@app.get("/api/cards")
def list_cards(
    subject: str | None = Query(None),
    deck_id: int | None = Query(None),
    q: str | None = Query(None),
    starred: bool | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    uid = user["id"]
    clauses = []
    params: list[Any] = []
    if deck_id is not None:
        clauses.append("c.deck_id = ?")
        params.append(deck_id)
    elif subject and subject in SUBJECTS:
        clauses.append("c.subject = ?")
        params.append(subject)
    if starred is True:
        clauses.append(f"{_STARRED_EXPR} = 1")
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(c.front LIKE ? OR c.back LIKE ? OR c.category LIKE ? OR c.tags LIKE ?)")
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    conn = get_connection()
    try:
        total = conn.execute(
            f"SELECT COUNT(*) FROM cards c LEFT JOIN user_card_progress p ON p.card_id = c.id AND p.user_id = ? LEFT JOIN user_vocab_pool vp ON vp.word_key = c.word_key AND vp.user_id = ? AND c.subject = 'vocab' {where_sql}",
            [uid, uid, *params],
        ).fetchone()[0]
        rows = conn.execute(
            f"{_CARD_SELECT_WITH_PROG} {where_sql} ORDER BY c.id DESC LIMIT ? OFFSET ?",
            [uid, uid, *params, limit, offset],
        ).fetchall()
        return {"total": total, "cards": [_row_to_card(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/cards")
def create_card(payload: CardCreate, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if payload.subject not in SUBJECTS:
        raise HTTPException(status_code=400, detail="无效科目")

    now = datetime.now(timezone.utc).isoformat()
    card_type = payload.card_type or _default_card_type(payload.subject)
    wkey = normalize_word_key(payload.front) if payload.subject == "vocab" else ""
    conn = get_connection()
    try:
        did = payload.deck_id if payload.deck_id else get_default_deck_id(conn, payload.subject)
        cur = conn.execute(
            """
            INSERT INTO cards (
                deck_id, word_key, subject, category, card_type, front, back, extra_json, tags,
                ease_factor, interval_days, repetitions, lapses, due_at, starred, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 2.5, 0, 0, 0, ?, 0, ?)
            """,
            (
                did,
                wkey,
                payload.subject,
                payload.category.strip(),
                card_type,
                payload.front.strip(),
                payload.back.strip(),
                json.dumps(payload.extra, ensure_ascii=False),
                payload.tags.strip(),
                now,
                now,
            ),
        )
        if payload.starred:
            if payload.subject == "vocab":
                conn.execute(
                    """
                    INSERT INTO user_vocab_pool (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, starred, is_known, updated_at)
                    VALUES (?, ?, ?, 0, 0, 0, 0, ?, 1, 0, ?)
                    ON CONFLICT(user_id, word_key) DO UPDATE SET starred = 1, updated_at = excluded.updated_at
                    """,
                    (user["id"], wkey, payload.front.strip(), now, now),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_card_progress (user_id, card_id, stage, last_interval_minutes, interval_days, lapses, due_at, starred)
                    VALUES (?, ?, 0, 0, 0, 0, ?, 1)
                    """,
                    (user["id"], cur.lastrowid, now),
                )
        conn.commit()
        row = conn.execute(f"{_CARD_SELECT_WITH_PROG} WHERE c.id = ?", (user["id"], user["id"], cur.lastrowid)).fetchone()
        return {"card": _row_to_card(row)}
    finally:
        conn.close()


@app.put("/api/cards/{card_id}")
def update_card(card_id: int, payload: CardUpdate, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    uid = user["id"]
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="卡片不存在")

        subject = payload.subject if payload.subject in SUBJECTS else row["subject"]
        category = payload.category if payload.category is not None else row["category"]
        card_type = payload.card_type if payload.card_type is not None else row["card_type"]
        front = payload.front if payload.front is not None else row["front"]
        back = payload.back if payload.back is not None else row["back"]
        extra_json = (
            json.dumps(payload.extra, ensure_ascii=False)
            if payload.extra is not None
            else row["extra_json"]
        )
        tags = payload.tags if payload.tags is not None else row["tags"]
        wkey = normalize_word_key(front) if subject == "vocab" else ""

        conn.execute(
            """
            UPDATE cards
            SET subject = ?, word_key = ?, category = ?, card_type = ?, front = ?, back = ?,
                extra_json = ?, tags = ?
            WHERE id = ?
            """,
            (subject, wkey, category, card_type, front, back, extra_json, tags, card_id),
        )
        if payload.starred is not None:
            if subject == "vocab":
                conn.execute(
                    """
                    INSERT INTO user_vocab_pool (user_id, word_key, display_word, stage, last_interval_minutes, interval_days, lapses, due_at, starred, is_known, updated_at)
                    VALUES (?, ?, ?, 0, 0, 0, 0, ?, ?, 0, ?)
                    ON CONFLICT(user_id, word_key) DO UPDATE SET starred = excluded.starred, updated_at = excluded.updated_at
                    """,
                    (uid, wkey, front, now, int(payload.starred), now),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_card_progress (user_id, card_id, stage, last_interval_minutes, interval_days, lapses, due_at, starred)
                    VALUES (?, ?, 0, 0, 0, 0, ?, ?)
                    ON CONFLICT(user_id, card_id) DO UPDATE SET starred = excluded.starred
                    """,
                    (uid, card_id, now, int(payload.starred)),
                )
        conn.commit()
        updated = conn.execute(f"{_CARD_SELECT_WITH_PROG} WHERE c.id = ?", (uid, uid, card_id)).fetchone()
        return {"card": _row_to_card(updated)}
    finally:
        conn.close()


@app.delete("/api/cards/{card_id}")
def delete_card(card_id: int, _: dict[str, Any] = Depends(get_current_user)) -> dict[str, str]:
    conn = get_connection()
    try:
        cur = conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="卡片不存在")
        return {"status": "deleted"}
    finally:
        conn.close()


@app.post("/api/cards/import")
def batch_import(payload: BatchImportRequest, _: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()

    if payload.format == "csv":
        if not payload.csv_text or not payload.subject or payload.subject not in SUBJECTS:
            raise HTTPException(status_code=400, detail="CSV 导入需要指定科目和 csv_text")
        reader = csv.DictReader(io.StringIO(payload.csv_text.strip()))
        for row in reader:
            front = (row.get("front") or row.get("word") or row.get("question") or "").strip()
            if not front:
                continue
            back = (row.get("back") or row.get("meaning") or row.get("answer") or "").strip()
            extra: dict[str, Any] = {}
            for k in ("phonetic", "pos", "example", "example_cn", "mnemonic", "hints", "cloze_text", "key_values", "analysis"):
                if row.get(k):
                    extra[k] = row[k].strip()
            items.append(
                {
                    "subject": payload.subject,
                    "category": (row.get("category") or "").strip(),
                    "card_type": _default_card_type(payload.subject),
                    "front": front,
                    "back": back,
                    "extra": extra,
                    "tags": (row.get("tags") or "").strip(),
                }
            )
    else:
        raw_cards = payload.cards or []
        for raw in raw_cards:
            subj = raw.get("subject") or payload.subject
            if subj not in SUBJECTS:
                continue
            front = str(raw.get("front") or "").strip()
            if not front:
                continue
            extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}
            items.append(
                {
                    "subject": subj,
                    "category": str(raw.get("category") or "").strip(),
                    "card_type": str(raw.get("card_type") or _default_card_type(subj)),
                    "front": front,
                    "back": str(raw.get("back") or "").strip(),
                    "extra": extra,
                    "tags": str(raw.get("tags") or "").strip(),
                }
            )

    if not items:
        raise HTTPException(status_code=400, detail="未解析到有效卡片数据")

    conn = get_connection()
    try:
        target_deck_id = payload.deck_id
        if not target_deck_id and payload.new_deck_name and payload.new_deck_name.strip():
            subj_for_deck = payload.subject if payload.subject in SUBJECTS else items[0]["subject"]
            cur_d = conn.execute(
                "INSERT INTO decks (subject, name, description, created_at) VALUES (?, ?, '', ?)",
                (subj_for_deck, payload.new_deck_name.strip(), now),
            )
            target_deck_id = cur_d.lastrowid

        for item in items:
            did = target_deck_id if target_deck_id else get_default_deck_id(conn, item["subject"])
            wkey = normalize_word_key(item["front"]) if item["subject"] == "vocab" else ""
            conn.execute(
                """
                INSERT INTO cards (
                    deck_id, word_key, subject, category, card_type, front, back, extra_json, tags,
                    ease_factor, interval_days, repetitions, lapses, due_at, starred, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 2.5, 0, 0, 0, ?, 0, ?)
                """,
                (
                    did,
                    wkey,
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
        conn.commit()
        return {"imported": len(items), "deck_id": target_deck_id or 0}
    finally:
        conn.close()


def _is_valid_image_magic(ext: str, content: bytes) -> bool:
    if ext in {".jpg", ".jpeg"}:
        return content.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".gif":
        return content.startswith(b"GIF87a") or content.startswith(b"GIF89a")
    if ext == ".webp":
        return len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    return False


@app.post("/api/uploads")
async def upload_image(
    file: UploadFile = File(...),
    _: dict[str, Any] = Depends(get_current_user),
) -> dict[str, str]:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="仅支持 jpg/jpeg/png/webp/gif 图片")

    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="图片大小不能超过 10MB")
    if not _is_valid_image_magic(ext, content):
        raise HTTPException(status_code=400, detail="图片文件内容与扩展名不匹配或格式无效")

    filename = f"{secrets.token_hex(12)}{ext}"
    dest = get_uploads_dir() / filename
    dest.write_bytes(content)
    return {"url": f"/uploads/{filename}"}


@app.get("/api/backup/export")
def export_backup(user: dict[str, Any] = Depends(get_current_user)) -> JSONResponse:
    uid = user["id"]
    conn = get_connection()
    try:
        cards = [
            _row_to_card(r)
            for r in conn.execute(f"{_CARD_SELECT_WITH_PROG} ORDER BY c.id ASC", (uid, uid)).fetchall()
        ]
        logs = [
            dict(r)
            for r in conn.execute(
                "SELECT card_id, subject, rating, reviewed_at FROM review_logs WHERE user_id = ? ORDER BY id ASC",
                (uid,),
            ).fetchall()
        ]
        payload = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "username": user["username"],
            "cards": cards,
            "review_logs": logs,
        }
        return JSONResponse(
            content=payload,
            headers={
                "Content-Disposition": f'attachment; filename="medstudy-{user["username"]}-backup.json"',
                "Cache-Control": "no-store",
            },
        )
    finally:
        conn.close()


@app.post("/api/backup/import")
def import_backup(payload: dict[str, Any], _: dict[str, Any] = Depends(require_admin)) -> dict[str, int]:
    cards = payload.get("cards")
    if not isinstance(cards, list):
        raise HTTPException(status_code=400, detail="无效的备份文件格式")

    now = datetime.now(timezone.utc).isoformat()
    imported = 0
    conn = get_connection()
    try:
        for c in cards:
            subj = c.get("subject")
            front = str(c.get("front") or "").strip()
            if subj not in SUBJECTS or not front:
                continue
            extra = c.get("extra") if isinstance(c.get("extra"), dict) else {}
            conn.execute(
                """
                INSERT INTO cards (
                    subject, category, card_type, front, back, extra_json, tags,
                    ease_factor, interval_days, repetitions, lapses, due_at,
                    last_reviewed_at, starred, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    subj,
                    str(c.get("category") or ""),
                    str(c.get("card_type") or _default_card_type(subj)),
                    front,
                    str(c.get("back") or ""),
                    json.dumps(extra, ensure_ascii=False),
                    str(c.get("tags") or ""),
                    float(c.get("ease_factor") or 2.5),
                    int(c.get("interval_days") or 0),
                    int(c.get("repetitions") or 0),
                    int(c.get("lapses") or 0),
                    str(c.get("due_at") or now),
                    c.get("last_reviewed_at"),
                    int(bool(c.get("starred"))),
                    str(c.get("created_at") or now),
                ),
            )
            imported += 1
        conn.commit()
        return {"imported": imported}
    finally:
        conn.close()


# Serve uploaded anatomy images (authenticated only)
@app.get("/uploads/{filename}")
def serve_upload(filename: str, _: dict[str, Any] = Depends(get_current_user)) -> FileResponse:
    safe_name = Path(filename).name
    uploads_dir = get_uploads_dir().resolve()
    path = (uploads_dir / safe_name).resolve()
    if not path.is_relative_to(uploads_dir) or not path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})


# Serve static frontend
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.json")
def serve_manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")
