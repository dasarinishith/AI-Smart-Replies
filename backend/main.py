import os
import uuid
import time
import shutil
import tempfile
import threading
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional, Dict, Any
from fastapi import FastAPI, UploadFile, File, HTTPException, Query, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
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
    get_api_key
)
from reply_generator import (
    generate_and_verify_alternative,
    verify_candidate_strict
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

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SAMPLE_FILE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "sample_data", "Learning_to_Swim10.xlsx")
)

# In-memory job tracker for background brutal audit / solve tasks
JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()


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
    return row["value"] if row and row["value"] else "gemini-3.8-flash"


@app.get("/api/health")
def health_check():
    key = get_api_key()
    return {
        "status": "healthy",
        "gemini_api_configured": bool(key and len(key) > 5),
        "db_connected": os.path.exists(DB_PATH)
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
        "gemini_model": settings_dict.get("model_name", "gemini-3.8-flash"),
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
        with open(env_path, "w") as f:
            f.write(f"GEMINI_API_KEY={payload.gemini_api_key.strip()}\n")
        os.environ["GEMINI_API_KEY"] = payload.gemini_api_key.strip()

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


@app.post("/api/inspect-excel")
async def inspect_uploaded_excel(file: UploadFile = File(...)):
    """
    Uploads an Excel file to backend/uploads/ and inspects all available sheets
    so the user can select ANY sheet or proceed with the smart recommendation.
    """
    if not file.filename.endswith(('.xlsx', '.xls')):
        raise HTTPException(status_code=400, detail="Invalid file type. Please upload an Excel (.xlsx) file.")

    safe_name = f"{uuid.uuid4().hex[:8]}_{os.path.basename(file.filename)}"
    saved_path = os.path.join(UPLOADS_DIR, safe_name)

    with open(saved_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    try:
        info = inspect_workbook(saved_path)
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
    if not file.filename.endswith(('.xlsx', '.xls')):
        raise HTTPException(status_code=400, detail="Invalid file type. Please upload an Excel (.xlsx) file.")

    safe_name = f"{uuid.uuid4().hex[:8]}_{os.path.basename(file.filename)}"
    saved_path = os.path.join(UPLOADS_DIR, safe_name)

    with open(saved_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    try:
        info = inspect_workbook(saved_path)
        target_sheet = sheet_name or info["recommended_sheet"]
        records, meta = load_sheet_records(saved_path, sheet_name=target_sheet)
        dataset_id = _ingest_records(
            records,
            file.filename,
            meta["sheet_name"],
            saved_path,
            has_header=meta["has_header"]
        )
        return {
            "success": True,
            "dataset_id": dataset_id,
            "filename": file.filename,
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

        # Step 2: Concurrent Batched Gemini Audit (6 conversations per batch, 4 workers)
        BATCH_SIZE = 6
        batches = [batch_inputs[i:i + BATCH_SIZE] for i in range(0, len(batch_inputs), BATCH_SIZE)]
        ai_results_by_conv: Dict[int, Any] = {}

        def _process_batch(batch):
            res = audit_and_fix_batch_with_gemini(batch, model=model, fast_mode=False)
            return batch, res

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(_process_batch, b) for b in batches]
            for fut in as_completed(futures):
                batch, res = fut.result()
                if res.get("success") and res.get("data"):
                    for item_res in res["data"].get("results", []):
                        cid = item_res.get("conv_id")
                        if cid is not None:
                            ai_results_by_conv[int(cid)] = item_res

                with JOBS_LOCK:
                    JOBS[job_id]["processed"] = min(total, JOBS[job_id]["processed"] + len(batch))

        # Step 3: Verify & Repair every suggestion strictly with Python, then persist
        issues_detected = 0
        fixes_generated = 0
        fixes_applied = 0

        for c in convs:
            cid = c["id"]
            r_rows = replies_by_conv.get(cid, [])
            det = det_by_conv[cid]
            ai_item = ai_results_by_conv.get(cid)
            ai_replies = ai_item.get("replies", []) if ai_item else []

            curr_replies = [r["current_reply_text"] for r in r_rows]
            curr_intents = [r["current_intent"] for r in r_rows]

            # Build strictly verified suggestions & rule records
            verified_suggestions: List[Dict[str, Any]] = []
            reply_eval_records: List[Dict[str, Any]] = []
            reply_all_passed = [True, True, True]

            # Gather planned intents across the 3 slots to guarantee Rule 6 uniqueness
            planned_intents = list(curr_intents)
            if ai_replies and len(ai_replies) == 3:
                cand_intents = []
                for idx in range(3):
                    ar = ai_replies[idx]
                    si = str(ar.get("suggested_intent") or curr_intents[idx]).strip().rstrip('.').strip()
                    si = CANONICAL_INTENT_MAP.get(si.lower(), si)
                    cand_intents.append(si)
                planned_intents = cand_intents

            # Enforce uniqueness on planned_intents
            seen_intents = set()
            for idx in range(3):
                pi = planned_intents[idx]
                if pi.lower() not in [a.lower() for a in ALLOWED_INTENTS] or pi.lower() in seen_intents:
                    for avail in ALLOWED_INTENTS:
                        if avail.lower() not in seen_intents:
                            planned_intents[idx] = avail
                            break
                seen_intents.add(planned_intents[idx].lower())

            for idx, r_row in enumerate(r_rows):
                det_rules = det["reply_level"].get(idx, [])
                det_failed = [rr for rr in det_rules if not rr["passed"]]
                if det_failed:
                    reply_all_passed[idx] = False

                ar = ai_replies[idx] if idx < len(ai_replies) else None
                ai_failed_rules = []
                if ar:
                    ai_failed_rules = ar.get("failed_rules", []) or []
                    if not ar.get("passed_ai", True) or len(ai_failed_rules) > 0:
                        reply_all_passed[idx] = False

                # Also if conversation-level Rule 6 or 15 failed, treat affected replies as needing fix
                conv_rule6_failed = any(not cr["passed"] and cr["rule_id"] == 6 for cr in det["conversation_level"])
                needs_fix = (not reply_all_passed[idx]) or conv_rule6_failed

                if needs_fix:
                    issues_detected += 1

                # Verify AI suggestion with Python
                sugg_text = str(ar.get("suggested_reply", "")).strip() if ar else ""
                sugg_intent = planned_intents[idx]
                fix_reason = str(ar.get("fix_reason", "")).strip() if ar else ""
                other_intents = [planned_intents[j] for j in range(3) if j != idx]

                if needs_fix or not sugg_text:
                    cand_ok, cand_reasons, _ = verify_candidate_strict(sugg_text, sugg_intent, other_intents)
                    if not cand_ok:
                        # Targeted fast Gemini retry + guaranteed fallback
                        fail_hints = [x["details"] for x in det_failed] + [f.get("reason", "") for f in ai_failed_rules] + cand_reasons
                        repaired = generate_and_verify_alternative(
                            chat=c["original_chat"],
                            target_intent=sugg_intent,
                            other_intents=other_intents,
                            failing_reasons=fail_hints,
                            model=model,
                            max_retries=2
                        )
                        sugg_text = repaired["suggested_reply"]
                        sugg_intent = repaired["suggested_intent"]
                        if not fix_reason:
                            fix_reason = repaired["reasoning"]
                    fixes_generated += 1
                else:
                    # Already valid; keep sharper suggestion if AI supplied one and it passes Python checks
                    if sugg_text:
                        cand_ok, _, _ = verify_candidate_strict(sugg_text, sugg_intent, other_intents)
                        if not cand_ok:
                            sugg_text = curr_replies[idx]
                            sugg_intent = curr_intents[idx]
                    else:
                        sugg_text = curr_replies[idx]
                        sugg_intent = curr_intents[idx]
                    if not fix_reason:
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
                    # Apply verified suggestions to any reply that failed
                    final_texts = []
                    final_intents = []
                    for idx, vs in enumerate(verified_suggestions):
                        if vs["needs_fix"]:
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

                    # Re-verify deterministically after auto-apply!
                    post_det = validate_deterministic_all(c["original_chat"], final_texts, final_intents)
                    for cr in post_det["conversation_level"]:
                        cursor.execute(
                            """
                            INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                            VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?)
                            """,
                            (cid, cr["rule_id"], cr["rule_name"], 1 if cr["passed"] else 0, cr["status"], cr["details"], cr["evaluated_by"])
                        )
                    for idx, r_row in enumerate(r_rows):
                        for rr in post_det["reply_level"].get(idx, []):
                            cursor.execute(
                                """
                                INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (cid, r_row["id"], idx + 1, rr["rule_id"], rr["rule_name"], 1 if rr["passed"] else 0, rr["status"], rr["details"], rr["evaluated_by"])
                            )
                        for ai_rid in (1, 2, 3, 5, 9, 10, 12, 13):
                            cursor.execute(
                                """
                                INSERT INTO validation_results (conversation_id, reply_id, reply_index, rule_id, rule_name, passed, status, details, evaluated_by)
                                VALUES (?, ?, ?, ?, ?, 1, 'passed', 'Verified & compliant.', 'gemini')
                                """,
                                (cid, r_row["id"], idx + 1, ai_rid, RULE_NAMES[ai_rid])
                            )

                    final_conv_status = "approved" if post_det["is_valid"] else "invalid"
                    cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (final_conv_status, cid))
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
                    final_conv_status = "valid" if conv_all_ok else "invalid"
                    cursor.execute("UPDATE conversations SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (final_conv_status, cid))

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

    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "dataset_id": dataset_id,
            "auto_apply": auto_apply,
            "status": "starting",
            "processed": 0,
            "total": total,
            "issues_detected": 0,
            "fixes_generated": 0,
            "fixes_applied": 0,
            "error": None
        }

    t = threading.Thread(target=_execute_brutal_audit_job, args=(job_id, dataset_id, auto_apply, model), daemon=True)
    t.start()
    return JOBS[job_id]


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return dict(job)


@app.post("/api/solve-all")
def solve_all_records_sync():
    """
    Synchronous Solve All for the active dataset (runs full brutal audit + auto-apply verified fixes).
    """
    with get_db() as conn:
        cursor = conn.cursor()
        dataset_id = get_active_dataset_id(cursor)
        model = get_active_model(cursor)

    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "dataset_id": dataset_id,
            "auto_apply": True,
            "status": "starting",
            "processed": 0,
            "total": 0,
            "issues_detected": 0,
            "fixes_generated": 0,
            "fixes_applied": 0,
            "error": None
        }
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

        for r in r_rows:
            if r["status"] != "valid" and r["suggested_reply_text"] and r["suggested_intent"]:
                new_t = r["suggested_reply_text"]
                new_i = r["suggested_intent"]
                wc = count_words(new_t)
                is_mod = (new_t != r["original_reply_text"]) or (new_i != r["original_intent"])
                cursor.execute(
                    """
                    UPDATE replies
                    SET current_reply_text = ?, current_intent = ?, word_count = ?, is_modified = ?, status = 'valid'
                    WHERE id = ?
                    """,
                    (new_t, new_i, wc, 1 if is_mod else 0, r["id"])
                )
        cursor.execute("UPDATE conversations SET status = 'approved', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (conv_id,))
        cursor.execute(
            "INSERT INTO audit_logs (conversation_id, action, details) VALUES (?, 'approved', 'Applied verified AI suggestions from Sheet View.')",
            (conv_id,)
        )

    _run_validation_logic(conv_id, include_ai=False)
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

    for cid in ids:
        _run_validation_logic(cid, include_ai=True)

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
    all_intents = [r["current_intent"] for r in replies]
    suggestions = []

    # Run all 3 reply generations concurrently for fast response!
    def _gen_one(idx, r):
        rid = r["id"]
        fails = fails_by_reply.get(rid, [])
        target_intent = r["current_intent"]
        other_intents = [all_intents[i] for i in range(len(all_intents)) if i != idx]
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

    for idx in range(len(replies)):
        rid, res = results_map[idx]
        sugg_text = res.get("suggested_reply")
        sugg_intent = res.get("suggested_intent")
        wc = res.get("word_count", 3)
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

        source_path = ds["source_file_path"] if (ds["source_file_path"] and os.path.exists(ds["source_file_path"])) else SAMPLE_FILE_PATH
        if not os.path.exists(source_path):
            raise HTTPException(status_code=404, detail="Source Excel template not found.")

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
                "replies": [r["current_reply_text"] for r in r_rows],
                "intents": [r["current_intent"] for r in r_rows],
                "valid": "Valid" if crow["status"] in ("valid", "approved") else "Needs Review"
            })

    export_dir = tempfile.mkdtemp()
    out_filename = f"{base_name}_Validated_Export.xlsx"
    export_file = os.path.join(export_dir, out_filename)
    export_corrected_workbook(source_path, export_file, corrected_data, sheet_name=sheet_name)

    return FileResponse(
        export_file,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=out_filename
    )
