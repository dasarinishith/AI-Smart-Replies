import os
import re
import json
import time
import threading
import logging
from typing import List, Dict, Any, Optional
from dotenv import load_dotenv

# Ensure environment variables are loaded
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

logger = logging.getLogger("gemini_service")

# Recommended models ordered by reliability, speed, and quota availability
MODEL_FALLBACK_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemma-4-26b-a4b-it",
    "gemini-3.8-flash"
]
FAST_FALLBACK_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemma-4-26b-a4b-it",
    "gemini-3.8-flash"
]
DEFAULT_MODEL = MODEL_FALLBACK_CHAIN[0]

# Track temporarily rate-limited / overloaded models and cache client per API key
MODEL_COOLDOWN: Dict[str, float] = {}
COOLDOWN_LOCK = threading.Lock()
_CLIENT_LOCK = threading.Lock()
_CLIENT_CACHE: Dict[str, Any] = {"key": None, "client": None}

def get_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "")
    return key.strip()

def get_client():
    api_key = get_api_key()
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not configured in backend/.env")
    with _CLIENT_LOCK:
        if _CLIENT_CACHE["client"] is not None and _CLIENT_CACHE["key"] == api_key:
            return _CLIENT_CACHE["client"]
        from google import genai
        from google.genai import types
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=25000,
                retry_options=types.HttpRetryOptions(attempts=1)
            )
        )
        _CLIENT_CACHE["key"] = api_key
        _CLIENT_CACHE["client"] = client
        return client

def _clean_json_text(raw_text: str) -> str:
    s = (raw_text or "").strip()
    fence_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', s, flags=re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(s):
        if ch in "{[":
            try:
                _, end = decoder.raw_decode(s[idx:])
                return s[idx:idx + end].strip()
            except json.JSONDecodeError:
                continue
    return s

def _is_in_cooldown(model_name: str) -> bool:
    now = time.time()
    with COOLDOWN_LOCK:
        until = MODEL_COOLDOWN.get(model_name, 0.0)
        return now < until

def _mark_cooldown(model_name: str, seconds: float = 60.0):
    with COOLDOWN_LOCK:
        MODEL_COOLDOWN[model_name] = time.time() + seconds

def _call_gemini_json(prompt: str, model: str = DEFAULT_MODEL, allow_fallback: bool = True, fast_mode: bool = False, temperature: float = 0.15) -> Dict[str, Any]:
    try:
        client = get_client()
    except Exception as e:
        logger.warning(f"Could not initialize Gemini client: {e}")
        return {"success": False, "data": None, "error": "Gemini API client unavailable. Check GEMINI_API_KEY in settings."}

    chain = FAST_FALLBACK_CHAIN if fast_mode else MODEL_FALLBACK_CHAIN
    if allow_fallback:
        ordered = [model] + [m for m in chain if m != model]
        # Skip models currently in cooldown completely so we don't stall on exhausted quotas
        active_models = [m for m in ordered if not _is_in_cooldown(m)]
        if not active_models:
            return {"success": False, "data": None, "error": "All models are temporarily rate-limited/in cooldown."}
        models_to_try = active_models
    else:
        models_to_try = [model]

    last_err = None

    for m in models_to_try:
        try:
            cfg = {"temperature": temperature}
            # Gemma models may not accept response_mime_type='application/json' cleanly on all endpoints
            if not m.startswith("gemma"):
                cfg["response_mime_type"] = "application/json"
            response = client.models.generate_content(
                model=m,
                contents=prompt,
                config=cfg
            )
            cleaned = _clean_json_text(response.text)
            data = json.loads(cleaned)
            return {"success": True, "data": data, "model_used": m, "error": None}
        except Exception as e:
            last_err = e
            err_str = str(e)
            if "PerDay" in err_str or "FreeTier" in err_str:
                _mark_cooldown(m, 600.0)
            elif "429" in err_str or "503" in err_str or "RESOURCE_EXHAUSTED" in err_str or "UNAVAILABLE" in err_str or "504" in err_str:
                _mark_cooldown(m, 90.0)
            logger.warning(f"Gemini call failed with model {m}: {e}")

    return {"success": False, "data": None, "error": str(last_err)}

