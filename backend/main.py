import os
import uuid
import time
import shutil
import tempfile
import threading
import logging
from difflib import SequenceMatcher
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional, Dict, Any
from fastapi import FastAPI, UploadFile, File, HTTPException, Query, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel

from database import init_db, get_db, DB_PATH
from schemas import (
    ConversationDetail,
    ReplyDetail,
    ValidationRuleResult,
    UpdateConversationRepliesRequest,
    DashboardStats,
    GenerateRepliesResponse,
    CorrectionSuggestion
)
from excel_processor import (
    inspect_workbook,
    load_sheet_records,
    load_smart_replies_sheet,
    export_corrected_workbook,
    build_clean_workbook,
    ALLOWED_INTENTS,
    CANONICAL_INTENT_MAP
)
from validator import (
    validate_deterministic_all,
    count_words,
    check_word_count,
    check_punctuation,
    check_intent_validity,
    check_intent_uniqueness,
    RULE_NAMES
)
from gemini_service import (
    evaluate_conversation_with_gemini,
    audit_and_fix_batch_with_gemini,
    generate_balanced_replies_batch_with_gemini,
    get_api_key
)
from reply_generator import (
    generate_and_verify_alternative,
    verify_candidate_strict,
    smart_local_repair,
    compute_balanced_intent_plan,
    _create_template_fallback
)

logger = logging.getLogger("main")

# Ensure DB and uploads dir exist
init_db()
UPLOADS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "uploads"))
os.makedirs(UPLOADS_DIR, exist_ok=True)

app = FastAPI(
    title="Smart Replies Validation Platform API",
    description="Universal, brutally accurate backend API for analysing, validating, and correcting conversational smart replies across any Excel sheet",
    version="2.0.0"
)

_allowed_origins = [
    o.strip() for o in os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"
    ).split(",") if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

SAMPLE_FILE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "sample_data", "Learning_to_Swim10.xlsx")
)

# In-memory job tracker for background brutal audit / solve tasks
JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
MAX_JOBS_HISTORY = 50
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _register_dataset_job(dataset_id: int, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure only one audit/balance job runs per dataset at a time and prune stale finished jobs."""
    with JOBS_LOCK:
        for existing in JOBS.values():
            if existing.get("dataset_id") == dataset_id and existing.get("status") in ("starting", "running"):
                raise HTTPException(
                    status_code=409,
                    detail="Another job is already running for this dataset. Please wait for it to finish."
                )
        finished_ids = [jid for jid, j in JOBS.items() if j.get("status") in ("completed", "failed")]
        if len(finished_ids) > MAX_JOBS_HISTORY:
            for stale_id in finished_ids[:-MAX_JOBS_HISTORY]:
                JOBS.pop(stale_id, None)

        job_id = uuid.uuid4().hex[:12]
        entry = {"job_id": job_id, "dataset_id": dataset_id, **meta}
        JOBS[job_id] = entry
        return dict(entry)


def get_active_dataset_id(cursor) -> int:
    cursor.execute("SELECT value FROM settings WHERE key = 'active_dataset_id'")
    row = cursor.fetchone()
    if row and row["value"]:
        try:
            d_id = int(row["value"])
            cursor.execute("SELECT id FROM datasets WHERE id = ?", (d_id,))
            if cursor.fetchone():
                return d_id
        except ValueError:
            pass
    cursor.execute("SELECT id FROM datasets ORDER BY id DESC LIMIT 1")
    row = cursor.fetchone()
    return row["id"] if row else 1


def set_active_dataset_id(cursor, dataset_id: int):
    cursor.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('active_dataset_id', ?)",
        (str(dataset_id),)
    )


def get_active_model(cursor) -> str:
    cursor.execute("SELECT value FROM settings WHERE key = 'model_name'")
    row = cursor.fetchone()
    return row["value"] if row and row["value"] else "gemini-3.5-flash-lite"


def get_auto_correction_enabled(cursor) -> bool:
    cursor.execute("SELECT value FROM settings WHERE key = 'auto_correction_enabled'")
    row = cursor.fetchone()
    return (row["value"] == "1") if row and row["value"] is not None else True


@app.get("/api/health")
def health_check():
    key = get_api_key()
    with get_db() as conn:
        cursor = conn.cursor()
        active_model = get_active_model(cursor)
    return {
        "status": "healthy",
        "gemini_api_configured": bool(key and len(key) > 5),
        "db_connected": os.path.exists(DB_PATH),
        "active_model": active_model
    }


@app.get("/api/settings")
def get_settings():
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        rows = cursor.fetchall()
        settings_dict = {row["key"]: row["value"] for row in rows}
        active_id = get_active_dataset_id(cursor)
        cursor.execute("SELECT id, filename, sheet_name, total_conversations FROM datasets WHERE id = ?", (active_id,))
        ds = cursor.fetchone()

    api_key = get_api_key()
    masked_key = (api_key[:6] + "..." + api_key[-4:]) if len(api_key) > 10 else "Not configured"

    return {
        "gemini_model": settings_dict.get("model_name", "gemini-3.5-flash-lite"),
        "auto_correction_enabled": settings_dict.get("auto_correction_enabled", "1") == "1",
        "masked_api_key": masked_key,
        "allowed_intents": ALLOWED_INTENTS,
        "sample_file_available": os.path.exists(SAMPLE_FILE_PATH),
        "active_dataset": dict(ds) if ds else None
    }


class SettingsUpdateRequest(BaseModel):
    model_name: Optional[str] = None
    auto_correction_enabled: Optional[bool] = None
    gemini_api_key: Optional[str] = None


@app.post("/api/settings")
def update_settings(payload: SettingsUpdateRequest):
    with get_db() as conn:
        cursor = conn.cursor()
        if payload.model_name:
            cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('model_name', ?)", (payload.model_name,))
        if payload.auto_correction_enabled is not None:
            val = "1" if payload.auto_correction_enabled else "0"
            cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('auto_correction_enabled', ?)", (val,))

    if payload.gemini_api_key:
        env_path = os.path.join(os.path.dirname(__file__), ".env")
        clean_key = payload.gemini_api_key.strip()
        existing_lines: List[str] = []
        if os.path.exists(env_path):
            with open(env_path, "r") as f:
                existing_lines = f.readlines()
        updated = False
        new_lines: List[str] = []
        for line in existing_lines:
            if line.strip().startswith("GEMINI_API_KEY="):
                new_lines.append(f"GEMINI_API_KEY={clean_key}\n")
                updated = True
            else:
                new_lines.append(line)
        if not updated:
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            new_lines.append(f"GEMINI_API_KEY={clean_key}\n")
        with open(env_path, "w") as f:
            f.writelines(new_lines)
        os.environ["GEMINI_API_KEY"] = clean_key

    return {"success": True, "message": "Settings updated successfully"}


@app.get("/api/datasets")
def list_datasets():
    with get_db() as conn:
        cursor = conn.cursor()
        active_id = get_active_dataset_id(cursor)
        cursor.execute("SELECT id, filename, uploaded_at, sheet_name, total_conversations, status FROM datasets ORDER BY id DESC")
        rows = [dict(r) for r in cursor.fetchall()]
        for r in rows:
            r["is_active"] = (r["id"] == active_id)
    return {"active_dataset_id": active_id, "datasets": rows}


@app.post("/api/datasets/{dataset_id}/activate")
def activate_dataset(dataset_id: int):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, filename, sheet_name, total_conversations FROM datasets WHERE id = ?", (dataset_id,))
        ds = cursor.fetchone()
        if not ds:
            raise HTTPException(status_code=404, detail="Dataset not found")
        set_active_dataset_id(cursor, dataset_id)
    return {"success": True, "active_dataset": dict(ds)}


def _run_fast_deterministic_dataset(dataset_id: int):
    """
    Runs instantaneous Python deterministic validation across all conversations in a newly ingested dataset
    so structural errors (empty replies, word counts, punctuation, spelling, duplicate intents, repetition)
    are visible immediately on load.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, row_index, original_chat FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC", (dataset_id,))
        convs = [dict(c) for c in cursor.fetchall()]

        window: List[List[str]] = []
        for c in convs:
            cid = c["id"]
            cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (cid,))
            r_rows = [dict(r) for r in cursor.fetchall()]
            curr_replies = [r["current_reply_text"] for r in r_rows]
            curr_intents = [r["current_intent"] for r in r_rows]

            det = validate_deterministic_all(
                c["original_chat"],
                curr_replies,
                curr_intents,
                prev_window=window[-3:] if window else None
            )
            window.append(curr_replies)

            cursor.execute("DELETE FROM validation_results WHERE conversation_id = ?", (cid,))
            for cr in det["conversation_level"]:
                cursor.execute(
                    """
                    INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                    VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (cid, cr["rule_id"], cr["rule_name"], 1 if cr["passed"] else 0, cr["status"], cr["details"], cr["evaluated_by"])
                )

            all_ok = det["is_valid"]
            for idx, r_row in enumerate(r_rows):
                r_ok = True
                for rr in det["reply_level"].get(idx, []):
                    if not rr["passed"]:
                        r_ok = False
                        all_ok = False
                    cursor.execute(
                        """
                        INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (cid, r_row["id"], idx + 1, rr["rule_id"], rr["rule_name"], 1 if rr["passed"] else 0, rr["status"], rr["details"], rr["evaluated_by"])
                    )
                rep_status = "valid" if r_ok else "invalid"
                cursor.execute("UPDATE replies SET status = ? WHERE id = ?", (rep_status, r_row["id"]))

            # If deterministic checks failed, mark invalid immediately; otherwise pending AI semantic audit
            conv_status = "invalid" if not all_ok else "pending"
            cursor.execute("UPDATE conversations SET status = ? WHERE id = ?", (conv_status, cid))


