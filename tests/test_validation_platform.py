import os
import sys
import openpyxl
import pytest

# Add backend to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend")))

from excel_processor import (
    load_smart_replies_sheet,
    load_sheet_records,
    inspect_workbook,
    export_corrected_workbook,
    ALLOWED_INTENTS,
    parse_numbered_entries,
    parse_intent_entries
)
from validator import (
    check_word_count,
    check_punctuation,
    check_intent_uniqueness,
    check_intent_validity,
    check_grammar_deterministic,
    check_intent_cue_mismatch,
    validate_deterministic_all,
    count_words
)
from gemini_service import evaluate_conversation_with_gemini
from reply_generator import verify_candidate_strict

SAMPLE_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "sample_data", "Learning_to_Swim10.xlsx"))

def test_1_and_2_only_smart_replies_processed_sheet1_ignored():
    """Requirement 1 & 2: Only 'Smart Replies' is processed, 'Sheet1' is ignored."""
    wb = openpyxl.load_workbook(SAMPLE_PATH)
    assert "Smart Replies" in wb.sheetnames
    assert "Sheet1" in wb.sheetnames
    
    records = load_smart_replies_sheet(SAMPLE_PATH)
    assert len(records) > 0
    # Verified it read 120 data rows from Smart Replies (row 42 and 83 are blank separator rows in original file)
    assert len(records) == 120

def test_3_original_conversations_remain_character_for_character_identical():
    """Requirement 3: Original conversations remain character-for-character identical."""
    records = load_smart_replies_sheet(SAMPLE_PATH)
    wb = openpyxl.load_workbook(SAMPLE_PATH, data_only=True)
    ws = wb["Smart Replies"]
    
    for r in records:
        row_idx = r["row_index"]
        original_cell_val = str(ws.cell(row_idx, 2).value)
        assert r["original_chat"] == original_cell_val, f"Mismatch at row {row_idx}"

