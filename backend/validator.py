import re
from typing import List, Dict, Any, Optional, Tuple
from difflib import SequenceMatcher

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

RULE_NAMES = {
    1: "Contextual Relevance",
    2: "Speaker Perspective",
    3: "Naturalness",
    4: "Intent Accuracy",
    5: "Single Intent",
    6: "Intent Uniqueness",
    7: "Word Count",
    8: "Grammar",
    9: "Tone",
    10: "Logical Consistency",
    11: "Redundancy",
    12: "Assumptions",
    13: "Clarity",
    14: "Punctuation",
    15: "Repetition"
}

COMMON_TYPOS = {
    "defnitely": "definitely",
    "definately": "definitely",
    "recieve": "receive",
    "seperate": "separate",
    "occured": "occurred",
    "untill": "until",
    "tommorow": "tomorrow",
    "tommorrow": "tomorrow",
    "swiming": "swimming",
    "beginer": "beginner",
    "embarassed": "embarrassed",
    "neccessary": "necessary",
    "becuase": "because",
    "becuse": "because",
    "beacuse": "because",
    "teh": "the",
    "alot": "a lot",
    "wierd": "weird",
    "goverment": "government",
    "accomodate": "accommodate",
    "calender": "calendar",
    "exagerate": "exaggerate",
    "buisness": "business",
    "wich": "which",
    "thier": "their",
    "recieved": "received",
    "thnaks": "thanks",
    "thansk": "thanks",
    "helfpul": "helpful",
    "probaly": "probably",
    "probly": "probably",
    "realy": "really",
    "shoudl": "should",
    "coudl": "could",
    "woudl": "would",
    "plase": "please",
    "plese": "please",
    "availabe": "available",
    "tomorow": "tomorrow",
    "todya": "today",
    "havent": "haven't",
    "hasnt": "hasn't",
    "hadnt": "hadn't",
    "dont": "don't",
    "cant": "can't",
    "wont": "won't",
    "didnt": "didn't",
    "doesnt": "doesn't",
    "isnt": "isn't",
    "arent": "aren't",
    "wasnt": "wasn't",
    "werent": "weren't",
    "shouldnt": "shouldn't",
    "couldnt": "couldn't",
    "wouldnt": "wouldn't",
    "youre": "you're",
    "theyre": "they're",
    "thats": "that's",
    "whats": "what's",
    "ive": "I've",
    "im": "I'm"
}

QUESTION_STARTERS = (
    "what ", "why ", "how ", "when ", "where ", "who ", "which ", "whose ", "whom ",
    "is ", "are ", "was ", "were ", "do ", "does ", "did ", "can ", "could ",
    "would ", "should ", "will ", "have ", "has ", "may ", "might ", "isn't ",
    "aren't ", "don't ", "doesn't ", "didn't ", "can't ", "won't ", "wouldn't "
)

def count_words(text: str) -> int:
    """
    Counts words in a reply string accurately.
    """
    if not text:
        return 0
    cleaned = text.strip()
    tokens = [t for t in cleaned.split() if t]
    return len(tokens)

def check_word_count(text: str) -> Tuple[bool, str, int]:
    """
    Rule 7: Every reply must contain strictly 3–4 words (use 4 words if 3 words sounds clipped or incomplete).
    """
    if not text or not text.strip():
        return False, "Failed: Reply is empty (0 words). Must be strictly 3–4 words.", 0
    wc = count_words(text)
    unit = "word" if wc == 1 else "words"
    if wc in (3, 4):
        return True, f"Passed: Reply contains {wc} words.", wc
    elif wc < 3:
        return False, f"Failed: Too short ({wc} {unit}). Must be strictly 3–4 words.", wc
    else:
        return False, f"Failed: Too long ({wc} {unit}). Must be strictly 3–4 words.", wc