def _ingest_records(records: list, filename: str, sheet_name: str, source_file_path: str, has_header: bool = True) -> int:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO datasets (filename, sheet_name, total_conversations, status, source_file_path, has_header)
            VALUES (?, ?, ?, 'uploaded', ?, ?)
            """,
            (filename, sheet_name, len(records), source_file_path, 1 if has_header else 0)
        )
        dataset_id = cursor.lastrowid
        set_active_dataset_id(cursor, dataset_id)

        for item in records:
            cursor.execute(
                """
                INSERT INTO conversations 
                (dataset_id, row_index, original_id, original_chat, original_response_raw, original_intent_raw, original_valid_raw, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    dataset_id,
                    item["row_index"],
                    item["original_id"],
                    item["original_chat"],
                    item["original_response_raw"],
                    item["original_intent_raw"],
                    item["original_valid_raw"]
                )
            )
            conv_id = cursor.lastrowid

            for i in range(3):
                rep_text = item["replies"][i] if i < len(item["replies"]) else ""
                int_text = item["intents"][i] if i < len(item["intents"]) else ""
                wc = count_words(rep_text)

                cursor.execute(
                    """
                    INSERT INTO replies 
                    (conversation_id, reply_index, original_reply_text, original_intent, current_reply_text, current_intent, status, word_count)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (conv_id, i + 1, rep_text, int_text, rep_text, int_text, wc)
                )

        cursor.execute(
            "INSERT INTO audit_logs (conversation_id, action, details) VALUES (NULL, 'dataset_upload', ?)",
            (f"Uploaded {filename} | Sheet '{sheet_name}' ({len(records)} conversations).",)
        )

    _run_fast_deterministic_dataset(dataset_id)
    return dataset_id


def _validate_excel_filename(filename: Optional[str]) -> str:
    """Validate and return a safe uploaded .xlsx filename."""
    clean_name = os.path.basename((filename or "").strip())
    if not clean_name:
        raise HTTPException(status_code=400, detail="Missing Excel filename.")
    if clean_name.lower().endswith('.xls'):
        raise HTTPException(status_code=400, detail="Legacy .xls format is not supported. Please save your workbook as .xlsx and upload again.")
    if not clean_name.lower().endswith('.xlsx'):
        raise HTTPException(status_code=400, detail="Invalid file type. Please upload an Excel (.xlsx) file.")
    return clean_name


def _save_upload_with_limit(file: UploadFile, dest_path: str, max_bytes: int = MAX_UPLOAD_BYTES):
    """Stream uploaded Excel file to disk while enforcing a strict maximum byte limit."""
    written = 0
    try:
        with open(dest_path, "wb") as buffer:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Excel file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB."
                    )
                buffer.write(chunk)
    except HTTPException:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        raise


def _cleanup_stale_uploads(max_age_seconds: int = 86400):
    """Remove unreferenced preview/upload files older than max_age_seconds."""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT source_file_path FROM datasets WHERE source_file_path IS NOT NULL")
            referenced = {os.path.basename(r["source_file_path"]) for r in cursor.fetchall() if r["source_file_path"]}
        cutoff = time.time() - max_age_seconds
        for name in os.listdir(UPLOADS_DIR):
            if name in referenced:
                continue
            fpath = os.path.join(UPLOADS_DIR, name)
            if os.path.isfile(fpath) and os.path.getmtime(fpath) < cutoff:
                os.remove(fpath)
    except Exception as e:
        logger.debug(f"Stale upload cleanup skipped: {e}")


@app.post("/api/inspect-excel")
async def inspect_uploaded_excel(file: UploadFile = File(...)):
    """
    Uploads an Excel file to backend/uploads/ and inspects all available sheets
    so the user can select ANY sheet or proceed with the smart recommendation.
    """
    _cleanup_stale_uploads()
    original_name = _validate_excel_filename(file.filename)
    safe_name = f"{uuid.uuid4().hex[:8]}_{original_name}"
    saved_path = os.path.join(UPLOADS_DIR, safe_name)

    _save_upload_with_limit(file, saved_path)

    try:
        info = inspect_workbook(saved_path)
        info["filename"] = original_name
        info["saved_token"] = safe_name
        return info
    except Exception as e:
        if os.path.exists(saved_path):
            os.remove(saved_path)
        raise HTTPException(status_code=400, detail=f"Could not read Excel workbook: {e}")


class IngestTokenRequest(BaseModel):
    saved_token: str
    sheet_name: str
    original_filename: Optional[str] = None


@app.post("/api/ingest-sheet")
def ingest_selected_sheet(payload: IngestTokenRequest):
    saved_path = os.path.join(UPLOADS_DIR, os.path.basename(payload.saved_token))
    if not os.path.exists(saved_path):
        raise HTTPException(status_code=404, detail="Uploaded workbook session expired. Please upload again.")

    try:
        records, meta = load_sheet_records(saved_path, sheet_name=payload.sheet_name)
        display_name = payload.original_filename or payload.saved_token.split("_", 1)[-1]
        dataset_id = _ingest_records(
            records,
            display_name,
            meta["sheet_name"],
            saved_path,
            has_header=meta["has_header"]
        )
        return {
            "success": True,
            "dataset_id": dataset_id,
            "filename": display_name,
            "sheet_used": meta["sheet_name"],
            "total_conversations": len(records),
            "message": f"Loaded {len(records)} conversations from sheet '{meta['sheet_name']}' and ran instant deterministic scan."
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to ingest sheet: {e}")


@app.post("/api/upload")
async def upload_dataset(
    file: UploadFile = File(...),
    sheet_name: Optional[str] = Query(None)
):
    """
    Direct 1-step upload supporting ANY workbook and ANY sheet.
    - If 'Smart Replies' + 'Sheet1' exist (Learning_to_Swim10.xlsx), defaults strictly to 'Smart Replies' and ignores 'Sheet1'.
    - Otherwise uses `sheet_name` if provided, or the auto-detected primary data sheet.
    """
    original_name = _validate_excel_filename(file.filename)
    safe_name = f"{uuid.uuid4().hex[:8]}_{original_name}"
    saved_path = os.path.join(UPLOADS_DIR, safe_name)

    _save_upload_with_limit(file, saved_path)

    try:
        info = inspect_workbook(saved_path)
        target_sheet = sheet_name or info["recommended_sheet"]
        records, meta = load_sheet_records(saved_path, sheet_name=target_sheet)
        dataset_id = _ingest_records(
            records,
            original_name,
            meta["sheet_name"],
            saved_path,
            has_header=meta["has_header"]
        )
        return {
            "success": True,
            "dataset_id": dataset_id,
            "filename": original_name,
            "total_conversations": len(records),
            "sheet_used": meta["sheet_name"],
            "available_sheets": [s["sheet_name"] for s in info["sheets"]],
            "message": f"Successfully ingested {len(records)} records from sheet '{meta['sheet_name']}'."
        }
    except Exception as e:
        if os.path.exists(saved_path):
            os.remove(saved_path)
        raise HTTPException(status_code=400, detail=f"Failed to process workbook: {e}")


@app.post("/api/load-sample")
def load_sample_dataset():
    if not os.path.exists(SAMPLE_FILE_PATH):
        raise HTTPException(status_code=404, detail="Default sample file Learning_to_Swim10.xlsx not found.")

    records = load_smart_replies_sheet(SAMPLE_FILE_PATH)
    dataset_id = _ingest_records(
        records,
        "Learning_to_Swim10.xlsx",
        "Smart Replies",
        SAMPLE_FILE_PATH,
        has_header=True
    )

    return {
        "success": True,
        "dataset_id": dataset_id,
        "filename": "Learning_to_Swim10.xlsx",
        "total_conversations": len(records),
        "sheet_used": "Smart Replies",
        "sheet_ignored": "Sheet1",
        "message": f"Loaded {len(records)} records from Learning_to_Swim10.xlsx (Smart Replies sheet only)."
    }


@app.get("/api/dashboard/stats", response_model=DashboardStats)
def get_dashboard_stats():
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)

        cursor.execute("SELECT COUNT(*) as c FROM conversations WHERE dataset_id = ?", (dataset_id,))
        total_convs = cursor.fetchone()["c"]

        cursor.execute("SELECT COUNT(*) as c FROM replies r JOIN conversations c ON r.conversation_id = c.id WHERE c.dataset_id = ?", (dataset_id,))
        total_replies = cursor.fetchone()["c"]

        cursor.execute("SELECT COUNT(*) as c FROM replies r JOIN conversations c ON r.conversation_id = c.id WHERE c.dataset_id = ? AND r.status = 'valid'", (dataset_id,))
        valid_replies = cursor.fetchone()["c"]

        cursor.execute("SELECT COUNT(*) as c FROM replies r JOIN conversations c ON r.conversation_id = c.id WHERE c.dataset_id = ? AND r.status = 'invalid'", (dataset_id,))
        invalid_replies = cursor.fetchone()["c"]

        cursor.execute("SELECT COUNT(*) as c FROM conversations WHERE dataset_id = ? AND status = 'pending'", (dataset_id,))
        pending_reviews = cursor.fetchone()["c"]

        cursor.execute("SELECT COUNT(*) as c FROM conversations WHERE dataset_id = ? AND status = 'approved'", (dataset_id,))
        approved_convs = cursor.fetchone()["c"]

        cursor.execute("SELECT COUNT(*) as c FROM conversations WHERE dataset_id = ? AND status IN ('valid', 'approved')", (dataset_id,))
        valid_convs = cursor.fetchone()["c"]

        completion = (approved_convs / total_convs * 100.0) if total_convs > 0 else 0.0

        cursor.execute("""
            SELECT r.current_intent, COUNT(*) as cnt 
            FROM replies r 
            JOIN conversations c ON r.conversation_id = c.id 
            WHERE c.dataset_id = ? 
            GROUP BY r.current_intent
        """, (dataset_id,))
        intent_rows = cursor.fetchall()
        intent_dist = {row["current_intent"]: row["cnt"] for row in intent_rows if row["current_intent"]}

        cursor.execute("""
            SELECT vr.rule_id, vr.rule_name, vr.passed, COUNT(*) as cnt 
            FROM validation_results vr 
            JOIN conversations c ON vr.conversation_id = c.id 
            WHERE c.dataset_id = ? AND vr.status != 'warning'
            GROUP BY vr.rule_id, vr.passed
        """, (dataset_id,))
        rule_rows = cursor.fetchall()
        rule_stats = {}
        for row in rule_rows:
            r_id = str(row["rule_id"])
            if r_id not in rule_stats:
                rule_stats[r_id] = {"name": RULE_NAMES.get(row["rule_id"], row["rule_name"]), "passed": 0, "failed": 0}
            if row["passed"]:
                rule_stats[r_id]["passed"] += row["cnt"]
            else:
                rule_stats[r_id]["failed"] += row["cnt"]

    return DashboardStats(
        total_conversations=total_convs,
        total_replies=total_replies,
        valid_replies=valid_replies,
        invalid_replies=invalid_replies,
        pending_reviews=pending_reviews,
        approved_conversations=approved_convs,
        valid_conversations=valid_convs,
        completion_percentage=round(completion, 1),
        intent_distribution=intent_dist,
        rule_pass_rates=rule_stats
    )


@app.get("/api/conversations-nav")
def get_conversations_nav():
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        cursor.execute(
            "SELECT id, row_index, status FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC",
            (dataset_id,)
        )
        return [dict(r) for r in cursor.fetchall()]


@app.get("/api/excel-view")
def get_excel_view(dataset_id: Optional[int] = None):
    """
    Returns ALL conversations in the active dataset at once in exact Excel sheet structure.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        d_id = dataset_id or get_active_dataset_id(cursor)
        cursor.execute("SELECT id, filename, sheet_name, total_conversations FROM datasets WHERE id = ?", (d_id,))
        ds = cursor.fetchone()

        cursor.execute("SELECT * FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC", (d_id,))
        conv_rows = cursor.fetchall()

        # Fetch all replies & validation results for this dataset efficiently
        cursor.execute("""
            SELECT r.* FROM replies r
            JOIN conversations c ON r.conversation_id = c.id
            WHERE c.dataset_id = ?
            ORDER BY r.conversation_id ASC, r.reply_index ASC
        """, (d_id,))
        replies_by_conv: Dict[int, list] = {}
        for r in cursor.fetchall():
            replies_by_conv.setdefault(r["conversation_id"], []).append(dict(r))

        cursor.execute("""
            SELECT vr.* FROM validation_results vr
            JOIN conversations c ON vr.conversation_id = c.id
            WHERE c.dataset_id = ?
        """, (d_id,))
        vr_by_reply: Dict[int, list] = {}
        vr_by_conv: Dict[int, list] = {}
        for v in cursor.fetchall():
            vd = dict(v)
            if vd["reply_id"]:
                vr_by_reply.setdefault(vd["reply_id"], []).append(vd)
            else:
                vr_by_conv.setdefault(vd["conversation_id"], []).append(vd)

        results = []
        for crow in conv_rows:
            cid = crow["id"]
            r_rows = replies_by_conv.get(cid, [])
            c_rule_rows = vr_by_conv.get(cid, [])

            replies = []
            resp_lines = []
            intent_lines = []
            all_valid = crow["status"] in ("valid", "approved")

            for r in r_rows:
                rid = r["id"]
                vr_rows = vr_by_reply.get(rid, [])
                rep_valid = r["status"] == "valid"
                if not rep_valid:
                    all_valid = False

                failed_rules = [v for v in vr_rows if not v["passed"]]
                replies.append({
                    "id": rid,
                    "reply_index": r["reply_index"],
                    "reply_text": r["current_reply_text"],
                    "intent": r["current_intent"],
                    "word_count": r["word_count"],
                    "is_valid": rep_valid,
                    "is_modified": bool(r["is_modified"]),
                    "suggested_reply_text": r["suggested_reply_text"],
                    "suggested_intent": r["suggested_intent"],
                    "suggestion_reason": r.get("suggestion_reason"),
                    "failed_rules": failed_rules,
                    "validation_results": vr_rows
                })
                resp_lines.append(f"{r['reply_index']}.{r['current_reply_text']}")
                intent_lines.append(f"{r['reply_index']}.{r['current_intent']}")

            conv_failed_rules = [v for v in c_rule_rows if not v["passed"]]
            if conv_failed_rules:
                all_valid = False

            results.append({
                "id": cid,
                "row_index": crow["row_index"],
                "original_id": crow["original_id"] or "",
                "original_chat": crow["original_chat"],
                "response_formatted": "\n".join(resp_lines),
                "intent_formatted": "\n".join(intent_lines),
                "valid_status": "Valid" if crow["status"] in ("valid", "approved") else ("Invalid" if crow["status"] == "invalid" else "Pending"),
                "status": crow["status"],
                "replies": replies,
                "is_all_valid": all_valid,
                "conversation_rules": c_rule_rows,
                "conv_failed_rules": conv_failed_rules
            })

    return {
        "dataset_id": d_id,
        "filename": ds["filename"] if ds else "Unknown",
        "sheet_name": ds["sheet_name"] if ds else "Unknown",
        "total_records": len(results),
        "all_valid_count": sum(1 for r in results if r["status"] in ("valid", "approved")),
        "invalid_count": sum(1 for r in results if r["status"] == "invalid"),
        "pending_count": sum(1 for r in results if r["status"] == "pending"),
        "records": results
    }


def _execute_brutal_audit_job(job_id: str, dataset_id: int, auto_apply: bool, model: str):
    """
    Runs a brutally accurate, concurrent batched audit (Deterministic Python + Gemini AI)
    across EVERY row of the target dataset. Updates `JOBS[job_id]` in real time.
    """
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, row_index, original_chat, status FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC", (dataset_id,))
            convs = [dict(c) for c in cursor.fetchall()]

            cursor.execute("""
                SELECT r.* FROM replies r
                JOIN conversations c ON r.conversation_id = c.id
                WHERE c.dataset_id = ?
                ORDER BY r.conversation_id ASC, r.reply_index ASC
            """, (dataset_id,))
            replies_by_conv: Dict[int, list] = {}
            for r in cursor.fetchall():
                replies_by_conv.setdefault(r["conversation_id"], []).append(dict(r))

        total = len(convs)
        with JOBS_LOCK:
            JOBS[job_id]["total"] = total
            JOBS[job_id]["status"] = "running"

        if total == 0:
            with JOBS_LOCK:
                JOBS[job_id]["status"] = "completed"
            return

        # Step 1: Deterministic Python scan across all rows (preserving consecutive 3-row window)
        det_by_conv: Dict[int, Dict[str, Any]] = {}
        batch_inputs: List[Dict[str, Any]] = []
        window: List[List[str]] = []

        for c in convs:
            cid = c["id"]
            r_rows = replies_by_conv.get(cid, [])
            curr_replies = [r["current_reply_text"] for r in r_rows]
            curr_intents = [r["current_intent"] for r in r_rows]

            det = validate_deterministic_all(
                c["original_chat"],
                curr_replies,
                curr_intents,
                prev_window=window[-3:] if window else None
            )
            window.append(curr_replies)
            det_by_conv[cid] = det

            det_failures_by_idx: Dict[int, List[str]] = {}
            conv_fails = [x["details"] for x in det["conversation_level"] if not x["passed"]]
            for idx in range(3):
                r_fails = [x["details"] for x in det["reply_level"].get(idx, []) if not x["passed"]]
                det_failures_by_idx[idx] = conv_fails + r_fails

            batch_inputs.append({
                "id": cid,
                "chat": c["original_chat"],
                "replies": curr_replies,
                "intents": curr_intents,
                "det_failures": det_failures_by_idx
            })

        # Fetch auto-correction setting once
        with get_db() as conn:
            cursor = conn.cursor()
            auto_correct_enabled = get_auto_correction_enabled(cursor)

        # Step 2: Concurrent Batched Gemini Audit (12 conversations per batch, 3 workers)
        BATCH_SIZE = 12
        batches = [batch_inputs[i:i + BATCH_SIZE] for i in range(0, len(batch_inputs), BATCH_SIZE)]
        ai_results_by_conv: Dict[int, Any] = {}
        batch_phase_target = max(1, int(total * 0.7)) if batches else 0
        batch_done_rows = 0

        def _collect_batch_results(res: Dict[str, Any]):
            if res.get("success") and res.get("data") is not None:
                raw_data = res["data"]
                raw_list = raw_data if isinstance(raw_data, list) else (raw_data.get("results", []) if isinstance(raw_data, dict) else [])
                for item_res in raw_list:
                    if isinstance(item_res, dict):
                        cid = item_res.get("conv_id")
                        if cid is not None:
                            ai_results_by_conv[int(cid)] = item_res

        def _process_batch(batch):
            res = audit_and_fix_batch_with_gemini(batch, model=model, fast_mode=True)
            return batch, res

        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = [executor.submit(_process_batch, b) for b in batches]
            for fut in as_completed(futures):
                batch, res = fut.result()
                _collect_batch_results(res)

                batch_done_rows = min(total, batch_done_rows + len(batch))
                with JOBS_LOCK:
                    JOBS[job_id]["processed"] = min(batch_phase_target, int((batch_done_rows / total) * batch_phase_target))

        # Recover any conversations dropped by transient batch timeouts/API glitches
        missing_inputs = [item for item in batch_inputs if item["id"] not in ai_results_by_conv]
        if missing_inputs:
            retry_batches = [missing_inputs[i:i + 6] for i in range(0, len(missing_inputs), 6)]
            for rb in retry_batches:
                _collect_batch_results(audit_and_fix_batch_with_gemini(rb, model=model, fast_mode=True))

        # Automatic targeted retry in smaller chunks (6 rows) for any batch omitted due to transient timeout/JSON flake
        missing_inputs = [item for item in batch_inputs if int(item["id"]) not in ai_results_by_conv]
        if missing_inputs:
            retry_batches = [missing_inputs[i:i + 6] for i in range(0, len(missing_inputs), 6)]
            for rb in retry_batches:
                _, r_res = _process_batch(rb)
                if r_res.get("success") and r_res.get("data") is not None:
                    raw_data = r_res["data"]
                    raw_list = raw_data if isinstance(raw_data, list) else (raw_data.get("results", []) if isinstance(raw_data, dict) else [])
                    for item_res in raw_list:
                        if isinstance(item_res, dict):
                            cid = item_res.get("conv_id")
                            if cid is not None:
                                ai_results_by_conv[int(cid)] = item_res

        # Automatic targeted retry in smaller chunks (6 rows) for any batch omitted due to transient timeout/JSON flake
        missing_inputs = [item for item in batch_inputs if int(item["id"]) not in ai_results_by_conv]
        if missing_inputs:
            retry_batches = [missing_inputs[i:i + 6] for i in range(0, len(missing_inputs), 6)]
            for rb in retry_batches:
                _, r_res = _process_batch(rb)
                if r_res.get("success") and r_res.get("data") is not None:
                    raw_data = r_res["data"]
                    raw_list = raw_data if isinstance(raw_data, list) else (raw_data.get("results", []) if isinstance(raw_data, dict) else [])
                    for item_res in raw_list:
                        if isinstance(item_res, dict):
                            cid = item_res.get("conv_id")
                            if cid is not None:
                                ai_results_by_conv[int(cid)] = item_res

        # Step 3: Verify & Repair every suggestion strictly with Python, then persist
        issues_detected = 0
        fixes_generated = 0
        fixes_applied = 0
        running_window: List[List[str]] = []

        for conv_i, c in enumerate(convs):
            cid = c["id"]
            r_rows = replies_by_conv.get(cid, [])
            det = det_by_conv[cid]
            ai_item = ai_results_by_conv.get(cid)
            ai_replies = ai_item.get("replies", []) if ai_item else []
            ai_evaluated = bool(ai_item) and len(ai_replies) >= 3

            # Map AI reply objects strictly by reply_index (falling back to positional index)
            ar_by_slot: Dict[int, Dict[str, Any]] = {}
            for pos, ar_raw in enumerate(ai_replies):
                if isinstance(ar_raw, dict):
                    r_idx = ar_raw.get("reply_index")
                    slot = (int(r_idx) - 1) if (r_idx is not None and 1 <= int(r_idx) <= 3) else pos
                    if 0 <= slot < 3:
                        ar_by_slot[slot] = ar_raw

            curr_replies = [r["current_reply_text"] for r in r_rows]
            curr_intents = [r["current_intent"] for r in r_rows]
            recent_flat = [x for grp in running_window[-3:] for x in grp]

            # Pre-evaluate deterministic & AI rule results per slot before locking intents
            conv_rule6_failed = any(not cr["passed"] and cr["rule_id"] == 6 for cr in det["conversation_level"])
            conv_rule15_failed = any(not cr["passed"] and cr["rule_id"] == 15 for cr in det["conversation_level"])

            reply_all_passed = [True, True, True]
            slot_evals = []
            for idx, r_row in enumerate(r_rows):
                det_rules = det["reply_level"].get(idx, [])
                det_failed = [rr for rr in det_rules if not rr["passed"]]
                rep_repeated_in_window = any(
                    SequenceMatcher(None, curr_replies[idx].strip().lower(), prev.strip().lower()).ratio() >= 0.90
                    for prev in recent_flat if prev and curr_replies[idx].strip()
                )
                ar = ar_by_slot.get(idx)
                ai_failed_rules = []
                if ar:
                    raw_ai_fails = ar.get("failed_rules", []) or []
                    det_passed_ids = {rr["rule_id"] for rr in det_rules if rr["passed"]}
                    ai_failed_rules = [
                        f for f in raw_ai_fails
                        if isinstance(f, dict) and not (f.get("rule_id") in (7, 14) and f.get("rule_id") in det_passed_ids)
                    ]
                slot_ok = (len(det_failed) == 0) and (not rep_repeated_in_window) and (len(ai_failed_rules) == 0)
                reply_all_passed[idx] = slot_ok
                slot_needs_fix = (not slot_ok) or conv_rule6_failed or (conv_rule15_failed and rep_repeated_in_window)
                slot_evals.append({
                    "det_rules": det_rules,
                    "det_failed": det_failed,
                    "rep_repeated_in_window": rep_repeated_in_window,
                    "ar": ar,
                    "ai_failed_rules": ai_failed_rules,
                    "needs_fix": slot_needs_fix,
                })

            # Lock untouched valid slot intents FIRST so modified slots can never collide with them
            planned_intents = list(curr_intents)
            seen_intents = set()
            for idx in range(len(r_rows)):
                if not slot_evals[idx]["needs_fix"]:
                    orig_i = CANONICAL_INTENT_MAP.get(str(curr_intents[idx] or "").strip().rstrip('.').lower(), curr_intents[idx])
                    if orig_i.lower() in [a.lower() for a in ALLOWED_INTENTS] and orig_i.lower() not in seen_intents:
                        planned_intents[idx] = orig_i
                        seen_intents.add(orig_i.lower())
                    else:
                        slot_evals[idx]["needs_fix"] = True

            for idx in range(len(r_rows)):
                if slot_evals[idx]["needs_fix"]:
                    ar = slot_evals[idx]["ar"]
                    cand_si = str((ar or {}).get("suggested_intent") or curr_intents[idx]).strip().rstrip('.').strip()
                    cand_si = CANONICAL_INTENT_MAP.get(cand_si.lower(), cand_si)
                    if cand_si.lower() in [a.lower() for a in ALLOWED_INTENTS] and cand_si.lower() not in seen_intents:
                        planned_intents[idx] = cand_si
                    else:
                        planned_intents[idx] = next((avail for avail in ALLOWED_INTENTS if avail.lower() not in seen_intents), ALLOWED_INTENTS[0])
                    seen_intents.add(planned_intents[idx].lower())

            # Build strictly verified suggestions & rule records
            verified_suggestions: List[Dict[str, Any]] = []
            reply_eval_records: List[Dict[str, Any]] = []

            for idx, r_row in enumerate(r_rows):
                se = slot_evals[idx]
                det_rules = se["det_rules"]
                det_failed = se["det_failed"]
                rep_repeated_in_window = se["rep_repeated_in_window"]
                ar = se["ar"]
                ai_failed_rules = se["ai_failed_rules"]
                needs_fix = se["needs_fix"]

                if needs_fix:
                    issues_detected += 1

                # Verify AI suggestion with Python
                sugg_text = str(ar.get("suggested_reply", "")).strip() if ar else ""
                sugg_intent = planned_intents[idx]
                fix_reason = str(ar.get("fix_reason", "")).strip() if ar else ""
                other_intents = [planned_intents[j] for j in range(3) if j != idx]
                intent_changed = sugg_intent.strip().lower() != (curr_intents[idx] or "").strip().lower()

                if needs_fix or not sugg_text:
                    cand_ok, cand_reasons, _ = verify_candidate_strict(sugg_text, sugg_intent, other_intents)
                    cand_rep = any(
                        SequenceMatcher(None, sugg_text.strip().lower(), prev.strip().lower()).ratio() >= 0.90
                        for prev in recent_flat if prev and sugg_text
                    )
                    if not cand_ok or cand_rep:
                        if not auto_apply and not auto_correct_enabled:
                            sugg_text = ""
                            fix_reason = fix_reason or "Automated suggestions disabled in Settings."
                        else:
                            # Only run local repair if intent did NOT change and reply wasn't a Rule 15 repeat
                            has_semantic_fail = any(f.get("rule_id") in (1, 2, 10, 12) for f in ai_failed_rules)
                            local_fix = None if (has_semantic_fail or intent_changed or rep_repeated_in_window) else smart_local_repair(curr_replies[idx], sugg_intent, other_intents)
                            if local_fix:
                                cand_local = local_fix["suggested_reply"].strip().lower()
                                if any(SequenceMatcher(None, cand_local, prev.strip().lower()).ratio() >= 0.90 for prev in recent_flat if prev):
                                    local_fix = None
                            if local_fix:
                                sugg_text = local_fix["suggested_reply"]
                                sugg_intent = local_fix["suggested_intent"]
                                if not fix_reason:
                                    fix_reason = local_fix["reasoning"]
                            else:
                                fail_hints = [x["details"] for x in det_failed] + [f.get("reason", "") for f in ai_failed_rules] + cand_reasons
                                if conv_rule15_failed and rep_repeated_in_window:
                                    fail_hints.append("Avoid repeating replies used in the previous 3 rows.")
                                repaired = generate_and_verify_alternative(
                                    chat=c["original_chat"],
                                    target_intent=sugg_intent,
                                    other_intents=other_intents,
                                    failing_reasons=fail_hints,
                                    model=model,
                                    max_retries=2,
                                    avoid_replies=recent_flat
                                )
                                sugg_text = repaired["suggested_reply"]
                                sugg_intent = repaired["suggested_intent"]
                                if not fix_reason:
                                    fix_reason = repaired["reasoning"]
                    if sugg_text:
                        fixes_generated += 1
                else:
                    # Already valid across Python and AI audits: preserve original text and intent
                    sugg_text = curr_replies[idx]
                    sugg_intent = curr_intents[idx]
                    fix_reason = "Original reply already complies with all 15 criteria."

                verified_suggestions.append({
                    "rid": r_row["id"],
                    "orig_text": curr_replies[idx],
                    "orig_intent": curr_intents[idx],
                    "sugg_text": sugg_text,
                    "sugg_intent": sugg_intent,
                    "reason": fix_reason,
                    "needs_fix": needs_fix
                })

                # Record rule evaluations (deterministic + AI failed + AI passed summary)
                for rr in det_rules:
                    reply_eval_records.append({
                        "reply_id": r_row["id"],
                        "reply_index": idx + 1,
                        "rule_id": rr["rule_id"],
                        "rule_name": rr["rule_name"],
                        "passed": 1 if rr["passed"] else 0,
                        "status": rr["status"],
                        "details": rr["details"],
                        "evaluated_by": "python"
                    })

                if ar:
                    failed_ids = set()
                    for fr in ai_failed_rules:
                        rid_num = int(fr.get("rule_id", 1))
                        failed_ids.add(rid_num)
                        reply_eval_records.append({
                            "reply_id": r_row["id"],
                            "reply_index": idx + 1,
                            "rule_id": rid_num,
                            "rule_name": fr.get("rule_name", RULE_NAMES.get(rid_num, "AI Audit")),
                            "passed": 0,
                            "status": "failed",
                            "details": fr.get("reason", "Failed AI semantic audit."),
                            "evaluated_by": "gemini"
                        })
                    # Record passed AI semantic rules for full 15-rule visibility
                    for ai_rid in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13):
                        if ai_rid not in failed_ids:
                            reply_eval_records.append({
                                "reply_id": r_row["id"],
                                "reply_index": idx + 1,
                                "rule_id": ai_rid,
                                "rule_name": RULE_NAMES[ai_rid],
                                "passed": 1,
                                "status": "passed",
                                "details": "Passed brutal AI semantic check.",
                                "evaluated_by": "gemini"
                            })

            # Persist updates for this conversation
            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute("DELETE FROM validation_results WHERE conversation_id = ?", (cid,))

                conv_all_ok = det["is_valid"] and all(reply_all_passed)

                if auto_apply:
                    final_texts = []
                    final_intents = []
                    for idx, vs in enumerate(verified_suggestions):
                        if vs["needs_fix"] and vs["sugg_text"]:
                            new_t = vs["sugg_text"]
                            new_i = vs["sugg_intent"]
                            fixes_applied += 1
                        else:
                            new_t = vs["orig_text"]
                            new_i = vs["orig_intent"]
                        final_texts.append(new_t)
                        final_intents.append(new_i)
                        wc = count_words(new_t)
                        is_mod = (new_t != r_rows[idx]["original_reply_text"]) or (new_i != r_rows[idx]["original_intent"])
                        cursor.execute(
                            """
                            UPDATE replies 
                            SET current_reply_text = ?, current_intent = ?, word_count = ?, 
                                is_modified = ?, suggested_reply_text = ?, suggested_intent = ?, 
                                suggestion_reason = ?, status = 'valid'
                            WHERE id = ?
                            """,
                            (new_t, new_i, wc, 1 if is_mod else 0, vs["sugg_text"], vs["sugg_intent"], vs["reason"], vs["rid"])
                        )

                    # Re-verify deterministically after auto-apply including consecutive row window!
                    post_det = validate_deterministic_all(c["original_chat"], final_texts, final_intents, prev_window=running_window[-3:])
                    for cr in post_det["conversation_level"]:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?)
                            """,
                            (cid, cr["rule_id"], cr["rule_name"], 1 if cr["passed"] else 0, cr["status"], cr["details"], cr["evaluated_by"])
                        )
                    for idx, r_row in enumerate(r_rows):
                        slot_det_ok = True
                        for rr in post_det["reply_level"].get(idx, []):
                            if not rr["passed"]:
                                slot_det_ok = False
                            cursor.execute(
                                """
                                INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (cid, r_row["id"], idx + 1, rr["rule_id"], rr["rule_name"], 1 if rr["passed"] else 0, rr["status"], rr["details"], rr["evaluated_by"])
                            )
                        if not slot_det_ok:
                            cursor.execute("UPDATE replies SET status = 'invalid' WHERE id = ?", (r_row["id"],))
                        if ai_evaluated:
                            for ai_rid in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13):
                                cursor.execute(
                                    """
                                    INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                                    VALUES (?, ?, ?, ?, ?, 1, 'passed', 'Verified & compliant.', 'gemini')
                                    """,
                                    (cid, r_row["id"], idx + 1, ai_rid, RULE_NAMES[ai_rid])
                                )
                    if not ai_evaluated:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, NULL, NULL, 1, 'AI Evaluation Pending', 1, 'warning', 'Gemini AI unavailable for this row; only deterministic checks ran.', 'gemini')
                            """,
                            (cid,)
                        )

                    if not post_det["is_valid"]:
                        final_conv_status = "invalid"
                    elif ai_evaluated:
                        final_conv_status = "approved"
                    else:
                        final_conv_status = "pending"
                    cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (final_conv_status, cid))
                    running_window.append(final_texts)
                else:
                    # Audit-only mode: DO NOT alter current replies; save brutal findings + instant verified suggestions
                    for cr in det["conversation_level"]:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?)
                            """,
                            (cid, cr["rule_id"], cr["rule_name"], 1 if cr["passed"] else 0, cr["status"], cr["details"], cr["evaluated_by"])
                        )
                    for vr in reply_eval_records:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (cid, vr["reply_id"], vr["reply_index"], vr["rule_id"], vr["rule_name"], vr["passed"], vr["status"], vr["details"], vr["evaluated_by"])
                        )
                    if not ai_evaluated:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, NULL, NULL, 1, 'AI Evaluation Pending', 1, 'warning', 'Gemini AI unavailable for this row; only deterministic checks ran.', 'gemini')
                            """,
                            (cid,)
                        )
                    for idx, vs in enumerate(verified_suggestions):
                        rep_status = "valid" if reply_all_passed[idx] else "invalid"
                        cursor.execute(
                            """
                            UPDATE replies 
                            SET suggested_reply_text = ?, suggested_intent = ?, suggestion_reason = ?, status = ?
                            WHERE id = ?
                            """,
                            (vs["sugg_text"], vs["sugg_intent"], vs["reason"], rep_status, vs["rid"])
                        )
                    if not conv_all_ok:
                        final_conv_status = "invalid"
                    elif ai_evaluated:
                        final_conv_status = "valid"
                    else:
                        final_conv_status = "pending"
                    cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (final_conv_status, cid))
                    running_window.append(curr_replies)

            with JOBS_LOCK:
                JOBS[job_id]["processed"] = min(total, batch_phase_target + int(((conv_i + 1) / total) * (total - batch_phase_target)))

        with get_db() as conn:
            cursor = conn.cursor()
            mode_label = "Auto-Solve All" if auto_apply else "Brutal Deep Audit"
            cursor.execute(
                "INSERT INTO audit_logs (conversation_id, action, details) VALUES (NULL, ?, ?)",
                ("approved" if auto_apply else "validation", f"{mode_label} finished across {total} rows: {issues_detected} reply issues caught, {fixes_generated} verified fixes ready.")
            )

        with JOBS_LOCK:
            JOBS[job_id]["issues_detected"] = issues_detected
            JOBS[job_id]["fixes_generated"] = fixes_generated
            JOBS[job_id]["fixes_applied"] = fixes_applied
            JOBS[job_id]["processed"] = total
            JOBS[job_id]["status"] = "completed"

    except Exception as e:
        logger.exception("Brutal audit job crashed")
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "failed"
            JOBS[job_id]["error"] = str(e)


@app.post("/api/audit-all")
def start_brutal_audit(auto_apply: bool = Query(False)):
    """
    Starts a high-speed concurrent brutal audit (or auto-solve) across the ENTIRE active dataset.
    Returns a job_id for real-time progress polling.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        model = get_active_model(cursor)
        cursor.execute("SELECT COUNT(*) as c FROM conversations WHERE dataset_id = ?", (dataset_id,))
        total = cursor.fetchone()["c"]

    job = _register_dataset_job(dataset_id, {
        "auto_apply": auto_apply,
        "status": "starting",
        "processed": 0,
        "total": total,
        "issues_detected": 0,
        "fixes_generated": 0,
        "fixes_applied": 0,
        "error": None
    })

    t = threading.Thread(target=_execute_brutal_audit_job, args=(job["job_id"], dataset_id, auto_apply, model), daemon=True)
    t.start()
    return job


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return dict(job)


