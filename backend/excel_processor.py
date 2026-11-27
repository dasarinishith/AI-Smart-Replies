import re
import os
import openpyxl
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
    "id": {"id", "record_id", "conv_id", "conversation_id", "sl", "s.no", "sno"},
    "chat": {"chat", "chats", "conversation", "conversations", "dialogue", "dialogues", "context", "transcript"},
    "response": {"response", "responses", "reply", "replies", "smart replies", "smart_replies", "suggested replies"},
    "intent": {"intent", "intents", "label", "labels", "category", "categories"},
    "valid": {"valid", "validity", "status", "validation"}
}

def _match_header_key(cell_val: Any) -> Optional[str]:
    if cell_val is None:
        return None
    cleaned = str(cell_val).strip().lower()
    for canonical, aliases in HEADER_ALIASES.items():
        if cleaned in aliases:
            return canonical
    return None

def resolve_sheet_and_columns(ws) -> Dict[str, Any]:
    """
    Inspects row 1 to determine if the sheet has a header row or is headerless,
    and resolves column indices (1-based) for id, chat, response, intent, valid.
    """
    max_col = max(ws.max_column or 5, 5)
    first_row = [ws.cell(1, c).value for c in range(1, max_col + 1)]
    
    col_map: Dict[str, int] = {}
    for idx, val in enumerate(first_row, start=1):
        key = _match_header_key(val)
        if key and key not in col_map:
            col_map[key] = idx
            
    # Consider it a header row if at least 2 of chat/response/intent matched
    core_matches = sum(1 for k in ("chat", "response", "intent") if k in col_map)
    has_header = core_matches >= 2
    
    if has_header:
        return {
            "has_header": True,
            "start_row": 2,
            "col_id": col_map.get("id"),
            "col_chat": col_map.get("chat", 2),
            "col_response": col_map.get("response", 3),
            "col_intent": col_map.get("intent", 4),
            "col_valid": col_map.get("valid")
        }
    else:
        # Headerless sheet (e.g. Sheet10): infer columns from row 1 values
        inferred = {}
        for idx, val in enumerate(first_row, start=1):
            if val is None:
                continue
            s = str(val).strip()
            if not s:
                continue
            # Check if it looks like intent list
            lines = [re.sub(r'^\d+[\.\)]\s*', '', l.strip()).rstrip('.').lower() for l in s.splitlines() if l.strip()]
            if len(lines) >= 2 and sum(1 for l in lines if l in CANONICAL_INTENT_MAP) >= 2:
                inferred["intent"] = idx
            elif "\n" in s and ("1." in s or "1)" in s) and "response" not in inferred:
                inferred["response"] = idx
            elif ":" in s and "\n" in s and "chat" not in inferred:
                inferred["chat"] = idx
            elif s.lower().startswith("valid") or s.lower() in ("invalid", "needs review"):
                inferred["valid"] = idx
            elif "id" not in inferred and len(s) < 40 and "\n" not in s:
                inferred["id"] = idx
                
        return {
            "has_header": False,
            "start_row": 1,
            "col_id": inferred.get("id", 1),
            "col_chat": inferred.get("chat", 2),
            "col_response": inferred.get("response", 3),
            "col_intent": inferred.get("intent", 4),
            "col_valid": inferred.get("valid", 5 if max_col >= 5 else None)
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
    Inspects an arbitrary Excel workbook and returns metadata for all sheets,
    auto-detecting columns, header presence, row counts, and recommended sheet.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Excel file not found at: {file_path}")
        
    wb = openpyxl.load_workbook(file_path, data_only=True)
    sheets_info = []
    
    for sname in wb.sheetnames:
        ws = wb[sname]
        col_info = resolve_sheet_and_columns(ws)
        col_chat = col_info["col_chat"]
        start_row = col_info["start_row"]
        
        non_empty_count = 0
        for r in range(start_row, (ws.max_row or 0) + 1):
            val = ws.cell(r, col_chat).value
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
        # Otherwise pick first sheet with data
        non_empty_sheets = [s for s in sheets_info if s["row_count"] > 0]
        recommended = non_empty_sheets[0]["sheet_name"] if non_empty_sheets else sheets_info[0]["sheet_name"]
        
    return {
        "filename": os.path.basename(file_path),
        "sheets": sheets_info,
        "recommended_sheet": recommended,
        "smart_replies_mode": any(s["is_smart_replies"] for s in sheets_info)
    }

def _resolve_target_sheet_name(wb, sheet_name: Optional[str] = None) -> str:
    if sheet_name:
        if sheet_name in wb.sheetnames:
            return sheet_name
        # Fallback match ignoring trailing spaces
        for s in wb.sheetnames:
            if s.strip().lower() == sheet_name.strip().lower():
                return s
        raise ValueError(f"Sheet '{sheet_name}' not found in workbook. Available sheets: {wb.sheetnames}")
        
    # Default: prefer 'Smart Replies', otherwise first non-empty sheet
    for s in wb.sheetnames:
        if s.strip().lower() == "smart replies":
            return s
    return wb.sheetnames[0]

def load_sheet_records(file_path: str, sheet_name: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Universal sheet loader: works on ANY sheet in ANY Excel workbook.
    - Preserves original conversation text character-for-character.
    - Preserves original record order and row indices.
    - Handles headered and headerless sheets, plural column names, trailing whitespace.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Excel file not found at: {file_path}")

    wb = openpyxl.load_workbook(file_path, data_only=True)
    target_sheet = _resolve_target_sheet_name(wb, sheet_name)
    ws = wb[target_sheet]
    
    col_info = resolve_sheet_and_columns(ws)
    col_id = col_info["col_id"]
    col_chat = col_info["col_chat"]
    col_response = col_info["col_response"]
    col_intent = col_info["col_intent"]
    col_valid = col_info["col_valid"]
    start_row = col_info["start_row"]
    
    records = []
    for row_idx in range(start_row, (ws.max_row or 0) + 1):
        chat_val = ws.cell(row_idx, col_chat).value
        if chat_val is None or str(chat_val).strip() == "":
            continue
            
        # NEVER modify chat_val - preserve character-for-character
        exact_chat = str(chat_val)
        
        id_val = ws.cell(row_idx, col_id).value if col_id else None
        original_id = str(id_val) if id_val is not None else None
        
        response_val = ws.cell(row_idx, col_response).value if col_response else None
        exact_response = str(response_val) if response_val is not None else ""
        
        intent_val = ws.cell(row_idx, col_intent).value if col_intent else None
        exact_intent = str(intent_val) if intent_val is not None else ""
        
        valid_val = ws.cell(row_idx, col_valid).value if col_valid else None
        exact_valid = str(valid_val) if valid_val is not None else ""
        
        replies = parse_numbered_entries(exact_response, 3)
        intents = parse_intent_entries(exact_intent, 3)
        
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
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Excel file not found at: {file_path}")

    wb = openpyxl.load_workbook(file_path, data_only=True)
    if "Smart Replies" not in wb.sheetnames:
        raise ValueError("Workbook does not contain required 'Smart Replies' sheet.")
        
    records, _ = load_sheet_records(file_path, sheet_name="Smart Replies")
    return records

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
    - Updates only the 3 replies, intents, and valid column in the target sheet.
    """
    wb = openpyxl.load_workbook(source_file_path)
    target_sheet = _resolve_target_sheet_name(wb, sheet_name)
    ws = wb[target_sheet]
    
    col_info = resolve_sheet_and_columns(ws)
    col_response = col_info["col_response"]
    col_intent = col_info["col_intent"]
    col_valid = col_info["col_valid"]
    start_row = col_info["start_row"]
    
    # If original sheet lacked a Valid column (e.g. Formal Individual), create it cleanly
    if col_valid is None:
        col_valid = max(ws.max_column or 4, col_intent) + 1
        if col_info["has_header"]:
            ws.cell(1, col_valid).value = "Valid"
            
    data_by_row = {item["row_index"]: item for item in corrected_data}
    
    for row_idx in range(start_row, (ws.max_row or 0) + 1):
        if row_idx in data_by_row:
            item = data_by_row[row_idx]
            
            # Chat column MUST remain character-for-character untouched
            if "replies" in item and len(item["replies"]) == 3:
                ws.cell(row_idx, col_response).value = format_numbered_entries(item["replies"])
                
            if "intents" in item and len(item["intents"]) == 3:
                ws.cell(row_idx, col_intent).value = format_numbered_entries(item["intents"])
                
            if "valid" in item and item["valid"]:
                ws.cell(row_idx, col_valid).value = item["valid"]

    os.makedirs(os.path.dirname(os.path.abspath(output_file_path)), exist_ok=True)
    wb.save(output_file_path)
    return output_file_path