def check_punctuation(text: str, intent: str) -> Tuple[bool, str]:
    """
    Rule 14: Questions must end with a single question mark; other replies must end with a single full stop.
    """
    if not text or not text.strip():
        return False, "Failed: Reply is empty."
        
    trimmed = text.strip()
    is_question_intent = intent.strip().lower() == "question"

    if re.search(r'[.?!]{2,}$', trimmed):
        return False, "Failed: Repeated or mixed ending punctuation is not allowed."
    
    if is_question_intent:
        if trimmed.endswith("?"):
            return True, "Passed: Question ends with '?'."
        else:
            return False, f"Failed: Question intent must end with '?'. Found: '{trimmed[-1]}'"
    else:
        if trimmed.endswith("."):
            return True, "Passed: Non-question reply ends with a full stop '.'."
        elif trimmed.endswith("?"):
            return False, f"Failed: Non-question intent '{intent}' cannot end with '?'."
        elif trimmed.endswith("!"):
            return False, "Failed: Reply ends with '!' instead of standard full stop '.'."
        else:
            last_char = trimmed[-1] if trimmed else ""
            return False, f"Failed: Reply must end with a full stop '.'. Found: '{last_char}'"

def check_intent_validity(intent: str) -> Tuple[bool, str]:
    """
    Rule 4 (allowed categories): Checks if intent is one of the 9 supported categories.
    """
    if not intent or not intent.strip():
        return False, "Failed: Intent is empty."
    
    clean_intent = intent.strip().rstrip('.').strip()
    for allowed in ALLOWED_INTENTS:
        if clean_intent.lower() == allowed.lower():
            return True, f"Passed: Valid intent category '{allowed}'."
            
    return False, f"Failed: '{clean_intent}' is not one of the 9 allowed intent categories."

def check_intent_cue_mismatch(text: str, intent: str) -> Tuple[bool, str]:
    """
    Rule 4 (Deterministic cue verification): Detects glaring intent/text mismatches.
    """
    if not text or not intent:
        return True, "Checked."
    t = text.strip()
    t_lower = t.lower()
    i_lower = intent.strip().lower()
    
    if i_lower != "question" and t.endswith("?"):
        return False, f"Failed: Reply ends with '?' (interrogative) but intent is '{intent}'."
    if i_lower != "question" and t_lower.startswith(("what ", "why ", "how ", "when ", "where ", "who ", "which ")):
        return False, f"Failed: Interrogative phrasing '{t}' mismatches assigned intent '{intent}'."
    if i_lower == "question" and t_lower.startswith(("yes,", "no,", "yes ", "no.", "no i ", "no it ", "no that ", "sure,", "thanks", "thank you", "sorry")):
        return False, f"Failed: Reply '{t}' starts like a statement/response, not a Question."
    if i_lower == "apology" and re.search(r'\b(thank|thanks|grateful|appreciate)\b', t_lower) and not re.search(r'\b(sorry|apologize|apologies)\b', t_lower):
        return False, f"Failed: Reply '{t}' expresses Gratitude, not Apology."
    if i_lower == "gratitude" and t_lower.startswith(("sorry", "i apologize", "my apologies")) and not re.search(r'\b(thank|thanks|grateful|appreciate)\b', t_lower):
        return False, f"Failed: Reply '{t}' expresses Apology, not Gratitude."
    if i_lower == "agreement" and t_lower.startswith(("no,", "sorry,", "i disagree")):
        return False, f"Failed: Reply '{t}' uses negative phrasing for 'Agreement'."
    if i_lower == "rejection" and not t.startswith("No,"):
        return False, f"Failed: Rejection reply '{t}' must start with 'No,' (e.g. \"No, I'll manage myself.\")."
    if i_lower == "request" and not re.match(r'^Please\s+\S', t):
        return False, f"Failed: Request reply '{t}' must start with 'Please ' (e.g. 'Please hold it steady.')."
    if i_lower == "suggestion" and re.match(r'^Please\s+\S', t):
        return False, f"Failed: Suggestion reply '{t}' cannot start with 'Please ' (reserved for Request); propose action like \"Let's ...\"."
    if i_lower == "uncertain" and re.match(r"^(?:yes,|i\s+will\s+|i['’]ll\s+)", t_lower):
        return False, f"Failed: Uncertain reply '{t}' expresses commitment/agreement instead of doubt or hesitation."
    return True, "Passed: No deterministic intent cue mismatch."

