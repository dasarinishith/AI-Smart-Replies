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
            "replies": ["Yes, that helps.", "No, that won't.", "What do you mean?"],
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


def test_14_filler_word_and_telegraphic_grammar_checks():
    """Verify overused filler words ('honestly'/'truly') and ungrammatical 3-word phrases are rejected."""
    from validator import check_redundancy_deterministic
    # Overused filler words
    ok_f1, msg_f1 = check_redundancy_deterministic("Not sure, honestly.")
    assert ok_f1 is False and "honestly" in msg_f1.lower()
    ok_f2, msg_f2 = check_redundancy_deterministic("That's impressive, truly.")
    assert ok_f2 is False and "truly" in msg_f2.lower()

    # Ungrammatical clipped 3-word phrases that should be 4 words
    for bad in [
        "Don't call silly.",
        "That is plan.",
        "No, trust coach.",
        "Thanks for advice.",
        "No, wait later.",
        "No, deadlines stress.",
        "No, splashes fine.",
        "Warm up first, then.",
    ]:
        ok_g, _ = check_grammar_deterministic(bad)
        assert ok_g is False, f"Expected telegraphic grammar rejection for: {bad}"

    # Complete grammatical 4-word fixes must pass!
    for good in [
        "Don't call it silly.",
        "That's a good plan.",
        "No, trust your coach.",
        "Thanks for the advice.",
        "No, wait until later.",
        "No, deadlines cause stress.",
        "No, splashing is fine.",
        "Always warm up first.",
    ]:
        ok_g, msg_g = check_grammar_deterministic(good)
        assert ok_g is True, f"Expected pass for '{good}', got: {msg_g}"


def test_15_balanced_intent_distribution():
    """Verify compute_balanced_intent_plan evenly balances all 9 intents without breaking 3-unique-intents rule."""
    import collections
    from reply_generator import compute_balanced_intent_plan
    sample_convs = []
    for idx in range(18):
        sample_convs.append({
            "id": idx + 1,
            "original_chat": f"A: Sample swimming conversation {idx}?\nB: My arm hurts a little.",
            "replies": [
                {"current_intent": "Agreement"},
                {"current_intent": "Rejection"},
                {"current_intent": "Suggestion"}
            ]
        })
    plan = compute_balanced_intent_plan(sample_convs)
    counts = collections.Counter()
    for cv in sample_convs:
        cid = cv["id"]
        ints = [r["current_intent"] for r in cv["replies"]]
        for r_idx, new_i in plan.get(cid, {}).items():
            ints[r_idx - 1] = new_i
        assert len(set(ints)) == 3
        for x in ints:
            counts[x] += 1
    assert len(counts) == 9
    # 18 * 3 = 54 replies / 9 intents = exactly 6 of each!
    for intent in ALLOWED_INTENTS:
        assert counts[intent] == 6


def test_16_fallback_templates_and_grammar_fixes():
    """Verify every fallback template, question 'No ' handling, None guard, and grammar messages."""
    from reply_generator import _create_template_fallback
    from validator import TELEGRAPHIC_GRAMMAR_PATTERNS, check_redundancy_deterministic

    # Every fallback candidate across all 9 intents must pass strict 3-4 word & punctuation validation
    for intent in ALLOWED_INTENTS:
        avoid = []
        other = [i for i in ALLOWED_INTENTS if i != intent][:2]
        for _ in range(5):
            fb = _create_template_fallback(intent, other, avoid_replies=avoid)
            rep = fb["suggested_reply"]
            ok, reasons, wc = verify_candidate_strict(rep, intent, other)
            assert ok is True, f"Fallback '{rep}' for '{intent}' failed: {reasons}"
            assert wc in (3, 4)
            avoid.append(rep)

    # Valid question starting with "No " must not be rejected
    ok_q, msg_q = check_intent_cue_mismatch("No one showed up?", "Question")
    assert ok_q is True, msg_q

    # Null safety on check_redundancy_deterministic
    ok_none, _ = check_redundancy_deterministic(None)
    assert ok_none is True

    # Singular 'word' formatting and leading quoted lowercase check
    ok_1w, msg_1w, wc_1 = check_word_count("Wait.")
    assert ok_1w is False and wc_1 == 1 and "1 word)" in msg_1w
    ok_quote, _ = check_grammar_deterministic('"hello there today."')
    assert ok_quote is False

    # No rule guidance suggests 5-word replies
    for _, guidance in TELEGRAPHIC_GRAMMAR_PATTERNS:
        assert "4-5 words" not in guidance