def evaluate_conversation_with_gemini(
    chat: str,
    replies: List[str],
    intents: List[str],
    model: str = DEFAULT_MODEL,
    allow_fallback: bool = True
) -> Dict[str, Any]:
    """
    Brutally evaluates a single conversation and its 3 replies across all 11 semantic criteria.
    """
    prompt = f"""
You are a BRUTALLY STRICT linguistic and conversational QA auditor for the Smart Replies Validation Platform.
Do NOT be lenient. Flag every flaw in context, perspective, intent accuracy, grammar, spelling, tone, assumptions, or clarity.

=== CONVERSATION (Strictly Read-Only) ===
{chat}

=== 3 PROPOSED REPLIES & ASSIGNED INTENTS ===
Reply 1: "{replies[0] if len(replies) > 0 else ''}" | Assigned Intent: "{intents[0] if len(intents) > 0 else ''}"
Reply 2: "{replies[1] if len(replies) > 1 else ''}" | Assigned Intent: "{intents[1] if len(intents) > 1 else ''}"
Reply 3: "{replies[2] if len(replies) > 2 else ''}" | Assigned Intent: "{intents[2] if len(intents) > 2 else ''}"

=== STRICT AUDIT RULES ===
1. Contextual Relevance: Directly responds to the final turn and overall thread.
2. Speaker Perspective: Must speak FROM the person who responds NEXT (never speaking as the last speaker!).
3. Naturalness: Sounds like authentic human conversation (no robotic phrasing).
4. Intent Accuracy: Assigned intent MUST accurately match the reply's true meaning among:
   [Agreement, Rejection, Uncertain, Question, Suggestion, Disapproval, Request, Gratitude, Apology].
   Common traps to catch brutally:
   - Advice/directives ("Inform your coach.", "Try doing X.") -> Suggestion or Request (NOT Rejection/Agreement!).
   - Polite declines ("I'm not ready yet.", "Not today.") -> Rejection (NOT Disapproval!).
   - Replies must fit one of the 9 allowed intents accurately without inventing unaccepted categories.
5. Single Intent: Conveys ONLY ONE clear intent (not mixed).
8. Grammar: Zero spelling typos, zero missing articles/pronouns/objects (e.g. 'Don't call silly.', 'That is plan.', 'No, trust coach.', 'Thanks for advice.', 'No, wait later.'). If a 3-word reply sounds ungrammatical or clipped, it MUST be rewritten as a complete 4-word sentence!
9. Tone: Simple, conversational, natural register matching the chat. NO repetitive filler adverbs like "honestly" or "truly" (especially at the end like ", honestly.").
10. Logical Consistency: Makes logical sense given everything said prior.
11. Redundancy: No filler or repetitive phrasing.
12. Assumptions: Does not invent facts, prices, events, or plans not supported by the chat.
13. Clarity: Unambiguous and immediately clear.

Return ONLY valid JSON:
{{
  "overall_summary": "string",
  "replies": [
    {{
      "reply_index": 1,
      "contextual_relevance": {{"passed": true, "reason": "..."}},
      "speaker_perspective": {{"passed": true, "reason": "..."}},
      "naturalness": {{"passed": true, "reason": "..."}},
      "intent_accuracy": {{"passed": true, "reason": "..."}},
      "single_intent": {{"passed": true, "reason": "..."}},
      "grammar": {{"passed": true, "reason": "..."}},
      "tone": {{"passed": true, "reason": "..."}},
      "logical_consistency": {{"passed": true, "reason": "..."}},
      "redundancy": {{"passed": true, "reason": "..."}},
      "assumptions": {{"passed": true, "reason": "..."}},
      "clarity": {{"passed": true, "reason": "..."}}
    }},
    {{"reply_index": 2, ...}},
    {{"reply_index": 3, ...}}
  ]
}}
"""
    res = _call_gemini_json(prompt, model=model, allow_fallback=allow_fallback, temperature=0.1)
    if not res["success"]:
        return {"success": False, "data": None, "error": res["error"]}
    return res