def check_intent_uniqueness(intents: List[str]) -> Tuple[bool, str]:
    """
    Rule 6: All three replies must have different intents.
    """
    if len(intents) != 3:
        return False, f"Failed: Expected 3 intents, got {len(intents)}."
        
    normalized = [i.strip().rstrip('.').strip().lower() for i in intents if i and i.strip()]
    if len(normalized) != 3:
        return False, "Failed: One or more intents are empty."
        
    unique_set = set(normalized)
    if len(unique_set) == 3:
        return True, "Passed: All 3 replies have distinct intent categories."
    else:
        duplicates = [i for i in unique_set if normalized.count(i) > 1]
        dup_names = ", ".join([d.capitalize() for d in duplicates])
        return False, f"Failed: Duplicate intent found: {dup_names}. All 3 intents must be unique."

TELEGRAPHIC_GRAMMAR_PATTERNS = [
    (r'\bcall\s+silly\b', "Missing object: e.g. 'Don't call it silly.' (4 words)"),
    (r'\bthat\s+is\s+(plan|victory|idea)\b', "Missing article 'a': e.g. 'That's a good plan.' (4 words)"),
    (r'\btake\s+rest\b', "Missing determiner: e.g. 'Yes, take some rest.' (4 words)"),
    (r'\btrust\s+coach\b', "Missing determiner: e.g. 'No, trust your coach.' (4 words)"),
    (r'\bfor\s+advice\b', "Missing article 'the': e.g. 'Thanks for the advice.' (4 words)"),
    (r'\bare\s+steps\b', "Missing article 'the': e.g. 'Where are the steps?' (4 words)"),
    (r'\buse\s+board\b', "Missing article 'the/a': e.g. 'No, use a kickboard.' (4 words)"),
    (r'\bhold\s+wall\b', "Missing article 'the': e.g. 'Hold the wall occasionally.' (4 words)"),
    (r'\bdeadlines\s+stress[\.\?!]$', "Incomplete verb: e.g. 'No, deadlines cause stress.' (4 words)"),
    (r'\bsplashes\s+fine\b', "Missing verb: e.g. 'No, splashing is fine.' (4 words)"),
    (r'\bwait\s+later\b', "Ungrammatical phrasing: e.g. 'No, wait until later.' (4 words)"),
    (r'\bfind\s+rhythm\b', "Missing determiner: e.g. 'No, find your rhythm.' (4 words)"),
    (r'\bkeep\s+close\b', "Missing object: e.g. 'No, keep them close.' (4 words)"),
    (r'\bhow\s+small\s+steps\b', "Ungrammatical phrasing: use a natural 4-word question"),
    (r'(?:\bfirst,?\s+|,\s*)then[\.\?!]$', "Awkward trailing ', then': rewrite naturally in 4 words"),
    (r',\s*true[\.\?!]$', "Awkward trailing ', true': rewrite naturally in 4 words"),
    (r'\bdecide\s+one\b', "Ungrammatical 'decide one': use 'Yes, let's pick one.' (4 words)"),
    (r'\bdepends\s+on\s+mood\b', "Missing determiner: use 'Maybe, I'll decide later.' (4 words)"),
    (r'\bpain\s+in\s+shoulders\b', "Missing determiner: use 'Do your shoulders hurt?' (4 words)"),
    (r'\bcount\s+strokes\s+to\s+track\b', "Clipped phrasing: use 'Try counting your strokes.' (4 words)"),
    (r'\bdepends\s+on\s+dizziness\b', "Clipped phrasing: use 'Maybe, if you recover.' (4 words)"),
    (r'^no,\s*one\s+more[\.\?!]$', "Clipped phrasing: use 'No, try one more.' (4 words)"),
    (r'^sure,\s*two\s+again[\.\?!]$', "Clipped phrasing: use 'Sure, let's do two.' (4 words)"),
    (r'\btell\s+me\s+duration\b', "Missing article: use 'Tell me the duration.' (4 words) or 'How long is that?' (4 words)"),
    (r'\bno,\s+not\s+deep\s+water\b', "Incomplete phrasing: use 'No, avoid deep water.' (4 words)"),
    (r'^sorry,\s*i\s+am\s+(unsure|not\s+sure)\b', "Mixed intent (Apology + Uncertain): keep a pure single intent!"),
    (r'^happened\s+to\s+', "Dropped subject: use 'That happened to me.' (4 words)"),
    (r'^depends\s+on\s+', "Dropped subject 'It': use 'It depends on stamina.' (4 words)"),
    (r'^hard\s+to\s+(tell|say|guess)\b', "Dropped 'It is': use \"It's hard to tell.\" (4 words)"),
    (r'^both\s+arms\s+together\?$', "Missing verb: use 'Move both arms together?' (4 words)"),
    (r'^which\s+wall\s+first\?$', "Missing verb: use 'Which wall is closer?' (4 words)"),
    (r'^how\s+small\s+a\s+step\?$', "Missing verb: use 'How small is safe?' (4 words)"),
    (r'^i\s+wish\s+that\s+too[\.\?!]$', "Awkward phrasing: use 'I wish I could.' (4 words)"),
    (r'^no,\s+(half\s+a\s+lap|alternate\s+days|one\s+more\s+lap)[\.\?!]$', "Verb-less fragment: write a complete 4-word Rejection with a verb"),
    (r'\bbuy\s+mine[\.\?!]$', "Awkward phrasing: use \"No, I'll buy some.\" (4 words)"),
    (r'\bno,\s+aim\s+faster[\.\?!]$', "Awkward idiom: use 'No, reduce it faster.' (4 words)"),
    (r"\bno,\s+i['’]ve\s+tried\s+already[\.\?!]$", "Missing object: use 'No, I tried that.' (4 words)"),
    (r'^try\s+and\s+see[\.\?!]$', "Clipped imperative fragment: write a complete 4-word sentence"),
    (r"(?:,\s*(?:i['’]ll|i\s+will)|\bi['’]d\s+love\s+to)\s+(try|count|practise|practice|ask)[\.\?!]$", "Transitive verb missing object ('it'/'them'/'him'/'that'): use 4 complete words"),
    (r'\bdepends\s+on\s+your\s+energy\b', "Dropped subject 'It': use 'It depends on energy.' (4 words)"),
    (r'\bno,\s+i\s+order\s+online\b', "Future tense needed: use \"No, I'll order online.\" (4 words)"),
    (r'\bstay\s+put\s+there\b', "Awkward phrasing 'stay put there': use 'No, stay put.' or 'No, keep this class.'"),
    (r'\b(?:inform|ask|tell|consult|find|hire|thank)\s+(?:instructor|coach|trainer|lifeguard|doctor)\b', "Missing article/possessive ('the'/'your') before noun: use 4 complete words"),
    (r'\bhalf\s+lap[\.\?!]?$', "Missing article 'a' before 'lap': reword into a complete 4-word phrase"),
    (r'\bhard\s+telling\b', "Awkward phrasing 'hard telling': use \"It's hard to tell.\" (4 words)"),
    (r'\bexplain\s+(?:how|where|when)\s+\S+[\.\?!]$', "Incomplete clause after wh-word: add a verb or use a complete 4-word sentence"),
    (r'\bfirst\s+now[\.\?!]?$', "Redundant 'first now': use 'No, rest first.' or 'No, pause for now.'"),
    (r'^(?:well,\s+)?i\s+do\s+not[\.\?!]$', "Orphaned auxiliary 'do not': add verb like \"Well, I don't know.\" or \"I am not sure.\""),
    (r'^not\s+(?:decided\s+yet|sure\s+it[\'’](?:s|ll)\s+\S+)[\.\?!]$', "Dropped subject/auxiliary: use complete 4-word sentence like \"I haven't decided yet.\""),
    (r'\bsay\s+sure\b', "Ungrammatical 'say sure': use \"I really can't say.\" (4 words)"),
    (r'\bin\s+deep[\.\?!]$', "Missing noun after 'deep': use 'No, avoid deep water.' (4 words)"),
    (r'\bfirst\s+then[\.\?!]$', "Awkward 'first then' without punctuation: use 'Always warm up first.' (4 words)"),
    (r'\bno,\s+take\s+days[\.\?!]$', "Ungrammatical 'take days': use 'No, try alternate days.' (4 words)"),
    (r'\bno,\s+swim\s+laps[\.\?!]$', "Unnatural/vague 'swim laps': use 'No, do one more.' (4 words)"),
]