def test_17_universal_excel_layouts_and_safety(tmp_path):
    """Verify title rows, split columns, 3-col headerless, col-5 notes preservation, merged cells, Chartsheets, and .xls errors."""
    from excel_processor import build_clean_workbook

    # 1. Title row above headers
    p1 = str(tmp_path / "title_above.xlsx")
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Data"
    ws.append(["Client Smart Replies Batch 2"])
    ws.append(["ID", "Chat", "Response", "Intent"])
    ws.append(["1", "A: Hi\nB: Help me?", "1.Yes, I can.\n2.No, not today.\n3.What happened?", "1.Agreement\n2.Rejection\n3.Question"])
    wb.save(p1)
    recs1, meta1 = load_sheet_records(p1, "Data")
    assert meta1["has_header"] is True
    assert len(recs1) == 1
    assert recs1[0]["original_chat"] == "A: Hi\nB: Help me?"

    # 2. Split Reply 1..3 and Intent 1..3 columns + export back to split columns
    p2 = str(tmp_path / "split_cols.xlsx")
    wb2 = openpyxl.Workbook(); ws2 = wb2.active
    ws2.append(["Conversation", "Reply 1", "Reply 2", "Reply 3", "Intent 1", "Intent 2", "Intent 3"])
    ws2.append(["A: Coffee?\nB: Please!", "Yes, coming now.", "No, maybe later.", "What size cup?", "Agreement", "Rejection", "Question"])
    wb2.save(p2)
    recs2, meta2 = load_sheet_records(p2)
    assert meta2["has_header"] is True
    assert recs2[0]["replies"] == ["Yes, coming now.", "No, maybe later.", "What size cup?"]
    assert recs2[0]["intents"] == ["Agreement", "Rejection", "Question"]
    out2 = str(tmp_path / "split_out.xlsx")
    export_corrected_workbook(p2, out2, [{
        "row_index": recs2[0]["row_index"],
        "replies": ["Sure, on it.", "No, skip coffee.", "Which size please?"],
        "intents": ["Agreement", "Rejection", "Question"],
        "valid": "Valid"
    }])
    wb2_out = openpyxl.load_workbook(out2)
    assert wb2_out.active.cell(2, 2).value == "Sure, on it."
    assert wb2_out.active.cell(2, 7).value == "Question"
    assert wb2_out.active.cell(2, 8).value == "Valid"

    # 3. Headerless 3-column sheet with single-line chat
    p3 = str(tmp_path / "headerless_3col.xlsx")
    wb3 = openpyxl.Workbook(); ws3 = wb3.active
    ws3.append(["Can you send the report?", "1.Yes, sending now.\n2.No, tomorrow morning.\n3.Which format?", "1.Agreement\n2.Rejection\n3.Question"])
    wb3.save(p3)
    recs3, _ = load_sheet_records(p3)
    assert recs3[0]["original_chat"] == "Can you send the report?"
    assert recs3[0]["replies"] == ["Yes, sending now.", "No, tomorrow morning.", "Which format?"]

    # 4. Headerless 5-column sheet where column 5 holds unrelated notes -> preserved on export
    p4 = str(tmp_path / "notes_col5.xlsx")
    wb4 = openpyxl.Workbook(); ws4 = wb4.active
    ws4.append(["1", "A: Hi\nB: Ok?", "1.Yes, sounds good.\n2.No, not today.\n3.What time?", "1.Agreement\n2.Rejection\n3.Question", "Reviewer Notes"])
    wb4.save(p4)
    out4 = str(tmp_path / "notes_out.xlsx")
    export_corrected_workbook(p4, out4, [{"row_index": 1, "replies": ["Yes, sounds good.", "No, not today.", "What time?"], "intents": ["Agreement", "Rejection", "Question"], "valid": "Valid"}])
    wb4_out = openpyxl.load_workbook(out4)
    assert wb4_out.active.cell(1, 5).value == "Reviewer Notes"
    assert wb4_out.active.cell(1, 6).value == "Valid"

    # 5. Merged cell target on row 3 + Chartsheet with chart skipped cleanly
    from openpyxl.chart import BarChart, Reference
    p5 = str(tmp_path / "merged_and_chart.xlsx")
    wb5 = openpyxl.Workbook(); ws5 = wb5.active
    ws5.append(["ID", "Chat", "Response", "Intent", "Valid"])
    ws5.append(["1", "A: Hi\nB: Fine.", "1.Yes, okay.\n2.No, wait.\n3.Why ask?", "1.Agreement\n2.Rejection\n3.Question", ""])
    ws5.append(["2", "A: Bye\nB: See ya.", "1.Sure, see you.\n2.No, stay longer.\n3.When next?", "1.Agreement\n2.Rejection\n3.Question", ""])
    ws5.merge_cells("E2:E3")
    cs5 = wb5.create_chartsheet("SummaryChart")
    chart = BarChart()
    chart.add_data(Reference(ws5, min_col=1, min_row=2, max_row=3))
    cs5.add_chart(chart)
    wb5.save(p5)
    info5 = inspect_workbook(p5)
    assert all(s["sheet_name"] != "SummaryChart" for s in info5["sheets"])
    out5 = str(tmp_path / "merged_out.xlsx")
    export_corrected_workbook(p5, out5, [
        {"row_index": 2, "replies": ["Yes, that helps.", "No, wait here.", "Why ask now?"], "intents": ["Agreement", "Rejection", "Question"], "valid": "Valid"},
        {"row_index": 3, "replies": ["Sure, see you.", "No, stay longer.", "When is next?"], "intents": ["Agreement", "Rejection", "Question"], "valid": "Valid"},
    ])
    wb5_out = openpyxl.load_workbook(out5)
    assert wb5_out.active.cell(3, 5).value == "Valid"

    # 6. Legacy .xls binary raises clear ValueError + build_clean_workbook works
    p_xls = str(tmp_path / "legacy.xls")
    with open(p_xls, "wb") as f:
        f.write(b"not a zip")
    with pytest.raises(ValueError, match="legacy .xls"):
        inspect_workbook(p_xls)

    p_clean = str(tmp_path / "clean_rebuild.xlsx")
    build_clean_workbook(p_clean, [{"original_id": "10", "original_chat": "A: Hi\nB: Ready?", "replies": ["Yes, I am.", "No, later please.", "When to start?"], "intents": ["Agreement", "Rejection", "Question"], "valid": "Valid"}], sheet_name="CleanSheet")
    wb_clean = openpyxl.load_workbook(p_clean)
    assert wb_clean["CleanSheet"].cell(2, 2).value == "A: Hi\nB: Ready?"