def audit_and_fix_batch_with_gemini(
    items: List[Dict[str, Any]],
    model: str = DEFAULT_MODEL,
    fast_mode: bool = True
) -> Dict[str, Any]:
    """
    High-speed batched deep audit & auto-correction for arbitrary Excel sheets.
    """
    items_block = []
    for item in items:
        det_notes = item.get("det_failures", {})
        items_block.append({
            "conv_id": item["id"],
            "chat": item["chat"],
            "replies": [
                {
                    "reply_index": idx + 1,
                    "text": item["replies"][idx] if idx < len(item["replies"]) else "",
                    "intent": item["intents"][idx] if idx < len(item["intents"]) else "",
                    "python_failures": det_notes.get(idx, [])
                }
                for idx in range(3)
            ]
        })

    prompt = f"""
You are a BRUTALLY ACCURATE conversational QA auditor and smart-reply fixer.
Analyze EVERY conversation below with ZERO leniency.

ALLOWED INTENTS (ONLY these 9):
Agreement, Rejection, Uncertain, Question, Suggestion, Disapproval, Request, Gratitude, Apology

STRICT RULES FOR EVERY REPLY:
- Rule 1 (Contextual Relevance): Directly answers the last speaker's message.
- Rule 2 (Speaker Perspective): Spoken by the OTHER participant (the responder, NOT the last speaker).
- Rule 3 (Naturalness): Authentic human speech.
- Rule 4 (Intent Accuracy): True meaning MUST match the assigned intent!
  * Trap 1: Advice ("Inform your coach.", "Try X.") is Suggestion, NOT Rejection/Agreement!
  * Trap 2: Declining ("I'm not ready yet.", "Maybe later.") is Rejection/Uncertain, NOT Disapproval!
  * Trap 3: Empathetic/acknowledging remarks ("That sounds exhausting.") must align strictly with one of the 9 allowed intents (e.g. Agreement if affirming, or replace with a clear Agreement/Question/Suggestion).
- Rule 5 (Single Intent): Only ONE clear intent per reply.
- Rule 6 (Intent Uniqueness): All 3 replies in a conversation MUST have 3 DIFFERENT intents!
- Rule 7 (Word Count & Completeness): STRICTLY 3 or 4 words. CRITICAL RULE: BOTH 3-word AND 4-word replies are 100% VALID! NEVER mark a grammatically complete 4-word reply as failing Word Count, and NEVER shorten a natural 4-word reply into a clipped 3-word phrase! Whenever a 3-word reply feels clipped, drops an article/pronoun/object, or doesn't make grammatical sense, ALWAYS use a complete, natural 4-word sentence!
- Rule 8 (Grammar/Spelling): ZERO typos and ZERO clipped/broken grammar (reject e.g. 'Don't call silly.', 'No, trust coach.', 'That is plan.', 'Thanks for advice.', 'No, deadlines stress.', 'No, wait later.', 'No, splashes fine.', 'Warm up first, then.', 'How small steps?').
- Rule 9 (Tone & No Filler Overuse): Natural conversational tone. NEVER use repetitive filler words like "honestly" or "truly" (especially at the end like ", honestly." or ", truly.").
- Rule 10 (Logical Consistency): Logically consistent with prior turns.
- Rule 11 (Redundancy): No duplicated words, no overused filler adverbs ('honestly'/'truly'), and no duplicate replies in same conversation.
- Rule 12 (Assumptions): Do not invent unsupported facts.
- Rule 13 (Clarity): Clear and concise.
- Rule 14 (Punctuation): Question intent MUST end with '?'. All other 8 intents MUST end with '.'.

INPUT CONVERSATIONS (JSON):
{json.dumps(items_block, ensure_ascii=False)}

TASK:
For EACH conversation and EACH of its 3 replies:
1. Check `python_failures` AND run your brutal semantic audit on all rules above.
2. List EVERY failed rule in `failed_rules` (empty list `[]` ONLY if the original reply is 100% compliant across ALL rules!).
   Each failed rule entry: {{"rule_id": int, "rule_name": "string", "reason": "brutal explanation"}}
3. Provide:
   - `needs_fix`: boolean (true if ANY rule failed!)
   - `suggested_reply`: A 100% compliant 3-4 word reply (STRICTLY 3-4 words! Ending with '?' if Question else '.').
   - `suggested_intent`: One of the 9 allowed intents, GUARANTEED to be distinct from the other 2 replies' `suggested_intent`s in the same conversation!
   - `fix_reason`: Short clear explanation of what was wrong and how the fix solves it.

Return ONLY valid JSON:
{{
  "results": [
    {{
      "conv_id": 123,
      "replies": [
        {{
          "reply_index": 1,
          "passed_ai": true,
          "failed_rules": [],
          "needs_fix": false,
          "suggested_reply": "Yes, that works.",
          "suggested_intent": "Agreement",
          "fix_reason": "Already compliant."
        }},
        {{"reply_index": 2, ...}},
        {{"reply_index": 3, ...}}
      ]
    }}
  ]
}}
"""
    return _call_gemini_json(prompt, model=model, allow_fallback=True, fast_mode=fast_mode, temperature=0.1)