OVERUSED_FILLERS = {"honestly", "truly"}

def check_grammar_deterministic(text: str) -> Tuple[bool, str]:
    """
    Rule 8 (Deterministic grammar & orthography):
    Checks capitalization, spacing, spelling typos, and clipped/telegraphic ungrammatical 3-word phrases.
    """
    if not text or not text.strip():
        return False, "Failed: Reply is empty."
    s = text.strip()
    
    # Capitalization check on first alphabetic character
    first_alpha = next((c for c in s if c.isalpha()), None)
    if first_alpha and first_alpha.islower():
        return False, f"Failed: Reply must start with an uppercase letter ('{first_alpha}')."
        
    # Double spaces or spacing issues around punctuation
    if "  " in s:
        return False, "Failed: Contains double spaces."
    if re.search(r'\s+[.,?!]', s):
        return False, "Failed: Unnecessary space before punctuation."
    if re.search(r',[A-Za-z]', s):
        return False, "Failed: Missing space after comma."

    # Standalone English pronoun 'I' and its contractions must always be capitalized
    if re.search(r"\bi(?:'m|'ll|'ve|'d)?\b(?!\.e\.|\.g\.)", s):
        return False, "Failed: Pronoun 'I' must always be capitalized."
        
    # Spelling & missing-apostrophe contraction typos
    words = re.findall(r"\b[a-zA-Z']+\b", s.lower())
    for w in words:
        if w in COMMON_TYPOS:
            return False, f"Failed: Spelling/grammar typo detected ('{w}' should be '{COMMON_TYPOS[w]}')."

    # Clipped/telegraphic grammar mistakes (use 4 words instead of breaking grammar!)
    s_lower = s.lower()
    for pat, msg in TELEGRAPHIC_GRAMMAR_PATTERNS:
        if re.search(pat, s_lower):
            return False, f"Failed: Ungrammatical or clipped phrasing — {msg}."
            
    return True, "Passed: Deterministic spelling and grammar OK."