def test_18_universal_validator_edge_cases():
    """Verify lowercase pronoun 'I', mixed question punctuation, intent swaps, and .xls endpoint rejection."""
    from fastapi import HTTPException
    from reply_generator import smart_local_repair
    from main import _validate_excel_filename

    ok_i1, _ = check_grammar_deterministic("Yes, i agree now.")
    ok_i2, _ = check_grammar_deterministic("Yes, i'm coming now.")
    assert ok_i1 is False and ok_i2 is False

    rep_i = smart_local_repair("Yes, i'm coming now.", "Agreement")
    assert rep_i and rep_i["suggested_reply"] == "Yes, I'm coming now."

    ok_p, _ = check_punctuation("What time..?", "Question")
    assert ok_p is False

    ok_swap1, _ = check_intent_cue_mismatch("Thanks for helping.", "Apology")
    ok_swap2, _ = check_intent_cue_mismatch("Sorry about that.", "Gratitude")
    assert ok_swap1 is False and ok_swap2 is False

    with pytest.raises(HTTPException) as exc:
        _validate_excel_filename("old_file.xls")
    assert exc.value.status_code == 400
    assert "Legacy .xls" in exc.value.detail


def test_19_production_hardening_checks(tmp_path):
    """Verify SQLite indexes/FK pragma, Gemma JSON cleanup, split-col falsy '0', and per-dataset job lock."""
    from fastapi import HTTPException
    from database import get_connection, init_db
    from gemini_service import _clean_json_text
    from main import _register_dataset_job, JOBS, JOBS_LOCK

    # 1. SQLite indexes and foreign_keys pragma
    init_db()
    conn = get_connection()
    try:
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk == 1
        idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert {
            "idx_conversations_dataset_row",
            "idx_conversations_dataset_status",
            "idx_replies_conv_idx",
            "idx_vr_conv",
            "idx_vr_reply",
        }.issubset(idx_names)
    finally:
        conn.close()

    # 2. _clean_json_text handles prose around fenced or unfenced JSON
    assert _clean_json_text('Here is the output:\n```json\n{"a": 1}\n```\nThanks!') == '{"a": 1}'
    assert _clean_json_text('Sure! {"results": [1, 2]} Hope this helps.') == '{"results": [1, 2]}'

    # 3. Split-column numeric 0 is preserved instead of coerced to ""
    p_zero = str(tmp_path / "split_zero.xlsx")
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Conversation", "Reply 1", "Reply 2", "Reply 3", "Intent 1", "Intent 2", "Intent 3"])
    ws.append(["A: Count?\nB: Ready?", 0, "No, skip.", "What next?", "Agreement", "Rejection", "Question"])
    wb.save(p_zero)
    recs_z, _ = load_sheet_records(p_zero)
    assert recs_z[0]["replies"][0] == "0"

    # 4. Concurrent job lock returns 409 for active dataset job
    with JOBS_LOCK:
        backup_jobs = dict(JOBS)
        JOBS.clear()
    try:
        j1 = _register_dataset_job(99999, {"status": "running"})
        with pytest.raises(HTTPException) as exc:
            _register_dataset_job(99999, {"status": "starting"})
        assert exc.value.status_code == 409
        with JOBS_LOCK:
            JOBS[j1["job_id"]]["status"] = "completed"
        j2 = _register_dataset_job(99999, {"status": "starting"})
        assert j2["job_id"] != j1["job_id"]
    finally:
        with JOBS_LOCK:
            JOBS.clear()
            JOBS.update(backup_jobs)