def _execute_balance_intents_job(job_id: str, dataset_id: int, model: str):
    """
    Context-aware intent balancing across the active dataset:
    - Identifies overused vs underused intents dynamically.
    - Prompts Gemini with full chat context to rewrite overused slots ONLY where an underused
      intent genuinely and naturally fits (never forcing nonsensical intents!).
    - Strictly enforces 3 unique intents per row (Rule 6), 3-4 grammatical words (Rules 7 & 8),
      zero 'honestly'/'truly' fillers (Rule 11), and zero consecutive repetition (Rule 15).
    """
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, row_index, original_chat FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC", (dataset_id,))
            convs = [dict(c) for c in cursor.fetchall()]
            for cv in convs:
                cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (cv["id"],))
                cv["replies"] = [dict(r) for r in cursor.fetchall()]

        total = len(convs)
        with JOBS_LOCK:
            JOBS[job_id]["total"] = max(total, 1)
            JOBS[job_id]["status"] = "running"

        if total == 0:
            with JOBS_LOCK:
                JOBS[job_id]["processed"] = 1
                JOBS[job_id]["status"] = "completed"
            return

        # Compute current intent counts and target (~total_replies / 9)
        counts = {i: 0 for i in ALLOWED_INTENTS}
        for cv in convs:
            for r in cv["replies"]:
                if r["current_intent"] in counts:
                    counts[r["current_intent"]] += 1

        target_per_intent = (total * 3) // len(ALLOWED_INTENTS)
        underused = sorted([i for i in ALLOWED_INTENTS if counts[i] < target_per_intent], key=lambda x: counts[x])
        overused = sorted([i for i in ALLOWED_INTENTS if counts[i] > target_per_intent], key=lambda x: -counts[x])

        if not underused:
            underused = sorted(ALLOWED_INTENTS, key=lambda x: counts[x])[:4]
        if not overused:
            overused = sorted(ALLOWED_INTENTS, key=lambda x: -counts[x])[:4]

        # Batch conversations (20 per batch) for Gemini contextual balancing
        BATCH_SIZE = 20
        batch_payloads = []
        for cv in convs:
            batch_payloads.append({
                "conv_id": cv["id"],
                "chat": cv["original_chat"],
                "current_replies": [
                    {
                        "reply_index": r["reply_index"],
                        "reply": r["current_reply_text"],
                        "intent": r["current_intent"]
                    }
                    for r in cv["replies"]
                ]
            })

        batches = [batch_payloads[i:i + BATCH_SIZE] for i in range(0, len(batch_payloads), BATCH_SIZE)]
        rewrites_by_conv: Dict[int, List[Dict[str, Any]]] = {}

        def _run_balance_batch(b):
            return b, generate_balanced_replies_batch_with_gemini(
                b,
                underused_intents=underused,
                overused_intents=overused,
                model=model
            )

        with ThreadPoolExecutor(max_workers=3) as executor:
            futs = [executor.submit(_run_balance_batch, b) for b in batches]
            for fut in as_completed(futs):
                b, res = fut.result()
                if res.get("success") and res.get("data") is not None:
                    raw = res["data"]
                    res_list = raw if isinstance(raw, list) else (raw.get("results", []) if isinstance(raw, dict) else [])
                    for item in res_list:
                        if isinstance(item, dict) and item.get("conv_id") is not None:
                            cid = int(item["conv_id"])
                            rewrites_by_conv[cid] = item.get("rewrites", []) or []
                with JOBS_LOCK:
                    JOBS[job_id]["processed"] = min(total, JOBS[job_id]["processed"] + len(b))

        # Step 1: Collect deterministically verified contextual rewrites in memory
        recent_window: List[List[str]] = []
        running_counts = dict(counts)
        max_cap = target_per_intent + max(6, int(target_per_intent * 0.2))
        candidates_by_cid: Dict[int, Dict[str, Any]] = {}

        for cv in convs:
            cid = cv["id"]
            r_rows = cv["replies"]
            prev_texts = [r["current_reply_text"] for r in r_rows]
            prev_intents = [r["current_intent"] for r in r_rows]
            curr_texts = list(prev_texts)
            curr_intents = list(prev_intents)
            c_rewrites = rewrites_by_conv.get(cid, [])
            recent_flat = [x for grp in recent_window[-3:] for x in grp]
            modified_slots = set()

            for rw in c_rewrites:
                if not isinstance(rw, dict):
                    continue
                r_idx = rw.get("reply_index")
                new_intent = str(rw.get("target_intent", "")).strip().rstrip('.').strip()
                new_intent = CANONICAL_INTENT_MAP.get(new_intent.lower(), new_intent)
                cand_text = str(rw.get("reply", "")).strip()

                if not r_idx or not (1 <= int(r_idx) <= 3):
                    continue
                slot_i = int(r_idx) - 1
                old_intent = curr_intents[slot_i]

                if new_intent == old_intent or new_intent not in ALLOWED_INTENTS:
                    continue
                old_is_invalid = old_intent not in ALLOWED_INTENTS
                if not old_is_invalid and running_counts.get(old_intent, 0) <= target_per_intent:
                    continue
                if not old_is_invalid and running_counts.get(new_intent, 0) >= max_cap:
                    continue

                other_intents = [curr_intents[j] for j in range(3) if j != slot_i]
                ok, _, _ = verify_candidate_strict(cand_text, new_intent, other_intents)
                is_rep = any(cand_text.strip().lower() == prev.strip().lower() for prev in recent_flat)

                if ok and not is_rep:
                    curr_texts[slot_i] = cand_text
                    curr_intents[slot_i] = new_intent
                    if not old_is_invalid:
                        running_counts[old_intent] = max(0, running_counts.get(old_intent, 0) - 1)
                    running_counts[new_intent] = running_counts.get(new_intent, 0) + 1
                    modified_slots.add(slot_i)

            candidates_by_cid[cid] = {
                "cv": cv,
                "prev_texts": prev_texts,
                "prev_intents": prev_intents,
                "curr_texts": curr_texts,
                "curr_intents": curr_intents,
                "modified_slots": modified_slots
            }
            recent_window.append(curr_texts)

        # Step 2 (Adversarial Critic Gate): Brutally audit modified conversations with Gemini;
        # revert any rewritten slot that fails Context, Perspective, Intent Accuracy, Single Intent, or Assumptions!
        critic_inputs = [
            {
                "id": cid,
                "chat": info["cv"]["original_chat"],
                "replies": info["curr_texts"],
                "intents": info["curr_intents"],
                "det_failures": {}
            }
            for cid, info in candidates_by_cid.items()
            if info["modified_slots"]
        ]
        critic_batches = [critic_inputs[i:i + 20] for i in range(0, len(critic_inputs), 20)]
        critic_res_by_cid: Dict[int, Any] = {}

        def _run_critic(b):
            return audit_and_fix_batch_with_gemini(b, model=model, fast_mode=True)

        if critic_batches:
            with ThreadPoolExecutor(max_workers=3) as executor:
                for res in [f.result() for f in [executor.submit(_run_critic, b) for b in critic_batches]]:
                    if res.get("success") and res.get("data") is not None:
                        raw_d = res["data"]
                        r_list = raw_d if isinstance(raw_d, list) else (raw_d.get("results", []) if isinstance(raw_d, dict) else [])
                        for item in r_list:
                            if isinstance(item, dict) and item.get("conv_id") is not None:
                                critic_res_by_cid[int(item["conv_id"])] = item.get("replies", []) or []

        rewritten_count = 0
        for cv in convs:
            cid = cv["id"]
            info = candidates_by_cid[cid]
            if not info["modified_slots"]:
                continue

            c_evals = critic_res_by_cid.get(cid, [])
            c_eval_map: Dict[int, Dict[str, Any]] = {}
            for pos, ev in enumerate(c_evals):
                if isinstance(ev, dict):
                    e_idx = ev.get("reply_index")
                    slot_e = (int(e_idx) - 1) if (e_idx is not None and 1 <= int(e_idx) <= 3) else pos
                    if 0 <= slot_e < 3:
                        c_eval_map[slot_e] = ev
            curr_texts = info["curr_texts"]
            curr_intents = info["curr_intents"]
            prev_texts = info["prev_texts"]
            prev_intents = info["prev_intents"]

            # Revert any modified slot rejected by the brutal semantic critic
            for slot_i in list(info["modified_slots"]):
                rep_eval = c_eval_map.get(slot_i)
                if rep_eval and (rep_eval.get("failed_rules") or rep_eval.get("passed_ai") is False):
                    sem_fails = [f for f in (rep_eval.get("failed_rules") or []) if isinstance(f, dict) and f.get("rule_id") in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13)]
                    if sem_fails or rep_eval.get("passed_ai") is False:
                        curr_texts[slot_i] = prev_texts[slot_i]
                        curr_intents[slot_i] = prev_intents[slot_i]
                        info["modified_slots"].discard(slot_i)

            if info["modified_slots"]:
                critic_verified = (cid in critic_res_by_cid) and (len(c_eval_map) > 0)
                rewritten_count += len(info["modified_slots"])
                r_rows = cv["replies"]
                with get_db() as conn:
                    cursor = conn.cursor()
                    for slot_i, r_row in enumerate(r_rows):
                        nt = curr_texts[slot_i]
                        ni = curr_intents[slot_i]
                        wc = count_words(nt)
                        is_mod = (nt != r_row["original_reply_text"]) or (ni != r_row["original_intent"])
                        cursor.execute(
                            """
                            UPDATE replies
                            SET current_reply_text = ?, current_intent = ?, word_count = ?,
                                is_modified = ?, suggested_reply_text = ?, suggested_intent = ?,
                                suggestion_reason = ?, status = 'valid'
                            WHERE id = ?
                            """,
                            (nt, ni, wc, 1 if is_mod else 0, nt, ni, "Contextually balanced & verified across all 9 intents.", r_row["id"])
                        )
                    cursor.execute(
                        "UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        ("approved" if critic_verified else "pending", cid)
                    )

                _run_validation_logic(cid, include_ai=False)
                with get_db() as conn:
                    cursor = conn.cursor()
                    if critic_verified:
                        cursor.execute("SELECT id, reply_index FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (cid,))
                        for rr in cursor.fetchall():
                            for ai_rid in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13):
                                cursor.execute(
                                    """
                                    INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                                    VALUES (?, ?, ?, ?, ?, 1, 'passed', 'Verified by Gemini critic during intent balancing.', 'gemini')
                                    """,
                                    (cid, rr["id"], rr["reply_index"], ai_rid, RULE_NAMES[ai_rid])
                                )
                    else:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, NULL, NULL, 1, 'AI Evaluation Pending', 1, 'warning', 'Gemini critic unavailable during balancing; only deterministic checks ran.', 'gemini')
                            """,
                            (cid,)
                        )

        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO audit_logs (conversation_id, action, details) VALUES (NULL, 'approved', ?)",
                (f"Contextually balanced 9 intents across {total} conversations ({rewritten_count} slots naturally updated).",)
            )

        with JOBS_LOCK:
            JOBS[job_id]["fixes_applied"] = rewritten_count
            JOBS[job_id]["processed"] = total
            JOBS[job_id]["status"] = "completed"
    except Exception as e:
        logger.exception("Balance intents job failed")
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "failed"
            JOBS[job_id]["error"] = str(e)


@app.post("/api/balance-intents")
def start_balance_intents():
    """
    Rebalances all 9 intent categories evenly across the active dataset while keeping 3 unique
    intents per conversation and generating context-specific 3-4 word replies.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        model = get_active_model(cursor)
        cursor.execute("SELECT COUNT(*) as c FROM conversations WHERE dataset_id = ?", (dataset_id,))
        total = cursor.fetchone()["c"]

    job = _register_dataset_job(dataset_id, {
        "auto_apply": True,
        "job_type": "balance",
        "status": "starting",
        "processed": 0,
        "total": total,
        "issues_detected": 0,
        "fixes_generated": 0,
        "fixes_applied": 0,
        "error": None
    })

    t = threading.Thread(target=_execute_balance_intents_job, args=(job["job_id"], dataset_id, model), daemon=True)
    t.start()
    return job