def generate_improved_reply_gemini(
    chat: str,
    target_intent: str,
    other_intents: List[str],
    failing_reasons: List[str],
    model: str = DEFAULT_MODEL,
    fast_mode: bool = True
) -> Dict[str, Any]:
    """
    Fast, focused single-reply generator strictly adhering to 3-4 words, punctuation, and distinct intent.
    """
    is_question = target_intent.strip().lower() == "question"
    punct_rule = "Must end with a single question mark ('?')" if is_question else "Must end with a single full stop ('.')"

    prompt = f"""
You are an expert Smart Reply generator for conversation validation.

CONVERSATION:
{chat}

TASK:
Generate ONE valid Smart Reply for the next responding speaker that satisfies ALL constraints:
1. Target Intent: "{target_intent}" (Must NOT overlap with sibling intents: {other_intents})
2. Word Count & Grammar: STRICTLY 3 or 4 words. CRITICAL: Never drop articles or objects to force 3 words—if a 3-word reply doesn't make full grammatical sense, ALWAYS use a complete, natural 4-word sentence!
3. Punctuation: {punct_rule}.
4. Tone & Clean Phrasing: Natural, simple, conversational. NEVER use filler words like "honestly" or "truly".
5. Speaker Perspective: Speaks as the person responding NEXT to the last turn.
6. Must directly fix these issues: {', '.join(failing_reasons) if failing_reasons else 'Ensure 100% accuracy.'}

Return ONLY valid JSON:
{{
  "reply": "Three word reply.",
  "intent": "{target_intent}",
  "word_count": 3,
  "reasoning": "brief explanation"
}}
"""
    return _call_gemini_json(prompt, model=model, allow_fallback=True, fast_mode=fast_mode, temperature=0.25)