def test_20_final_polish_checks(tmp_path):
    """Verify JSON decoder with trailing braces, float ID formatting, stale upload cleanup, and unique generate-replies targets."""
    import time
    from database import get_connection
    from gemini_service import _clean_json_text
    from main import _cleanup_stale_uploads, generate_improved_replies, UPLOADS_DIR

    # 1. Trailing braces in prose after JSON don't break parsing
    assert _clean_json_text('Output: {"a": 1} Note: keep {x} intact.') == '{"a": 1}'

    # 2. Float integer ID in Excel loads as "1", not "1.0"
    p_flt = str(tmp_path / "float_ids.xlsx")
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["ID", "Chat", "Response", "Intent"])
    ws.append([1.0, "A: Hi\nB: Ready?", "1.Yes, I am.\n2.No, later.\n3.What time?", "1.Agreement\n2.Rejection\n3.Question"])
    wb.save(p_flt)
    recs, _ = load_sheet_records(p_flt)
    assert recs[0]["original_id"] == "1"

    # 3. Stale unreferenced upload file cleanup removes old abandoned preview files
    stale = os.path.join(UPLOADS_DIR, "_test_abandoned_preview.xlsx")
    with open(stale, "wb") as f:
        f.write(b"stale")
    old_ts = time.time() - 90000
    os.utime(stale, (old_ts, old_ts))
    _cleanup_stale_uploads(max_age_seconds=86400)
    assert not os.path.exists(stale)

    # 4. Pre-allocated intents stay unique even if DB row starts with duplicate/invalid intents
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO datasets (filename, sheet_name, total_conversations) VALUES ('_tmp.xlsx', 'Smart Replies', 1)")
        ds_id = cur.lastrowid
        cur.execute("INSERT INTO conversations (dataset_id, row_index, original_chat) VALUES (?, 2, 'A: Hello?\nB: Hi!')", (ds_id,))
        conv_id = cur.lastrowid
        for idx, intent in enumerate(["Agreement", "Agreement", "Information"], 1):
            cur.execute(
                "INSERT INTO replies (conversation_id, reply_index, original_reply_text, original_intent, current_reply_text, current_intent, status, word_count) VALUES (?, ?, 'Yes, sure.', ?, 'Yes, sure.', ?, 'invalid', 2)",
                (conv_id, idx, intent, intent)
            )
        conn.commit()
    try:
        resp = generate_improved_replies(conv_id)
        intents = [s.suggested_intent for s in resp.suggestions]
        assert len(set(intents)) == 3
        assert "Information" not in intents
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM datasets WHERE id = ?", (ds_id,))
            conn.commit()


