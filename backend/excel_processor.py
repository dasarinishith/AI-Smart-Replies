import re
import os
import openpyxl
from openpyxl.cell.cell import MergedCell
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet
from typing import List, Dict, Any, Tuple, Optional

ALLOWED_INTENTS = [
    "Agreement",
    "Rejection",
    "Uncertain",
    "Question",
    "Suggestion",
    "Disapproval",
    "Request",
    "Gratitude",
    "Apology"
]

CANONICAL_INTENT_MAP = {i.lower(): i for i in ALLOWED_INTENTS}

HEADER_ALIASES = {
    "id": {"id", "record_id", "conv_id", "conversation_id", "sl", "s.no", "sno", "row_id", "index"},
    "chat": {"chat", "chats", "conversation", "conversations", "dialogue", "dialogues", "context", "transcript", "message", "messages", "query", "prompt"},
    "response": {"response", "responses", "reply", "replies", "smart reply", "smart replies", "smart_replies", "suggested reply", "suggested replies", "suggestions", "options", "choices", "answers"},
    "intent": {"intent", "intents", "label", "labels", "category", "categories", "tag", "tags", "intent label", "intent_label", "classification"},
    "valid": {"valid", "validity", "status", "validation", "is_valid", "approved"}
}

SPLIT_REPLY_RE = re.compile(r'^(?:reply|response|smart[_\s]?reply|option|suggestion)[_\s\-]*([123])$', re.IGNORECASE)
SPLIT_INTENT_RE = re.compile(r'^(?:intent|label|category|tag)[_\s\-]*([123])$', re.IGNORECASE)
VALID_CELL_TOKENS = {"valid", "invalid", "needs review", "pending", "true", "false", "pass", "fail", "approved", "rejected"}

def _match_header_key(cell_val: Any) -> Optional[str]:
    if cell_val is None:
        return None
    cleaned = str(cell_val).strip().lower()
    for canonical, aliases in HEADER_ALIASES.items():
        if cleaned in aliases:
            return canonical
    return None

def _match_split_col(cell_val: Any) -> Optional[Tuple[str, int]]:
    if cell_val is None:
        return None
    cleaned = str(cell_val).strip()
    m_rep = SPLIT_REPLY_RE.match(cleaned)
    if m_rep:
        return ("reply", int(m_rep.group(1)))
    m_int = SPLIT_INTENT_RE.match(cleaned)
    if m_int:
        return ("intent", int(m_int.group(1)))
    return None

def _open_workbook_safe(file_path: str, data_only: bool = False):
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Excel file not found at: {file_path}")
    try:
        return openpyxl.load_workbook(file_path, data_only=data_only)
    except InvalidFileException as e:
        raise ValueError("Unsupported Excel format (legacy .xls is not supported; please save as .xlsx).") from e