def test_4_all_9_intents_available():
    """Requirement 4: All 9 intents are available and Information is excluded."""
    expected_intents = [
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
    assert len(ALLOWED_INTENTS) == 9
    assert "Information" not in ALLOWED_INTENTS
    for exp in expected_intents:
        assert exp in ALLOWED_INTENTS
        valid, _ = check_intent_validity(exp)
        assert valid is True
    valid_info, _ = check_intent_validity("Information")
    assert valid_info is False

def test_5_three_replies_have_unique_intents():
    """Requirement 5: Three replies have unique intents."""
    unique_intents = ["Agreement", "Rejection", "Uncertain"]
    passed, msg = check_intent_uniqueness(unique_intents)
    assert passed is True
    
    duplicate_intents = ["Agreement", "Agreement", "Question"]
    passed, msg = check_intent_uniqueness(duplicate_intents)
    assert passed is False
    assert "Duplicate" in msg

def test_6_word_count_validation_strictly_3_to_4_words():
    """Requirement 6: Word count validation strictly 3–4 words."""
    # 3 words -> pass
    p, msg, wc = check_word_count("Yes, that helps.")
    assert p is True and wc == 3
    
    # 4 words -> pass
    p, msg, wc = check_word_count("Yes, with regular practice.")
    assert p is True and wc == 4
    
    # 2 words -> fail
    p, msg, wc = check_word_count("Yes sure.")
    assert p is False and wc == 2
    
    # 5 words -> fail
    p, msg, wc = check_word_count("This is five words long.")
    assert p is False and wc == 5

def test_7_punctuation_validation():
    """Requirement 7: Questions must end with '?'; other replies must end with '.'."""
    # Question with ? -> pass
    p, _ = check_punctuation("What do you think?", "Question")
    assert p is True
    
    # Question without ? -> fail
    p, _ = check_punctuation("What do you think.", "Question")
    assert p is False
    
    # Non-question with . -> pass
    p, _ = check_punctuation("Yes, that helps.", "Agreement")
    assert p is True
    
    # Non-question with ? -> fail
    p, _ = check_punctuation("Yes, that helps?", "Agreement")
    assert p is False
    
    # Non-question with ! -> fail
    p, _ = check_punctuation("Yes, that helps!", "Agreement")
    assert p is False

def test_8_invalid_replies_are_detected():
    """Requirement 8: Invalid replies are detected by the validation engine."""
    chat = "A: Hello\nB: Hi"
    replies = ["No.", "Yes, that is completely fine and wonderful today.", "What time?"]
    intents = ["Agreement", "Agreement", "Question"]
    
    results = validate_deterministic_all(chat, replies, intents)
    assert results["is_valid"] is False
    # Check Rule 6 duplicate intent failed
    rule6 = [r for r in results["conversation_level"] if r["rule_id"] == 6][0]
    assert rule6["passed"] is False
    # Check reply 0 (too short: 1 word) failed
    assert results["reply_level"][0][0]["passed"] is False
    # Check reply 1 (too long: 8 words) failed
    assert results["reply_level"][1][0]["passed"] is False

def test_9_gemini_errors_handled_gracefully():
    """Requirement 9: Gemini errors are handled gracefully without crashing."""
    # Call with intentionally invalid/non-existent model and allow_fallback=False to test graceful failure response
    res = evaluate_conversation_with_gemini(
        "A: Hello\nB: Hi",
        ["Yes.", "No.", "Maybe."],
        ["Agreement", "Rejection", "Uncertain"],
        model="non-existent-model-xyz",
        allow_fallback=False
    )
    # Must return a dictionary with success=False and error description, without raising uncaught exception
    assert isinstance(res, dict)
    assert res["success"] is False
    assert res["error"] is not None

def test_10_excel_export_preserves_original_conversations_and_record_order(tmp_path):
    """Requirement 10: Excel export preserves original conversations and record order."""
    records = load_smart_replies_sheet(SAMPLE_PATH)
    out_file = str(tmp_path / "test_export.xlsx")
    
    export_data = []
    for r in records:
        export_data.append({
            "row_index": r["row_index"],
            "replies": ["1.Yes, that helps.", "2.No, that's not.", "3.What do you?"],
            "intents": ["Agreement", "Rejection", "Question"],
            "valid": "Valid"
        })
        
    export_corrected_workbook(SAMPLE_PATH, out_file, export_data)
    
    # Verify exported workbook
    wb_out = openpyxl.load_workbook(out_file)
    assert "Smart Replies" in wb_out.sheetnames
    ws_out = wb_out["Smart Replies"]
    
    for idx, r in enumerate(records):
        row_idx = r["row_index"]
        exported_chat = str(ws_out.cell(row_idx, 2).value)
        # Original conversation MUST be character-for-character identical
        assert exported_chat == r["original_chat"]


def test_11_universal_sheet_parsing_inline_and_intent_cleanup():
    """Verify inline numbered entries (no newlines) and trailing period cleanup in intents."""
    inline_resp = "1.Verify numbers from payroll.2.When does it close?3.My sincere regrets."
    parsed = parse_numbered_entries(inline_resp)
    assert parsed == ["Verify numbers from payroll.", "When does it close?", "My sincere regrets."]

    dirty_intents = "1.Agreement.\n2. Request \n3.Rejection."
    parsed_intents = parse_intent_entries(dirty_intents)
    assert parsed_intents == ["Agreement", "Request", "Rejection"]


def test_12_universal_sheet_loader_headerless_and_plural_headers(tmp_path):
    """Verify any arbitrary sheet (headerless, Sheet1-only, plural headers) loads and exports cleanly."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Custom_Data "
    # Row 1 is already data (headerless!)
    ws.append(["id_1", "Alice: Hi there.\nBob: Ready to start?", "1.Yes, I am.\n2.Not right now.\n3.What time?", "1.Agreement.\n2.Rejection\n3.Question"])
    ws.append(["id_2", "Alice: Great.\nBob: See you soon.", "1.Sure, see you.\n2.No, tomorrow instead.\n3.Where do we meet?", "1.Agreement\n2.Rejection\n3.Question"])
    src = str(tmp_path / "headerless.xlsx")
    wb.save(src)

    info = inspect_workbook(src)
    assert info["recommended_sheet"] == "Custom_Data "
    assert info["sheets"][0]["has_header"] is False
    assert info["sheets"][0]["row_count"] == 2

    recs, meta = load_sheet_records(src, "Custom_Data ")
    assert len(recs) == 2
    assert meta["has_header"] is False
    assert recs[0]["original_chat"] == "Alice: Hi there.\nBob: Ready to start?"
    assert recs[0]["intents"] == ["Agreement", "Rejection", "Question"]

    out = str(tmp_path / "headerless_out.xlsx")
    export_corrected_workbook(
        src,
        out,
        [{"row_index": 1, "replies": ["Yes, let's begin.", "No, maybe later.", "When is it?"], "intents": ["Agreement", "Rejection", "Question"], "valid": "Valid"}],
        sheet_name="Custom_Data "
    )
    wb_out = openpyxl.load_workbook(out)
    ws_out = wb_out["Custom_Data "]
    assert ws_out.cell(1, 2).value == "Alice: Hi there.\nBob: Ready to start?"
    assert "Yes, let's begin." in ws_out.cell(1, 3).value
    assert ws_out.cell(1, 5).value == "Valid"


def test_13_brutal_validator_catches_typos_cues_and_window_repetition():
    """Verify brutal deterministic checks catch spelling typos, question/intent mismatches, and 3-row window repetition."""
    # Spelling typo
    ok_gram, msg_gram = check_grammar_deterministic("That is defnitely good.")
    assert ok_gram is False
    assert "definitely" in msg_gram

    # Question cue mismatch
    ok_cue, msg_cue = check_intent_cue_mismatch("What do you think?", "Agreement")
    assert ok_cue is False

    # 3-row window repetition
    res = validate_deterministic_all(
        "A: Hello\nB: Need anything?",
        ["Yes, that works.", "No, skip it.", "What time now?"],
        ["Agreement", "Rejection", "Question"],
        prev_window=[["Yes, that works.", "Other.", "Else?"], ["A.", "B.", "C."]]
    )
    assert res["is_valid"] is False
    r15 = [r for r in res["conversation_level"] if r["rule_id"] == 15][0]
    assert r15["passed"] is False

    # Candidate strict verifier rejects 2-word candidate or duplicate intent
    ok_cand, reasons, _ = verify_candidate_strict("Yes sure.", "Agreement", ["Agreement"])
    assert ok_cand is False
    assert len(reasons) >= 2