def test_21_image_intent_prefix_rules():
    """Verify strict No, (Rejection), Please (Request), ? (Question), and Agreement/Gratitude/Disapproval/Apology rules."""
    from reply_generator import smart_local_repair

    # Rejection MUST start with "No,"
    ok_rej_bad, _ = check_intent_cue_mismatch("Not in deep water.", "Rejection")
    ok_rej_bad2, _ = check_intent_cue_mismatch("Please skip that idea.", "Rejection")
    ok_rej_ok, _ = check_intent_cue_mismatch("No, I'll manage myself.", "Rejection")
    assert ok_rej_bad is False and ok_rej_bad2 is False and ok_rej_ok is True

    # Request MUST start with "Please "
    ok_req_bad, _ = check_intent_cue_mismatch("Keep me posted, please.", "Request")
    ok_req_bad2, _ = check_intent_cue_mismatch("Show me next time.", "Request")
    ok_req_ok, _ = check_intent_cue_mismatch("Please hold it steady.", "Request")
    assert ok_req_bad is False and ok_req_bad2 is False and ok_req_ok is True

    # Local repair converts trailing ", please." cleanly into leading "Please ..."
    rep_req = smart_local_repair("Bring them along, please.", "Request")
    assert rep_req and rep_req["suggested_reply"] == "Please bring them along."

    # Non-compulsory Agreement works with or without "Yes,"
    ok_agr1, _ = check_intent_cue_mismatch("Yes, that would help.", "Agreement")
    ok_agr2, _ = check_intent_cue_mismatch("That sounds really helpful.", "Agreement")
    assert ok_agr1 is True and ok_agr2 is True

    # Examples from rule spec must all pass strict candidate verification
    examples = [
        ("Yes, that would help.", "Agreement"),
        ("No, I'll manage myself.", "Rejection"),
        ("Please hold it steady.", "Request"),
        ("Would that help?", "Question"),
        ("Let's practise together.", "Suggestion"),
        ("I'm still not sure.", "Uncertain"),
        ("That's not practical.", "Disapproval"),
        ("Thanks for your support.", "Gratitude"),
        ("Sorry about that.", "Apology"),
    ]
    for txt, intent in examples:
        ok, reasons, _ = verify_candidate_strict(txt, intent, [])
        assert ok is True, f"Rule example '{txt}' ({intent}) failed: {reasons}"


def test_22_auto_apply_never_creates_duplicate_intent(monkeypatch):
    """Verify _execute_brutal_audit_job keeps untouched valid intents locked so fixed slots never create Rule 6 duplicates."""
    from database import get_connection
    import main as app_main

    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO datasets (filename, sheet_name, total_conversations) VALUES ('_tmp_dup.xlsx', 'Smart Replies', 1)")
        ds_id = cur.lastrowid
        cur.execute("INSERT INTO conversations (dataset_id, row_index, original_chat) VALUES (?, 2, 'A: Hello.\nB: Breathe deeply while swimming.')", (ds_id,))
        conv_id = cur.lastrowid
        cur.execute("INSERT INTO replies (conversation_id, reply_index, original_reply_text, original_intent, current_reply_text, current_intent, status, word_count) VALUES (?, 1, 'Yes, that helps.', 'Agreement', 'Yes, that helps.', 'Agreement', 'valid', 3)", (conv_id,))
        cur.execute("INSERT INTO replies (conversation_id, reply_index, original_reply_text, original_intent, current_reply_text, current_intent, status, word_count) VALUES (?, 2, 'Keep posted.', 'Request', 'Keep posted.', 'Request', 'invalid', 2)", (conv_id,))
        cur.execute("INSERT INTO replies (conversation_id, reply_index, original_reply_text, original_intent, current_reply_text, current_intent, status, word_count) VALUES (?, 3, 'No, wait.', 'Uncertain', 'I am not sure.', 'Uncertain', 'valid', 4)", (conv_id,))
        conn.commit()

    def _mock_batch(items, model=None, fast_mode=True):
        # Mock Gemini attempting to rewrite failing Slot 2 into 'Uncertain' (colliding with untouched Slot 3!)
        return {
            "success": True,
            "data": {
                "results": [{
                    "conv_id": conv_id,
                    "replies": [
                        {"reply_index": 1, "passed_ai": True, "failed_rules": [], "needs_fix": False, "suggested_reply": "Yes, that helps.", "suggested_intent": "Agreement", "fix_reason": "OK"},
                        {"reply_index": 2, "passed_ai": False, "failed_rules": [{"rule_id": 4, "rule_name": "Intent Accuracy", "reason": "Missing Please"}], "needs_fix": True, "suggested_reply": "Maybe I am unsure.", "suggested_intent": "Uncertain", "fix_reason": "Rewritten"},
                        {"reply_index": 3, "passed_ai": True, "failed_rules": [], "needs_fix": False, "suggested_reply": "I am not sure.", "suggested_intent": "Uncertain", "fix_reason": "OK"},
                    ]
                }]
            }
        }

    monkeypatch.setattr(app_main, "audit_and_fix_batch_with_gemini", _mock_batch)
    try:
        with app_main.JOBS_LOCK:
            app_main.JOBS["_test_lock_job"] = {"job_id": "_test_lock_job", "dataset_id": ds_id, "auto_apply": True, "status": "starting", "processed": 0, "total": 1, "issues_detected": 0, "fixes_generated": 0, "fixes_applied": 0, "error": None}
        app_main._execute_brutal_audit_job("_test_lock_job", ds_id, True, "gemini-3.5-flash-lite")

        with get_connection() as conn:
            st = conn.execute("SELECT status FROM conversations WHERE id = ?", (conv_id,)).fetchone()["status"]
            rep_ints = [r["current_intent"] for r in conn.execute("SELECT current_intent FROM replies WHERE conversation_id = ? ORDER BY reply_index", (conv_id,)).fetchall()]
            assert len(set(rep_ints)) == 3, f"Expected 3 unique intents, got {rep_ints}"
            assert st == "approved"
    finally:
        with app_main.JOBS_LOCK:
            app_main.JOBS.pop("_test_lock_job", None)
        with get_connection() as conn:
            conn.execute("DELETE FROM datasets WHERE id = ?", (ds_id,))
            conn.commit()