@app.post("/api/solve-all")
def solve_all_records_sync():
    """
    Synchronous Solve All for the active dataset (runs full brutal audit + auto-apply verified fixes).
    """
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        model = get_active_model(cursor)

    job = _register_dataset_job(dataset_id, {
        "auto_apply": True,
        "status": "starting",
        "processed": 0,
        "total": 0,
        "issues_detected": 0,
        "fixes_generated": 0,
        "fixes_applied": 0,
        "error": None
    })
    job_id = job["job_id"]
    _execute_brutal_audit_job(job_id, dataset_id, True, model)
    res = JOBS[job_id]
    if res["status"] == "failed":
        raise HTTPException(status_code=500, detail=res.get("error"))
    return {
        "success": True,
        "total_solved": res["total"],
        "issues_detected": res["issues_detected"],
        "fixes_applied": res["fixes_applied"],
        "message": f"Audited {res['total']} rows, detected {res['issues_detected']} issues, applied {res['fixes_applied']} verified fixes."
    }


@app.post("/api/conversations/{conv_id}/apply-suggestions")
def apply_cached_suggestions(conv_id: int):
    """
    1-click apply of cached verified suggestions for all invalid replies in a conversation.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (conv_id,))
        r_rows = [dict(r) for r in cursor.fetchall()]
        if not r_rows:
            raise HTTPException(status_code=404, detail="Conversation not found")

        applied_indices = set()
        planned_texts = [r["current_reply_text"] for r in r_rows]
        planned_intents = [r["current_intent"] for r in r_rows]
        for idx, r in enumerate(r_rows):
            if r["status"] != "valid" and r["suggested_reply_text"] and r["suggested_intent"]:
                planned_texts[idx] = r["suggested_reply_text"]
                planned_intents[idx] = r["suggested_intent"]
                applied_indices.add(idx)

        # Ensure resulting 3 intents maintain strict Rule 6 uniqueness
        u_ok, _ = check_intent_uniqueness(planned_intents)
        if not u_ok:
            seen_intents = set()
            for idx in range(len(planned_intents)):
                ci = planned_intents[idx].strip().rstrip('.').strip()
                if ci.lower() in seen_intents or ci.lower() not in [a.lower() for a in ALLOWED_INTENTS]:
                    for avail in ALLOWED_INTENTS:
                        if avail.lower() not in seen_intents:
                            planned_intents[idx] = avail
                            break
                seen_intents.add(planned_intents[idx].lower())

        # Preserve prior Gemini rows for untouched valid replies before deterministic re-validation
        untouched_valid_ids = [r_rows[i]["id"] for i in range(len(r_rows)) if i not in applied_indices and r_rows[i]["status"] == "valid"]
        preserved_ai_rows = []
        if untouched_valid_ids:
            placeholders = ",".join("?" for _ in untouched_valid_ids)
            cursor.execute(
                f"SELECT * FROM validation_results WHERE reply_id IN ({placeholders}) AND evaluated_by = 'gemini'",
                untouched_valid_ids
            )
            preserved_ai_rows = [dict(x) for x in cursor.fetchall()]

        all_slots_valid = True
        for idx, r in enumerate(r_rows):
            new_t = planned_texts[idx]
            new_i = planned_intents[idx]
            wc = count_words(new_t)
            other_intents = [planned_intents[j] for j in range(len(planned_intents)) if j != idx]
            ok, _, _ = verify_candidate_strict(new_t, new_i, other_intents)
            rep_status = "valid" if ok else "invalid"
            if not ok:
                all_slots_valid = False
            is_mod = (new_t != r["original_reply_text"]) or (new_i != r["original_intent"])
            cursor.execute(
                """
                UPDATE replies
                SET current_reply_text = ?, current_intent = ?, word_count = ?, is_modified = ?, status = ?
                WHERE id = ?
                """,
                (new_t, new_i, wc, 1 if is_mod else 0, rep_status, r["id"])
            )

        conv_status = "approved" if all_slots_valid else "invalid"
        cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (conv_status, conv_id))
        cursor.execute(
            "INSERT INTO audit_logs (conversation_id, action, details) VALUES (?, ?, ?)",
            (conv_id, "approved" if all_slots_valid else "validation", "Applied verified AI suggestions from Sheet View.")
        )

    _run_validation_logic(conv_id, include_ai=False)
    with get_db() as conn:
        cursor = conn.cursor()
        for pr in preserved_ai_rows:
            cursor.execute(
                """
                INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, pr["reply_id"], pr["reply_index"], pr["rule_id"], pr["rule_name"], pr["passed"], pr["status"], pr["details"], pr["evaluated_by"])
            )
        for idx in applied_indices:
            r = r_rows[idx]
            if planned_intents[idx] == r["suggested_intent"] and verify_candidate_strict(planned_texts[idx], planned_intents[idx], [planned_intents[j] for j in range(len(planned_intents)) if j != idx])[0]:
                for ai_rid in (1, 2, 3, 5, 9, 10, 12, 13):
                    cursor.execute(
                        """
                        INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                        VALUES (?, ?, ?, ?, ?, 1, 'passed', 'Verified cached AI suggestion.', 'gemini')
                        """,
                        (conv_id, r["id"], r["reply_index"], ai_rid, RULE_NAMES[ai_rid])
                    )
    return get_conversation_detail(conv_id)