def generate_balanced_replies_batch_with_gemini(
    items: List[Dict[str, Any]],
    underused_intents: Optional[List[str]] = None,
    overused_intents: Optional[List[str]] = None,
    model: str = DEFAULT_MODEL
) -> Dict[str, Any]:
    """
    Context-aware intent balancing:
    Given a batch of conversations, identifies which overused slots (e.g. Agreement, Rejection)
    can GENUINELY and NATURALLY be rewritten into underused intents (e.g. Apology, Disapproval,
    Request, Gratitude) WITHOUT ever violating contextual relevance, speaker perspective,
    or introducing unsupported assumptions.
    """
    under_str = ", ".join(underused_intents or ["Apology", "Disapproval", "Request", "Gratitude"])
    over_str = ", ".join(overused_intents or ["Agreement", "Rejection", "Suggestion", "Question", "Uncertain"])

    prompt = f"""
You are an expert conversational smart-reply author and dataset balancer.
Currently across the dataset:
- OVERUSED intents (too frequent): {over_str}
- UNDERUSED intents (need more natural examples): {under_str}

GOAL:
For each conversation below, diversify its 3 replies by replacing 1 (or 2) OVERUSED slots with UNDERUSED intents **ONLY WHEN THEY GENUINELY AND NATURALLY FIT THE EXACT CONVERSATION!**

ABSOLUTE NON-NEGOTIABLE RULES:
1. CONTEXTUAL RELEVANCE & ZERO ASSUMPTIONS:
   - ONLY rewrite a slot if the new intent fits the LAST TURN OF THE CHAT 100% naturally!
   - NEVER thank someone for a "tip", "advice", "offer", or "suggestion" unless they ACTUALLY gave one in the chat!
   - NEVER say "Sorry, I am busy" or "Sorry, I can't join" unless the last speaker ACTUALLY invited you or asked for a favor!
   - NEVER say "Sorry, I have none" unless the last speaker asked to borrow/use an item!
   - NEVER mix two intents (do NOT write "Sorry, I am unsure." — that mixes Apology + Uncertain!).
   - Examples of GENUINE natural fits:
     * Apology: ONLY when declining an invitation/request ("Sorry, I can't join.", "Sorry, I am busy.") OR expressing sympathy for pain/difficulty shared by the speaker ("Sorry your legs hurt.", "Sorry you felt nervous.").
     * Gratitude: ONLY when the speaker gave advice, reassurance, a helpful tip, or an offer ("Thanks for the tip.", "Thanks for offering that.", "Thanks for sharing that.").
     * Request: ONLY when asking the speaker for something logical next ("Please keep me posted.", "Please share those tips.", "Show me next time.").
     * Disapproval: ONLY when criticizing/objecting to something negative/risky/harsh in the chat ("He was too strict.", "That sounds pretty harsh.", "That doesn't sound safe.").
     * Question / Suggestion / Uncertain: Always make sure they fit naturally as well!
2. PREFER REWRITING `Agreement` AND `Rejection` SLOTS FIRST (since those are most overused!), keeping `Apology`, `Disapproval`, `Request`, `Gratitude` untouched.
3. 3 UNIQUE INTENTS PER CONVERSATION: All 3 final intents in each conversation MUST be strictly distinct among the 9 allowed categories:
   [Agreement, Rejection, Uncertain, Question, Suggestion, Disapproval, Request, Gratitude, Apology].
4. WORD COUNT & GRAMMAR: Strictly 3 or 4 words. ALWAYS use 4 words if 3 words drops an article/pronoun! Zero spelling typos.
5. NO FILLERS: NEVER use "honestly" or "truly".
6. PUNCTUATION: Question MUST end with '?'; all other 8 intents MUST end with '.'.
7. SPEAKER PERSPECTIVE: Reply strictly from the person responding NEXT to the last turn.
8. VARIETY: Do NOT repeat the exact same reply text across consecutive conversations!

INPUT CONVERSATIONS (JSON):
{json.dumps(items, ensure_ascii=False)}

Return ONLY valid JSON:
{{
  "results": [
    {{
      "conv_id": 123,
      "rewrites": [
        {{
          "reply_index": 1,
          "target_intent": "Disapproval",
          "reply": "That sounds too harsh."
        }}
      ]
    }}
  ]
}}
(If NO overused slot in a conversation can genuinely take an underused intent without sounding forced, return `"rewrites": []`!)
"""
    return _call_gemini_json(prompt, model=model, allow_fallback=True, fast_mode=True, temperature=0.3)