def test_23_grammar_and_sentence_formation_rules():
    """Verify dropped-subject, missing-verb, missing-object, and awkward idiom fragments are caught and repaired cleanly."""
    from reply_generator import smart_local_repair

    bad_examples = [
        ("Happened to me too.", "Agreement"),
        ("Depends on your stamina.", "Uncertain"),
        ("Hard to tell.", "Uncertain"),
        ("Both arms together?", "Question"),
        ("Which wall first?", "Question"),
        ("Okay, I'll try.", "Agreement"),
        ("Good point, I'll ask.", "Agreement"),
        ("I wish that too.", "Agreement"),
        ("No, half a lap.", "Rejection"),
        ("No, I'll buy mine.", "Rejection"),
        ("No, aim faster.", "Rejection"),
        ("No, I've tried already.", "Rejection"),
        ("No, I order online.", "Rejection"),
        ("No, stay put there.", "Rejection"),
        ("Depends on your energy.", "Uncertain"),
        ("I'd love to try.", "Agreement"),
        ("Okay, I will practise.", "Agreement"),
        ("Yes, I will try.", "Agreement"),
        ("It's hard telling.", "Uncertain"),
        ("No, inform instructor first.", "Rejection"),
        ("No, swim half lap.", "Rejection"),
        ("No, rest first now.", "Rejection"),
        ("Well, I do not.", "Uncertain"),
        ("Not decided yet.", "Uncertain"),
        ("Warm up first then.", "Suggestion"),
        ("No, take days.", "Rejection"),
        ("No, swim laps.", "Rejection"),
    ]
    for bad_txt, intent in bad_examples:
        ok_g, _ = check_grammar_deterministic(bad_txt)
        assert ok_g is False, f"Expected grammar rejection for '{bad_txt}'"
        repaired = smart_local_repair(bad_txt, intent)
        assert repaired is not None, f"Expected local repair for '{bad_txt}'"
        ok_rep, reasons, _ = verify_candidate_strict(repaired["suggested_reply"], intent, [])
        assert ok_rep is True, f"Repaired '{repaired['suggested_reply']}' failed: {reasons}"
    assert smart_local_repair("I'd love to try.", "Agreement")["suggested_reply"] == "Yes, I'd love that."
    # Valid 'then' idiom ("See a doctor then.") must NOT be flagged
    assert check_grammar_deterministic("See a doctor then.")[0] is True
    # Suggestion starting with "Please " must fail cue check; Uncertain starting with "I will" fails cue check
    ok_pls_sugg, _, _ = verify_candidate_strict("Please warm up first.", "Suggestion", [])
    assert ok_pls_sugg is False
    ok_unc_commit, _, _ = verify_candidate_strict("I will try that.", "Uncertain", [])
    assert ok_unc_commit is False
    ok_goggles, _ = check_grammar_deterministic("Please explain how goggles.")
    assert ok_goggles is False
    for extra_bad in ("I can't say sure.", "No, not in deep.", "Warm up first then.", "No, take days."):
        assert check_grammar_deterministic(extra_bad)[0] is False