def check_redundancy_deterministic(text: Optional[str], all_replies: Optional[List[str]] = None, idx: int = 0) -> Tuple[bool, str]:
    """
    Rule 11 (Python check): Immediate repeated words, overused filler adverbs ('honestly'/'truly'),
    or duplicate replies within the same conversation.
    """
    safe_text = text or ""
    words = [w.lower() for w in re.findall(r"\b[\w'-]+\b", safe_text)]
    for i in range(len(words) - 1):
        if words[i] == words[i+1]:
            return False, f"Failed: Immediate word repetition '{words[i]} {words[i]}'."

    for filler in OVERUSED_FILLERS:
        if filler in words:
            return False, f"Failed: Overused filler word '{filler}' detected. Use natural direct phrasing (4 words if needed)."
            
    if all_replies:
        curr_clean = text.strip().lower()
        for j, other in enumerate(all_replies):
            if j != idx and other and curr_clean:
                other_clean = other.strip().lower()
                if curr_clean == other_clean or SequenceMatcher(None, curr_clean, other_clean).ratio() >= 0.88:
                    return False, f"Failed: Too similar to Reply {j+1} ('{other}') in the same conversation."
    return True, "Passed: No word or intra-conversation repetitions."

def check_consecutive_repetition(
    current_replies: List[str],
    previous_replies: Optional[List[str]] = None,
    previous_window: Optional[List[List[str]]] = None
) -> Tuple[bool, str]:
    """
    Rule 15: Avoid repeating similar replies across consecutive samples (checks up to 3 previous rows).
    """
    candidates: List[str] = []
    if previous_window:
        for grp in previous_window:
            if grp:
                candidates.extend(grp)
    elif previous_replies:
        candidates.extend(previous_replies)
        
    if not candidates:
        return True, "Passed: No previous sample to compare."
        
    for curr in current_replies:
        curr_clean = curr.strip().lower()
        if not curr_clean:
            continue
        for prev in candidates:
            prev_clean = prev.strip().lower()
            if not prev_clean:
                continue
            ratio = SequenceMatcher(None, curr_clean, prev_clean).ratio()
            if ratio >= 0.90:
                return False, f"Failed: Reply '{curr}' is too similar to recent sample reply '{prev}'."
                
    return True, "Passed: No consecutive repetitive replies detected."