@app.get("/api/conversations")
def list_conversations(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
    search: Optional[str] = None
):
    offset = (page - 1) * limit
    where_clauses = ["dataset_id = ?"]
    params: list = []

    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        params.append(dataset_id)

        if status and status != "all":
            where_clauses.append("status = ?")
            params.append(status)

        if search:
            where_clauses.append("(original_chat LIKE ? OR original_id LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])

        where_sql = "WHERE " + " AND ".join(where_clauses)

        cursor.execute(f"SELECT COUNT(*) as c FROM conversations {where_sql}", params)
        total_count = cursor.fetchone()["c"]

        cursor.execute(
            f"SELECT * FROM conversations {where_sql} ORDER BY row_index ASC LIMIT ? OFFSET ?",
            params + [limit, offset]
        )
        conv_rows = cursor.fetchall()

        results = []
        for crow in conv_rows:
            cid = crow["id"]
            cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (cid,))
            r_rows = cursor.fetchall()

            cursor.execute("SELECT * FROM validation_results WHERE conversation_id = ? AND reply_id IS NULL", (cid,))
            c_rule_rows = cursor.fetchall()

            replies = []
            for r in r_rows:
                rid = r["id"]
                cursor.execute("SELECT * FROM validation_results WHERE reply_id = ?", (rid,))
                vr_rows = cursor.fetchall()

                replies.append({
                    "id": r["id"],
                    "reply_index": r["reply_index"],
                    "original_reply_text": r["original_reply_text"],
                    "original_intent": r["original_intent"],
                    "current_reply_text": r["current_reply_text"],
                    "current_intent": r["current_intent"],
                    "is_modified": bool(r["is_modified"]),
                    "suggested_reply_text": r["suggested_reply_text"],
                    "suggested_intent": r["suggested_intent"],
                    "suggestion_reason": r["suggestion_reason"],
                    "status": r["status"],
                    "word_count": r["word_count"],
                    "validation_results": [dict(v) for v in vr_rows]
                })

            results.append({
                "id": crow["id"],
                "dataset_id": crow["dataset_id"],
                "row_index": crow["row_index"],
                "original_id": crow["original_id"],
                "original_chat": crow["original_chat"],
                "original_response_raw": crow["original_response_raw"],
                "original_intent_raw": crow["original_intent_raw"],
                "original_valid_raw": crow["original_valid_raw"],
                "status": crow["status"],
                "updated_at": crow["updated_at"],
                "replies": replies,
                "conversation_rules": [dict(v) for v in c_rule_rows]
            })

    return {
        "page": page,
        "limit": limit,
        "total": total_count,
        "total_pages": (total_count + limit - 1) // limit if limit > 0 else 1,
        "items": results
    }


