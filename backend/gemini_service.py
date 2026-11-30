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
                timeout=45000,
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
            if "PerDay" in err_str:
                _mark_cooldown(m, 600.0)
            elif "429" in err_str or "RESOURCE_EXHAUSTED" in err_str or "PerMinute" in err_str or "FreeTier" in err_str:
                _mark_cooldown(m, 50.0)
            elif "503" in err_str or "UNAVAILABLE" in err_str or "504" in err_str or "DEADLINE_EXCEEDED" in err_str:
                _mark_cooldown(m, 8.0)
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
   CRITICAL CHECK FOR GRATITUDE & CONTEXT: Check WHO gave advice/help vs WHO is replying next! If the responding speaker (NOT the last speaker) gave the advice/tip/reassurance, then replying "Thanks for the advice." / "Thanks for reassuring me." / "Thanks for your help." / "Thanks for telling me." / "Thanks for explaining that." / "Thanks for saying that." is BACKWARDS and FAILS Rule 2!
3. Naturalness: Sounds like authentic human conversation (no robotic phrasing).
4. Intent Accuracy: Assigned intent MUST accurately match the reply's true meaning AND obey every intent format rule below:
   - Agreement: Affirm/agree; prefer starting with "Yes," wherever it sounds natural without making it compulsory (e.g. "Yes, that would help.").
   - Rejection: Decline/refuse; MUST start with "No," (e.g. "No, I'll manage myself."). Rejections without leading "No," FAIL!
   - Request: Ask speaker to do/share something; MUST start with "Please " (e.g. "Please hold it steady."). Trailing ", please." or missing "Please " FAILS!
   - Question: Ask for info/clarification; MUST end with '?' (e.g. "Would that help?").
   - Suggestion: Propose a course of action (e.g. "Let's practise together.").
   - Uncertain: Express clear doubt or hesitation (e.g. "I'm still not sure.").
   - Disapproval: Express dissatisfaction or criticism (e.g. "That's not practical.").
   - Gratitude: USE SPARINGLY, ONLY when the LAST speaker genuinely offered help, gave support/advice, or invited/reassured the responder (e.g. "Thanks for your support."). If Gratitude is backwards or forced, reject it!
   - Apology: Express genuine regret (e.g. "Sorry about that.").
   Common traps to catch brutally:
   - Advice/directives ("Inform your coach.", "Try doing X.") -> Suggestion (or Request ONLY if starting with "Please "), NOT Rejection/Agreement!
   - Polite declines ("I'm not ready yet.", "Not today.") -> must start with "No," if labeled Rejection!
   - Replies must fit one of the 9 allowed intents accurately without inventing unaccepted categories.
5. Single Intent: Conveys ONLY ONE clear intent (not mixed).
8. Grammar & Sentence Formation: Zero spelling typos, zero dropped subjects ('Depends on stamina.', 'Hard to guess.', 'Happened to me too.'), zero missing verbs ('Both arms together?', 'No, half a lap.', 'Which wall first?'), zero missing direct objects after transitive verbs ('Okay, I'll try.', 'Good point, I'll ask.', 'I'd love to try.'), and zero awkward idioms ('I wish that too.', 'No, I'll buy mine.', 'No, aim faster.'). If a 3-word reply feels clipped or ungrammatical, ALWAYS use a complete, natural 4-word sentence!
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
  CRITICAL PERSPECTIVE CHECK: If the replying speaker is the one who gave advice/tips/reassurance in an earlier turn, do NOT make them say "Thanks for the advice/tip/reassuring me/your help/explaining that/your guidance"! That confuses who helped whom!