def validate_deterministic_all(
    chat: str,
    replies: List[str],
    intents: List[str],
    prev_replies: Optional[List[str]] = None,
    prev_window: Optional[List[List[str]]] = None
) -> Dict[str, Any]:
    """
    Executes all deterministic Python validations across the conversation and its 3 replies.
    """
    results = {
        "conversation_level": [],
        "reply_level": {0: [], 1: [], 2: []},
        "is_valid": True
    }
    
    # Rule 6: Intent uniqueness
    r6_passed, r6_msg = check_intent_uniqueness(intents)
    results["conversation_level"].append({
        "rule_id": 6,
        "rule_name": RULE_NAMES[6],
        "passed": r6_passed,
        "status": "passed" if r6_passed else "failed",
        "details": r6_msg,
        "evaluated_by": "python"
    })
    if not r6_passed:
        results["is_valid"] = False

    # Rule 15: Repetition across consecutive samples
    r15_passed, r15_msg = check_consecutive_repetition(replies, prev_replies, prev_window)
    results["conversation_level"].append({
        "rule_id": 15,
        "rule_name": RULE_NAMES[15],
        "passed": r15_passed,
        "status": "passed" if r15_passed else "failed",
        "details": r15_msg,
        "evaluated_by": "python"
    })
    if not r15_passed:
        results["is_valid"] = False

    # Per-reply checks
    for idx in range(3):
        rep = replies[idx] if idx < len(replies) else ""
        intent = intents[idx] if idx < len(intents) else ""
        
        # Rule 7: Word count
        r7_passed, r7_msg, wc = check_word_count(rep)
        results["reply_level"][idx].append({
            "rule_id": 7,
            "rule_name": RULE_NAMES[7],
            "passed": r7_passed,
            "status": "passed" if r7_passed else "failed",
            "details": r7_msg,
            "evaluated_by": "python",
            "reply_index": idx + 1,
            "word_count": wc
        })
        if not r7_passed:
            results["is_valid"] = False

        # Rule 14: Punctuation
        r14_passed, r14_msg = check_punctuation(rep, intent)
        results["reply_level"][idx].append({
            "rule_id": 14,
            "rule_name": RULE_NAMES[14],
            "passed": r14_passed,
            "status": "passed" if r14_passed else "failed",
            "details": r14_msg,
            "evaluated_by": "python",
            "reply_index": idx + 1
        })
        if not r14_passed:
            results["is_valid"] = False

        # Rule 4: Intent category validity + cue mismatch
        r4_cat_passed, r4_cat_msg = check_intent_validity(intent)
        r4_cue_passed, r4_cue_msg = check_intent_cue_mismatch(rep, intent)
        r4_passed = r4_cat_passed and r4_cue_passed
        r4_msg = r4_cat_msg if not r4_cat_passed else (r4_cue_msg if not r4_cue_passed else r4_cat_msg)
        results["reply_level"][idx].append({
            "rule_id": 4,
            "rule_name": f"{RULE_NAMES[4]} (Deterministic)",
            "passed": r4_passed,
            "status": "passed" if r4_passed else "failed",
            "details": r4_msg,
            "evaluated_by": "python",
            "reply_index": idx + 1
        })
        if not r4_passed:
            results["is_valid"] = False

        # Rule 8: Deterministic spelling & grammar
        r8_passed, r8_msg = check_grammar_deterministic(rep)
        results["reply_level"][idx].append({
            "rule_id": 8,
            "rule_name": f"{RULE_NAMES[8]} (Spelling/Case)",
            "passed": r8_passed,
            "status": "passed" if r8_passed else "failed",
            "details": r8_msg,
            "evaluated_by": "python",
            "reply_index": idx + 1
        })
        if not r8_passed:
            results["is_valid"] = False

        # Rule 11: Redundancy (deterministic)
        r11_det_passed, r11_det_msg = check_redundancy_deterministic(rep, replies, idx)
        results["reply_level"][idx].append({
            "rule_id": 11,
            "rule_name": f"{RULE_NAMES[11]} (Repetition)",
            "passed": r11_det_passed,
            "status": "passed" if r11_det_passed else "failed",
            "details": r11_det_msg,
            "evaluated_by": "python",
            "reply_index": idx + 1
        })
        if not r11_det_passed:
            results["is_valid"] = False

    return results