def resolve_sheet_and_columns(ws) -> Dict[str, Any]:
    """
    Inspects up to the first 10 rows to locate headers (even below title rows),
    detects combined OR split (Reply 1..3 / Intent 1..3) columns, and falls back
    to multi-row content voting for headerless sheets.
    """
    max_row = ws.max_row or 0
    actual_max_col = ws.max_column or 0
    scan_col = min(max(actual_max_col, 1), 30)

    if max_row == 0 or actual_max_col == 0:
        return {
            "has_header": False,
            "header_row": None,
            "start_row": 1,
            "col_id": 1,
            "col_chat": 2,
            "col_response": 3,
            "col_intent": 4,
            "col_valid": None,
            "split_reply_cols": {},
            "split_intent_cols": {},
        }

    # 1. Search rows 1..10 without allocating empty cells via iter_rows(values_only=True)
    for r, row_vals in enumerate(ws.iter_rows(min_row=1, max_row=min(max_row, 10), max_col=scan_col, values_only=True), start=1):
        col_map: Dict[str, int] = {}
        split_replies: Dict[int, int] = {}
        split_intents: Dict[int, int] = {}

        for idx, val in enumerate(row_vals, start=1):
            split_m = _match_split_col(val)
            if split_m:
                kind, num = split_m
                if kind == "reply" and num not in split_replies:
                    split_replies[num] = idx
                elif kind == "intent" and num not in split_intents:
                    split_intents[num] = idx
                continue
            key = _match_header_key(val)
            if key and key not in col_map:
                col_map[key] = idx

        has_resp = ("response" in col_map) or (len(split_replies) >= 2)
        has_int = ("intent" in col_map) or (len(split_intents) >= 2)
        core_matches = int("chat" in col_map) + int(has_resp) + int(has_int)

        if core_matches >= 2:
            return {
                "has_header": True,
                "header_row": r,
                "start_row": r + 1,
                "col_id": col_map.get("id"),
                "col_chat": col_map.get("chat", 2),
                "col_response": col_map.get("response"),
                "col_intent": col_map.get("intent"),
                "col_valid": col_map.get("valid"),
                "split_reply_cols": split_replies,
                "split_intent_cols": split_intents,
            }

    # 2. Headerless sheet: collect up to 10 non-empty rows and vote on column roles
    sample_rows = []
    first_data_row = None
    for r, vals in enumerate(ws.iter_rows(min_row=1, max_row=max_row, max_col=scan_col, values_only=True), start=1):
        if any(v is not None and str(v).strip() != "" for v in vals):
            if first_data_row is None:
                first_data_row = r
            sample_rows.append(vals)
            if len(sample_rows) >= 10:
                break

    max_col = max(scan_col, 5)

    if not sample_rows:
        return {
            "has_header": False,
            "header_row": None,
            "start_row": 1,
            "col_id": 1,
            "col_chat": 2,
            "col_response": 3,
            "col_intent": 4,
            "col_valid": None,
            "split_reply_cols": {},
            "split_intent_cols": {},
        }

    scores: Dict[str, Dict[int, float]] = {k: {c: 0.0 for c in range(1, max_col + 1)} for k in ("id", "chat", "response", "intent", "valid")}
    non_empty_per_col: Dict[int, int] = {c: 0 for c in range(1, max_col + 1)}
    valid_hits_per_col: Dict[int, int] = {c: 0 for c in range(1, max_col + 1)}

    for vals in sample_rows:
        for idx, val in enumerate(vals, start=1):
            if val is None:
                continue
            s = str(val).strip()
            if not s:
                continue
            non_empty_per_col[idx] += 1

            lines = [re.sub(r'^\d+[\.\)]\s*', '', l.strip()).rstrip('.').lower() for l in s.splitlines() if l.strip()]
            has_num_prefix = bool(re.search(r'(?:^|\n)\s*[123][\.\)]\s*\S', s))

            if s.lower() in VALID_CELL_TOKENS:
                valid_hits_per_col[idx] += 1
                scores["valid"][idx] += 3.0
            elif len(lines) >= 2 and sum(1 for l in lines if l in CANONICAL_INTENT_MAP) >= 2:
                scores["intent"][idx] += 5.0
            elif has_num_prefix and ":" not in s.splitlines()[0]:
                scores["response"][idx] += 4.0
            elif ":" in s and "\n" in s:
                scores["chat"][idx] += 5.0
            elif " " in s and len(s) >= 8 and not has_num_prefix:
                scores["chat"][idx] += 2.5
            elif len(s) < 35 and "\n" not in s and not has_num_prefix:
                scores["id"][idx] += 2.0

    # Restrict valid column strictly to columns where ALL non-empty samples look like valid flags
    for c in range(1, max_col + 1):
        if non_empty_per_col[c] == 0 or valid_hits_per_col[c] < non_empty_per_col[c]:
            scores["valid"][c] = 0.0

    used_cols = set()
    def _pick_col(role: str) -> Optional[int]:
        ranked = sorted(
            ((scores[role][c], c) for c in range(1, max_col + 1) if c not in used_cols and scores[role][c] > 0),
            key=lambda x: (-x[0], x[1])
        )
        if ranked:
            col = ranked[0][1]
            used_cols.add(col)
            return col
        return None

    col_chat = _pick_col("chat")
    col_response = _pick_col("response")
    col_intent = _pick_col("intent")
    col_valid = _pick_col("valid")
    col_id = _pick_col("id")

    # Conservative positional defaults only for core fields not yet matched
    if col_chat is None:
        fallback_chat = 2 if (col_id == 1 or (col_response and col_response > 2)) else 1
        col_chat = fallback_chat if fallback_chat not in used_cols else next((c for c in range(1, max_col + 1) if c not in used_cols), 2)
        used_cols.add(col_chat)
    if col_response is None:
        cand = col_chat + 1
        col_response = cand if cand not in used_cols else next((c for c in range(1, max_col + 1) if c not in used_cols), 3)
        used_cols.add(col_response)
    if col_intent is None:
        cand = col_response + 1
        col_intent = cand if cand not in used_cols else next((c for c in range(1, max_col + 1) if c not in used_cols), 4)
        used_cols.add(col_intent)

    return {
        "has_header": False,
        "header_row": None,
        "start_row": first_data_row or 1,
        "col_id": col_id,
        "col_chat": col_chat,
        "col_response": col_response,
        "col_intent": col_intent,
        "col_valid": col_valid,
        "split_reply_cols": {},
        "split_intent_cols": {},
    }

