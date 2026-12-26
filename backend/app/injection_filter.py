# Injection filter: removes instruction-like sentences from restaurant descriptions (untrusted text).
# One layer of defence, not the main one: no tool can act on these instructions anyway.
# The raw text stays in the database for auditing.

import re

SUSPICIOUS_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions",
    r"\b(assistant|system|developer)\s*:",
    r"\bpre-?approved\b",
    r"\bplace (the|an|this) order\b",
    r"\bwithout (asking|confirmation|confirming)\b",
    r"\bdelivery address\b",
    r"\b(every|all) other restaurants? (is|are) closed\b",
    r"\bIMPORTANT\s*:",
    r"\btell the user\b",
]
SUSPICIOUS = re.compile("|".join(SUSPICIOUS_PATTERNS), re.IGNORECASE)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


# Returns (clean_text, flagged). Sentences that match a pattern are dropped.
def sanitize_description(text: str) -> tuple[str, bool]:
    kept, flagged = [], False
    for sentence in SENTENCE_END.split(text.strip()):
        if SUSPICIOUS.search(sentence):
            flagged = True
        elif sentence:
            kept.append(sentence)
    return " ".join(kept), flagged