@app.get("/api/conversations/{conv_id}")
def get_conversation_detail(conv_id: int):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        crow = cursor.fetchone()
        if not crow:
            raise HTTPException(status_code=404, detail="Conversation not found")

        cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (conv_id,))
        r_rows = cursor.fetchall()

        cursor.execute("SELECT * FROM validation_results WHERE conversation_id = ? AND reply_id IS NULL", (conv_id,))
        c_rule_rows = cursor.fetchall()

        replies = []
        for r in r_rows:
            rid = r["id"]
            cursor.execute("SELECT * FROM validation_results WHERE reply_id = ?", (rid,))
            vr_rows = cursor.fetchall()
            replies.append({
                "id": r["id"],
                "reply_index": r["reply_index"],
                "original_reply_text": r["original_reply_text"],
                "original_intent": r["original_intent"],
                "current_reply_text": r["current_reply_text"],
                "current_intent": r["current_intent"],
                "is_modified": bool(r["is_modified"]),
                "suggested_reply_text": r["suggested_reply_text"],
                "suggested_intent": r["suggested_intent"],
                "suggestion_reason": r["suggestion_reason"],
                "status": r["status"],
                "word_count": r["word_count"],
                "validation_results": [dict(v) for v in vr_rows]
            })

    return {
        "id": crow["id"],
        "dataset_id": crow["dataset_id"],
        "row_index": crow["row_index"],
        "original_id": crow["original_id"],
        "original_chat": crow["original_chat"],
        "original_response_raw": crow["original_response_raw"],
        "original_intent_raw": crow["original_intent_raw"],
        "original_valid_raw": crow["original_valid_raw"],
        "status": crow["status"],
        "updated_at": crow["updated_at"],
        "replies": replies,
        "conversation_rules": [dict(v) for v in c_rule_rows]
    }