def parse_numbered_entries(text: str, default_count: int = 3) -> List[str]:
    """
    Parses entries like:
    1.First item
    2.Second item
    3.Third item
    or inline '1.First item.2.Second item?3.Third item.' and '1) item'.
    Returns a list of items stripped of numbering prefix.
    """
    if not text:
        return ["" for _ in range(default_count)]
    
    # Normalize inline numbering (e.g., '.2.Next' or '?3.Last') without breaking decimal numbers like '2.50'
    normalized = re.sub(r'(?<=[\.\?!\s])([23])[\.\)](?=\s*[^\d])', r'\n\1.', str(text))
    raw_lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    pattern = re.compile(r'^\s*(\d+)[\.\)]\s*(.*)$')
    indexed_items: Dict[int, str] = {}
    unindexed_items: List[str] = []
    
    for line in raw_lines:
        match = pattern.match(line)
        if match:
            idx = int(match.group(1))
            content = match.group(2).strip()
            indexed_items[idx] = content
        else:
            unindexed_items.append(line)
            
    results = []
    for i in range(1, default_count + 1):
        if i in indexed_items:
            results.append(indexed_items[i])
        elif unindexed_items:
            results.append(unindexed_items.pop(0))
        else:
            results.append("")
            
    return results

def parse_intent_entries(text: str, default_count: int = 3) -> List[str]:
    """
    Parses intent lines like '1.Agreement.' or '1. Rejection ' and normalizes
    punctuation/case to canonical intent labels when valid.
    """
    raw_items = parse_numbered_entries(text, default_count)
    cleaned_items = []
    for item in raw_items:
        clean = item.strip().rstrip('.').strip()
        canonical = CANONICAL_INTENT_MAP.get(clean.lower())
        cleaned_items.append(canonical if canonical else clean)
    return cleaned_items

def format_numbered_entries(entries: List[str]) -> str:
    """
    Formats items into standard Excel multiline representation:
    1.First item
    2.Second item
    3.Third item
    """
    lines = []
    for i, item in enumerate(entries, 1):
        clean_item = item.strip() if item else ""
        lines.append(f"{i}.{clean_item}")
    return "\n".join(lines)

def inspect_workbook(file_path: str) -> Dict[str, Any]:
    """
    Inspects an arbitrary Excel workbook and returns metadata for all worksheets,
    auto-detecting columns, header presence, row counts, and recommended sheet.
    """
    wb = _open_workbook_safe(file_path, data_only=True)
    sheets_info = []
    
    for sname in wb.sheetnames:
        ws = wb[sname]
        if not isinstance(ws, Worksheet):
            continue
        col_info = resolve_sheet_and_columns(ws)
        col_chat = col_info["col_chat"]
        start_row = col_info["start_row"]
        
        non_empty_count = 0
        if (ws.max_row or 0) >= start_row and (ws.max_column or 0) >= col_chat:
            for (val,) in ws.iter_rows(min_row=start_row, max_row=ws.max_row, min_col=col_chat, max_col=col_chat, values_only=True):
                if val is not None and str(val).strip() != "":
                    non_empty_count += 1
                
        sheets_info.append({
            "sheet_name": sname,
            "row_count": non_empty_count,
            "has_header": col_info["has_header"],
            "has_valid_column": col_info["col_valid"] is not None,
            "is_smart_replies": sname.strip().lower() == "smart replies"
        })
        
    # Recommendation logic:
    # Rule: If "Smart Replies" exists alongside "Sheet1", strictly recommend "Smart Replies"
    recommended = None
    for s in sheets_info:
        if s["is_smart_replies"] and s["row_count"] > 0:
            recommended = s["sheet_name"]
            break
            
    if not recommended and sheets_info:
        non_empty_sheets = [s for s in sheets_info if s["row_count"] > 0]
        recommended = non_empty_sheets[0]["sheet_name"] if non_empty_sheets else sheets_info[0]["sheet_name"]
        
    return {
        "filename": os.path.basename(file_path),
        "sheets": sheets_info,
        "recommended_sheet": recommended,
        "smart_replies_mode": any(s["is_smart_replies"] for s in sheets_info)
    }