- Rule 3 (Naturalness): Authentic human speech.
- Rule 4 (Intent Accuracy & Prefix Rules): True meaning MUST match the assigned intent AND follow these strict rules:
  * Agreement: Prefer starting with "Yes," wherever it sounds natural, without making it compulsory (e.g. "Yes, that would help."). If an Agreement says "Okay, I'll try." or "Good idea, I will." or "That sounds very helpful.", prefer improving it to "Yes, ..." when natural!
  * Rejection: MUST start with "No," (e.g. "No, I'll manage myself."). Any Rejection missing "No," fails!
  * Request: MUST start with "Please " (e.g. "Please hold it steady."). Requests like "Keep me posted, please." or "Show me next time." MUST be rewritten to start with "Please "!
  * Question: MUST end with '?' (e.g. "Would that help?").
  * Suggestion: Propose a course of action (e.g. "Let's practise together.") — NEVER start a Suggestion with "Please " (reserved strictly for Request)!
  * Uncertain: Express clear doubt or hesitation (e.g. "I'm still not sure."). NEVER claim reassurance/certainty under Uncertain!
  * Disapproval: Express dissatisfaction or criticism (e.g. "That's not practical.").
  * Gratitude: Appropriate when the LAST speaker genuinely helped, advised, offered something (e.g. steps/goggles/company), reassured, comforted, or encouraged the responder (e.g. "Thanks, that's kind.", "Thanks for offering.", "Thanks for the suggestion.", "Thanks, that calms me.", "Thanks, that really helps.", "Thanks, I appreciate it."). Keep genuine Gratitude when the last turn actually helped/offered/comforted the responder! Set needs_fix: true ONLY if Gratitude is factually backwards (the responder gave the tip, not received it) or completely out of place on an unrelated question/complaint.
  * Apology: Express genuine regret (e.g. "Sorry about that.").
  * Trap 1: Advice ("Inform your coach.", "Try X.") is Suggestion, NOT Rejection/Agreement!
  * Trap 2: Polite declines ("I'm not ready yet.", "Not today.") -> if Rejection, MUST rewrite starting with "No,"!
  * Trap 3: Empathetic remarks must strictly fit one of the 9 allowed intents without forced assumptions.