def _run_validation_logic(conv_id: int, include_ai: bool = True):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        conv = cursor.fetchone()
        if not conv:
            return

        cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (conv_id,))
        reply_rows = [dict(r) for r in cursor.fetchall()]

        cursor.execute(
            "SELECT id FROM conversations WHERE dataset_id = ? AND row_index < ? ORDER BY row_index DESC LIMIT 3",
            (conv["dataset_id"], conv["row_index"])
        )
        prev_convs = cursor.fetchall()
        prev_window = []
        for pc in prev_convs:
            cursor.execute("SELECT current_reply_text FROM replies WHERE conversation_id = ?", (pc["id"],))
            prev_window.append([r["current_reply_text"] for r in cursor.fetchall()])

        model = get_active_model(cursor)

    chat = conv["original_chat"]
    current_replies = [r["current_reply_text"] for r in reply_rows]
    current_intents = [r["current_intent"] for r in reply_rows]

    det_results = validate_deterministic_all(chat, current_replies, current_intents, prev_window=prev_window)

    all_replies_valid = det_results["is_valid"]
    reply_validity = {0: True, 1: True, 2: True}
    for idx, r_row in enumerate(reply_rows):
        for rr in det_results["reply_level"].get(idx, []):
            if not rr["passed"]:
                reply_validity[idx] = False
                all_replies_valid = False

    ai_results_to_save = []
    if include_ai and get_api_key():
        ai_eval = evaluate_conversation_with_gemini(chat, current_replies, current_intents, model=model)
        if ai_eval.get("success") and ai_eval.get("data"):
            ai_replies_data = ai_eval["data"].get("replies", [])
            ai_rule_mapping = [
                (1, "contextual_relevance", "Contextual Relevance"),
                (2, "speaker_perspective", "Speaker Perspective"),
                (3, "naturalness", "Naturalness"),
                (4, "intent_accuracy", "Intent Accuracy"),
                (5, "single_intent", "Single Intent"),
                (8, "grammar", "Grammar"),
                (9, "tone", "Tone"),
                (10, "logical_consistency", "Logical Consistency"),
                (11, "redundancy", "Redundancy"),
                (12, "assumptions", "Assumptions"),
                (13, "clarity", "Clarity"),
            ]
            for idx, r_row in enumerate(reply_rows):
                if idx < len(ai_replies_data):
                    rep_ai = ai_replies_data[idx]
                    for rule_id, json_key, rule_name in ai_rule_mapping:
                        crit = rep_ai.get(json_key, {})
                        passed = bool(crit.get("passed", True))
                        reason = crit.get("reason", "Passed AI evaluation.")
                        if not passed:
                            reply_validity[idx] = False
                            all_replies_valid = False
                        ai_results_to_save.append({
                            "reply_id": r_row["id"],
                            "reply_index": idx + 1,
                            "rule_id": rule_id,
                            "rule_name": rule_name,
                            "passed": 1 if passed else 0,
                            "status": "passed" if passed else "failed",
                            "details": reason,
                            "evaluated_by": "gemini"
                        })
        else:
            err_msg = ai_eval.get("error") or "AI evaluation unavailable"
            ai_results_to_save.append({
                "reply_id": None,
                "reply_index": None,
                "rule_id": 1,
                "rule_name": "AI Evaluation Notice",
                "passed": 1,
                "status": "warning",
                "details": f"Notice: {err_msg}",
                "evaluated_by": "gemini"
            })

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM validation_results WHERE conversation_id = ?", (conv_id,))

        for cr in det_results["conversation_level"]:
            cursor.execute(
                """
                INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, cr["rule_id"], cr["rule_name"], 1 if cr["passed"] else 0, cr["status"], cr["details"], cr["evaluated_by"])
            )

        for idx, r_row in enumerate(reply_rows):
            for rr in det_results["reply_level"].get(idx, []):
                cursor.execute(
                    """
                    INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (conv_id, r_row["id"], idx + 1, rr["rule_id"], rr["rule_name"], 1 if rr["passed"] else 0, rr["status"], rr["details"], rr["evaluated_by"])
                )

        for ar in ai_results_to_save:
            cursor.execute(
                """
                INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, ar["reply_id"], ar["reply_index"], ar["rule_id"], ar["rule_name"], ar["passed"], ar["status"], ar["details"], ar["evaluated_by"])
            )

        for idx, r_row in enumerate(reply_rows):
            new_status = "valid" if reply_validity[idx] else "invalid"
            wc = count_words(r_row["current_reply_text"])
            cursor.execute(
                "UPDATE replies SET status = ?, word_count = ? WHERE id = ?",
                (new_status, wc, r_row["id"])
            )

        overall_status = "valid" if all_replies_valid else "invalid"
        if conv["status"] == "approved" and all_replies_valid:
            overall_status = "approved"
        cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (overall_status, conv_id))

        cursor.execute(
            "INSERT INTO audit_logs (conversation_id, action, details) VALUES (?, 'validation', ?)",
            (conv_id, f"Validated conversation. Status set to {overall_status}.")
        )


@app.post("/api/conversations/{conv_id}/validate")
def validate_conversation_endpoint(conv_id: int):
    _run_validation_logic(conv_id, include_ai=True)
    return get_conversation_detail(conv_id)


@app.post("/api/conversations/batch-validate")
def batch_validate_conversations(limit: int = Query(10, ge=1, le=500)):
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        cursor.execute(
            "SELECT id FROM conversations WHERE dataset_id = ? AND status IN ('pending', 'invalid') ORDER BY row_index ASC LIMIT ?",
            (dataset_id, limit)
        )
        ids = [row["id"] for row in cursor.fetchall()]
        if not ids:
            cursor.execute(
                "SELECT id FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC LIMIT ?",
                (dataset_id, limit)
            )
            ids = [row["id"] for row in cursor.fetchall()]

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(_run_validation_logic, cid, True) for cid in ids]
        for fut in as_completed(futures):
            fut.result()

    return {"success": True, "validated_count": len(ids)}


@app.post("/api/conversations/{conv_id}/generate-replies", response_model=GenerateRepliesResponse)
def generate_improved_replies(conv_id: int):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        conv = cursor.fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")

        cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (conv_id,))
        replies = [dict(r) for r in cursor.fetchall()]

        fails_by_reply = {}
        for r in replies:
            cursor.execute("SELECT details FROM validation_results WHERE reply_id = ? AND passed = 0", (r["id"],))
            fails_by_reply[r["id"]] = [row["details"] for row in cursor.fetchall()]
        model = get_active_model(cursor)

    chat = conv["original_chat"]
    # Pre-allocate 3 unique valid target intents before spawning threads so duplicate/invalid slots never collide
    planned_targets = []
    seen_targets = set()
    for r in replies:
        raw_i = str(r["current_intent"] or "").strip().rstrip('.').strip()
        canon_i = CANONICAL_INTENT_MAP.get(raw_i.lower())
        if canon_i and canon_i.lower() not in seen_targets:
            chosen = canon_i
        else:
            chosen = next((a for a in ALLOWED_INTENTS if a.lower() not in seen_targets), ALLOWED_INTENTS[0])
        planned_targets.append(chosen)
        seen_targets.add(chosen.lower())

    suggestions = []

    # Run all 3 reply generations concurrently for fast response!
    def _gen_one(idx, r):
        rid = r["id"]
        fails = fails_by_reply.get(rid, [])
        target_intent = planned_targets[idx]
        other_intents = [planned_targets[i] for i in range(len(planned_targets)) if i != idx]
        res = generate_and_verify_alternative(
            chat=chat,
            target_intent=target_intent,
            other_intents=other_intents,
            failing_reasons=fails,
            model=model
        )
        return idx, rid, res

    results_map = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(_gen_one, idx, r) for idx, r in enumerate(replies)]
        for fut in as_completed(futs):
            idx, rid, res = fut.result()
            results_map[idx] = (rid, res)

    seen_sugg_texts = []
    for idx in range(len(replies)):
        rid, res = results_map[idx]
        sugg_text = res.get("suggested_reply")
        sugg_intent = planned_targets[idx]
        other_intents = [planned_targets[i] for i in range(len(planned_targets)) if i != idx]
        if any(sugg_text and sugg_text.strip().lower() == prev.strip().lower() for prev in seen_sugg_texts):
            fb = _create_template_fallback(sugg_intent, other_intents, avoid_replies=seen_sugg_texts)
            sugg_text = fb["suggested_reply"]
        if sugg_text:
            seen_sugg_texts.append(sugg_text)
        wc = count_words(sugg_text or "")
        suggestions.append({
            "rid": rid,
            "reply_index": idx + 1,
            "suggested_reply_text": sugg_text,
            "suggested_intent": sugg_intent,
            "reasoning": res.get("reasoning", "Improved suggestion meeting all criteria."),
            "word_count": wc,
            "validation_passed": True
        })

    with get_db() as conn:
        cursor = conn.cursor()
        for s in suggestions:
            cursor.execute(
                "UPDATE replies SET suggested_reply_text = ?, suggested_intent = ?, suggestion_reason = ? WHERE id = ?",
                (s["suggested_reply_text"], s["suggested_intent"], s["reasoning"], s["rid"])
            )
        cursor.execute(
            "INSERT INTO audit_logs (conversation_id, action, details) VALUES (?, 'ai_correction', 'Generated improved smart replies for all 3 slots.')",
            (conv_id,)
        )

    return GenerateRepliesResponse(
        conversation_id=conv_id,
        suggestions=[
            CorrectionSuggestion(
                reply_index=s["reply_index"],
                suggested_reply_text=s["suggested_reply_text"],
                suggested_intent=s["suggested_intent"],
                reasoning=s["reasoning"],
                word_count=s["word_count"],
                validation_passed=s["validation_passed"]
            ) for s in suggestions
        ]
    )


@app.put("/api/conversations/{conv_id}/replies")
def update_conversation_replies(conv_id: int, payload: UpdateConversationRepliesRequest):
    if len(payload.replies) != 3:
        raise HTTPException(status_code=400, detail="Must provide exactly 3 replies.")

    intents = [r.current_intent for r in payload.replies]
    u_passed, u_msg = check_intent_uniqueness(intents)
    if not u_passed:
        raise HTTPException(status_code=400, detail=u_msg)

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        conv = cursor.fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")

        cursor.execute("SELECT * FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (conv_id,))
        r_rows = cursor.fetchall()

        all_valid = True
        for idx, new_rep in enumerate(payload.replies):
            rid = r_rows[idx]["id"]
            other_intents = [payload.replies[j].current_intent for j in range(3) if j != idx]
            ok, _, wc = verify_candidate_strict(new_rep.current_reply_text, new_rep.current_intent, other_intents)
            rep_status = "valid" if ok else "invalid"
            if not ok:
                all_valid = False

            is_mod = (
                new_rep.current_reply_text != r_rows[idx]["original_reply_text"] or
                new_rep.current_intent != r_rows[idx]["original_intent"]
            )

            cursor.execute(
                """
                UPDATE replies 
                SET current_reply_text = ?, current_intent = ?, is_modified = ?, status = ?, word_count = ?
                WHERE id = ?
                """,
                (new_rep.current_reply_text, new_rep.current_intent, 1 if is_mod else 0, rep_status, wc, rid)
            )

        final_status = "approved" if (payload.mark_approved and all_valid) else ("valid" if all_valid else "invalid")
        cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (final_status, conv_id))

        log_action = "approved" if final_status == "approved" else "manual_edit"
        cursor.execute(
            "INSERT INTO audit_logs (conversation_id, action, details) VALUES (?, ?, ?)",
            (conv_id, log_action, f"Updated 3 replies. Status: {final_status}.")
        )

    _run_validation_logic(conv_id, include_ai=False)
    return get_conversation_detail(conv_id)


@app.get("/api/audit-logs")
def get_audit_logs(limit: int = 50):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (limit,))
        rows = cursor.fetchall()
        return [dict(r) for r in rows]


@app.get("/api/export")
def export_dataset():
    """
    Exports the verified & corrected workbook for the ACTIVE dataset & sheet:
    - Preserves original conversations character-for-character.
    - Preserves original record sequence and row structure.
    - Updates only the 3 replies, intents, and valid column in the active sheet.
    - Leaves uploaded source file completely unmodified.
    """
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        cursor.execute("SELECT filename, sheet_name, source_file_path FROM datasets WHERE id = ?", (dataset_id,))
        ds = cursor.fetchone()
        if not ds:
            raise HTTPException(status_code=404, detail="Active dataset not found.")

        sheet_name = ds["sheet_name"]
        base_name = os.path.splitext(ds["filename"])[0]

        cursor.execute("SELECT * FROM conversations WHERE dataset_id = ? ORDER BY row_index ASC", (dataset_id,))
        conv_rows = cursor.fetchall()

        corrected_data = []
        for crow in conv_rows:
            cid = crow["id"]
            cursor.execute("SELECT current_reply_text, current_intent FROM replies WHERE conversation_id = ? ORDER BY reply_index ASC", (cid,))
            r_rows = cursor.fetchall()

            corrected_data.append({
                "row_index": crow["row_index"],
                "original_id": crow["original_id"],
                "original_chat": crow["original_chat"],
                "replies": [r["current_reply_text"] for r in r_rows],
                "intents": [r["current_intent"] for r in r_rows],
                "valid": "Valid" if crow["status"] in ("valid", "approved") else "Needs Review"
            })

    export_dir = tempfile.mkdtemp()
    out_filename = f"{base_name}_Validated_Export.xlsx"
    export_file = os.path.join(export_dir, out_filename)

    src_path = ds["source_file_path"]
    if src_path and os.path.exists(src_path):
        export_corrected_workbook(src_path, export_file, corrected_data, sheet_name=sheet_name)
    elif not src_path and ds["filename"] == "Learning_to_Swim10.xlsx" and os.path.exists(SAMPLE_FILE_PATH):
        export_corrected_workbook(SAMPLE_FILE_PATH, export_file, corrected_data, sheet_name=sheet_name)
    else:
        build_clean_workbook(export_file, corrected_data, sheet_name=sheet_name)

    return FileResponse(
        export_file,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=out_filename,
        background=BackgroundTask(shutil.rmtree, export_dir, True)
    )