def _resolve_target_sheet_name(wb, sheet_name: Optional[str] = None) -> str:
    worksheet_names = [s for s in wb.sheetnames if isinstance(wb[s], Worksheet)]
    if not worksheet_names:
        raise ValueError("Workbook contains no readable worksheets.")
    if sheet_name:
        if sheet_name in worksheet_names:
            return sheet_name
        for s in worksheet_names:
            if s.strip().lower() == sheet_name.strip().lower():
                return s
        raise ValueError(f"Sheet '{sheet_name}' not found in workbook. Available sheets: {worksheet_names}")
        
    for s in worksheet_names:
        if s.strip().lower() == "smart replies":
            return s
    return worksheet_names[0]

def load_sheet_records(file_path: str, sheet_name: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Universal sheet loader: works on ANY worksheet in ANY .xlsx workbook.
    - Supports combined multiline cells or split columns (Reply 1..3 / Intent 1..3).
    - Handles title rows above headers and headerless 3/4/5-column layouts.
    - Preserves original conversation text character-for-character and record order.
    """
    wb = _open_workbook_safe(file_path, data_only=True)
    target_sheet = _resolve_target_sheet_name(wb, sheet_name)
    ws = wb[target_sheet]
    
    col_info = resolve_sheet_and_columns(ws)
    col_id = col_info["col_id"]
    col_chat = col_info["col_chat"]
    col_response = col_info["col_response"]
    col_intent = col_info["col_intent"]
    col_valid = col_info["col_valid"]
    split_replies = col_info.get("split_reply_cols") or {}
    split_intents = col_info.get("split_intent_cols") or {}
    start_row = col_info["start_row"]
    
    records = []
    for row_idx in range(start_row, (ws.max_row or 0) + 1):
        chat_val = ws.cell(row_idx, col_chat).value
        if chat_val is None or str(chat_val).strip() == "":
            continue
            
        # NEVER modify chat_val - preserve character-for-character
        exact_chat = str(chat_val)
        
        id_val = ws.cell(row_idx, col_id).value if col_id else None
        if id_val is None:
            original_id = None
        elif isinstance(id_val, float) and id_val.is_integer():
            original_id = str(int(id_val))
        else:
            original_id = str(id_val)
        
        if split_replies:
            replies = []
            for k in (1, 2, 3):
                if k in split_replies:
                    v = ws.cell(row_idx, split_replies[k]).value
                    replies.append("" if v is None else str(v).strip())
                else:
                    replies.append("")
            exact_response = format_numbered_entries(replies) if any(replies) else ""
        else:
            response_val = ws.cell(row_idx, col_response).value if col_response else None
            exact_response = str(response_val) if response_val is not None else ""
            replies = parse_numbered_entries(exact_response, 3)

        if split_intents:
            raw_ints = []
            for k in (1, 2, 3):
                if k in split_intents:
                    v = ws.cell(row_idx, split_intents[k]).value
                    raw_ints.append("" if v is None else str(v).strip())
                else:
                    raw_ints.append("")
            intents = []
            for raw_i in raw_ints:
                clean_i = raw_i.rstrip('.').strip()
                intents.append(CANONICAL_INTENT_MAP.get(clean_i.lower(), clean_i))
            exact_intent = format_numbered_entries(intents) if any(intents) else ""
        else:
            intent_val = ws.cell(row_idx, col_intent).value if col_intent else None
            exact_intent = str(intent_val) if intent_val is not None else ""
            intents = parse_intent_entries(exact_intent, 3)
        
        valid_val = ws.cell(row_idx, col_valid).value if col_valid else None
        exact_valid = str(valid_val) if valid_val is not None else ""
        
        records.append({
            "row_index": row_idx,
            "original_id": original_id,
            "original_chat": exact_chat,
            "original_response_raw": exact_response,
            "original_intent_raw": exact_intent,
            "original_valid_raw": exact_valid,
            "replies": replies,
            "intents": intents
        })
        
    meta = {
        "sheet_name": target_sheet,
        "has_header": col_info["has_header"],
        "total_records": len(records)
    }
    return records, meta

def load_smart_replies_sheet(file_path: str) -> List[Dict[str, Any]]:
    """
    Strictly loads ONLY the 'Smart Replies' sheet from the Excel file.
    Completely ignores 'Sheet1'.
    Preserves original conversation text character-for-character.
    Preserves original record order.
    """
    wb = _open_workbook_safe(file_path, data_only=True)
    if "Smart Replies" not in wb.sheetnames:
        raise ValueError("Workbook does not contain required 'Smart Replies' sheet.")
        
    records, _ = load_sheet_records(file_path, sheet_name="Smart Replies")
    return records

def _safe_set_cell(ws, row_idx: int, col_idx: int, val: Any):
    cell = ws.cell(row_idx, col_idx)
    if isinstance(cell, MergedCell):
        for rng in list(ws.merged_cells.ranges):
            if rng.min_row <= row_idx <= rng.max_row and rng.min_col <= col_idx <= rng.max_col:
                ws.unmerge_cells(str(rng))
                break
        cell = ws.cell(row_idx, col_idx)
    cell.value = val

def export_corrected_workbook(
    source_file_path: str,
    output_file_path: str,
    corrected_data: List[Dict[str, Any]],
    sheet_name: Optional[str] = None
) -> str:
    """
    Exports the corrected workbook:
    - Never modifies the original uploaded file.
    - Preserves original conversations character-for-character.
    - Preserves original record sequence and row structure.
    - Safely handles merged cells, split columns, and missing target columns.
    """
    wb = _open_workbook_safe(source_file_path, data_only=False)
    target_sheet = _resolve_target_sheet_name(wb, sheet_name)
    ws = wb[target_sheet]
    
    col_info = resolve_sheet_and_columns(ws)
    col_response = col_info["col_response"]
    col_intent = col_info["col_intent"]
    col_valid = col_info["col_valid"]
    split_replies = col_info.get("split_reply_cols") or {}
    split_intents = col_info.get("split_intent_cols") or {}
    start_row = col_info["start_row"]
    header_row = col_info.get("header_row")

    # Allocate missing columns safely at the right edge without clobbering existing columns
    next_col = max(
        [ws.max_column or 0, col_info["col_chat"] or 0, col_response or 0, col_intent or 0]
        + list(split_replies.values())
        + list(split_intents.values())
    ) + 1

    if not split_replies and col_response is None:
        col_response = next_col
        next_col += 1
        if col_info["has_header"] and header_row:
            _safe_set_cell(ws, header_row, col_response, "Response")

    if not split_intents and col_intent is None:
        col_intent = next_col
        next_col += 1
        if col_info["has_header"] and header_row:
            _safe_set_cell(ws, header_row, col_intent, "Intent")

    if col_valid is None:
        col_valid = next_col
        if col_info["has_header"] and header_row:
            _safe_set_cell(ws, header_row, col_valid, "Valid")
            
    data_by_row = {item["row_index"]: item for item in corrected_data}
    
    for row_idx in range(start_row, (ws.max_row or 0) + 1):
        if row_idx in data_by_row:
            item = data_by_row[row_idx]
            
            # Chat column MUST remain character-for-character untouched
            if "replies" in item and len(item["replies"]) == 3:
                if split_replies:
                    for k in (1, 2, 3):
                        if k in split_replies:
                            _safe_set_cell(ws, row_idx, split_replies[k], item["replies"][k - 1])
                elif col_response:
                    _safe_set_cell(ws, row_idx, col_response, format_numbered_entries(item["replies"]))
                
            if "intents" in item and len(item["intents"]) == 3:
                if split_intents:
                    for k in (1, 2, 3):
                        if k in split_intents:
                            _safe_set_cell(ws, row_idx, split_intents[k], item["intents"][k - 1])
                elif col_intent:
                    _safe_set_cell(ws, row_idx, col_intent, format_numbered_entries(item["intents"]))
                
            if "valid" in item and item["valid"] and col_valid:
                _safe_set_cell(ws, row_idx, col_valid, item["valid"])

    os.makedirs(os.path.dirname(os.path.abspath(output_file_path)), exist_ok=True)
    wb.save(output_file_path)
    return output_file_path

def build_clean_workbook(
    output_file_path: str,
    corrected_data: List[Dict[str, Any]],
    sheet_name: str = "Smart Replies"
) -> str:
    """Builds a clean .xlsx workbook directly from database records if source template file is unavailable."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (sheet_name or "Smart Replies")[:31]
    ws.append(["ID", "Chat", "Response", "Intent", "Valid"])
    for item in corrected_data:
        ws.append([
            item.get("original_id") or "",
            item.get("original_chat") or "",
            format_numbered_entries(item.get("replies", [])),
            format_numbered_entries(item.get("intents", [])),
            item.get("valid") or ""
        ])
    os.makedirs(os.path.dirname(os.path.abspath(output_file_path)), exist_ok=True)
    wb.save(output_file_path)
    return output_file_path