- Rule 5 (Single Intent): Only ONE clear intent per reply.
- Rule 6 (Intent Uniqueness): All 3 replies in a conversation MUST have 3 DIFFERENT intents!
- Rule 7 (Word Count & Completeness): STRICTLY 3 or 4 words. CRITICAL RULE: BOTH 3-word AND 4-word replies are 100% VALID! Contractions ("that's", "it's", "I'll", "I'm", "I'd", "don't", "won't") count as 1 word (space-separated tokens) — NEVER miscount valid 4-word replies like "No, that's not necessary." as 5 words, NEVER flip negation meaning, and NEVER drop "to" from "It's hard to tell." (4 words) into broken "It's hard telling."! Whenever a 3-word reply feels clipped or drops a word, ALWAYS use a complete, natural 4-word sentence!
- Rule 8 (Grammar, Spelling & Complete Sentence Formation): ZERO typos, ZERO clipped fragments, ZERO dropped subjects ('Happened to me too.', 'Depends on stamina.' -> 'It depends on stamina.', 'Depends on your energy.' -> 'It depends on energy.', 'Hard to tell.' -> "It's hard to tell.", 'Not decided yet.' -> "I haven't decided yet.", "Not sure it'll work." -> "Maybe it won't work."), ZERO awkward 'hard telling' ('It\'s hard telling.' / 'It is hard telling.'), ZERO missing verbs ('Both arms together?', 'No, half a lap.' -> 'No, do half first.', 'No, alternate days.' -> 'No, try alternate days.', 'No, one more lap.' -> 'No, do one more.', 'Which wall first?', 'Please explain how goggles.'), ZERO orphaned auxiliaries ('Well, I do not.'), ZERO missing objects after transitive verbs ('Okay, I\'ll try.', 'Good idea, I\'ll try.', 'Okay, I\'ll count.', 'Okay, I\'ll practise.', 'Okay, I will practise.', 'Yes, I will try.', 'Good point, I\'ll ask.', 'I\'d love to try.'), ZERO missing articles ('No, trust coach.', 'That is plan.', 'Thanks for advice.', 'No, inform instructor first.', 'No, swim half lap.'), and ZERO awkward idioms/tense errors ('I wish that too.', 'No, aim faster.', 'No, I\'ll buy mine.', 'No, I order online.', 'No, stay put there.', 'No, rest first now.', 'Warm up first then.', 'No, take days.', 'No, swim laps.'). Preserve valid 4-word replies like "No, that's not necessary.", "No, that doesn't work.", "No, I'll order online.", and "No, stay put." verbatim! Always rewrite any awkward or fragmented phrase into a grammatically complete, natural 4-word sentence!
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
    intent_lower = target_intent.strip().lower()
    punct_rule = "Must end with a single question mark ('?')" if is_question else "Must end with a single full stop ('.')"
    intent_rule_map = {
        "agreement": "Prefer starting with 'Yes,' wherever it sounds natural (e.g. 'Yes, that would help.'), though not compulsory if awkward.",
        "rejection": "MUST start with 'No,' (e.g. \"No, I'll manage myself.\").",
        "request": "MUST start with 'Please ' (e.g. 'Please hold it steady.').",
        "question": "MUST end with '?' (e.g. 'Would that help?').",
        "suggestion": "Propose a course of action (e.g. \"Let's practise together.\") — NEVER start a Suggestion with 'Please '.",
        "uncertain": "Express clear doubt or hesitation (e.g. \"I'm still not sure.\").",
        "disapproval": "Express dissatisfaction or criticism (e.g. \"That's not practical.\").",
        "gratitude": "Only thank for something genuinely helpful in the chat (e.g. 'Thanks for your support.').",
        "apology": "Express genuine regret (e.g. 'Sorry about that.').",
    }
    intent_specific_rule = intent_rule_map.get(intent_lower, "")

    prompt = f"""
You are an expert Smart Reply generator for conversation validation.

CONVERSATION:
{chat}

TASK:
Generate ONE valid Smart Reply for the next responding speaker that satisfies ALL constraints:
1. Target Intent: "{target_intent}" (Must NOT overlap with sibling intents: {other_intents}). Rule: {intent_specific_rule}
2. Word Count & Grammar: STRICTLY 3 or 4 words counted by spaces (`that's`, `it's`, `I'll`, `don't` = 1 word each). CRITICAL: Never drop subjects, articles, or objects after transitive verbs (NEVER write "I will practise.", "Yes, I will try.", "It's hard telling.", "No, inform instructor first.", "No, swim half lap.", or "Well, I do not.")—ALWAYS use a complete, natural 4-word sentence!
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
     * Agreement: Prefer starting with "Yes," wherever it sounds natural ("Yes, that would help.").
     * Rejection: MUST start with "No," ("No, I'll manage myself.").
     * Apology: ONLY when expressing genuine regret ("Sorry about that.", "Sorry, I can't join.", "Sorry your legs hurt.").
     * Gratitude: USE SPARINGLY, ONLY when the speaker actually gave support, advice, reassurance, or an offer ("Thanks for your support.", "Thanks for the offer.").
     * Request: MUST start with "Please " ("Please hold it steady.", "Please keep me posted.", "Please tell the coach.").
     * Disapproval: Express dissatisfaction or criticism naturally ("That's not practical.", "That sounds too harsh.").
     * Suggestion: Propose a course of action ("Let's practise together.", "Try taking it slow.").
     * Uncertain: Express clear doubt or hesitation ("I'm still not sure.").
     * Question: Must end with '?' ("Would that help?").
2. PREFER REWRITING SLOTS FROM `OVERUSED intents` FIRST, keeping `UNDERUSED intents` (and genuine natural fits) untouched. Use `Gratitude` sparingly — do not add Gratitude unless the speaker truly gave help/support.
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
