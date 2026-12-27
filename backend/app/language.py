# Language: decide in code whether Genie replies in English or Hinglish (Hindi in Roman script).
# A message with Hinglish words switches to Hinglish; a message with plain English words switches back.
# A message with neither (a number, "400 + 350", a dish name like "chicken fry") keeps the current language.
# English is the default, so the model never guesses.

import re

ENGLISH = "English"
HINGLISH = "Hinglish"

# Common Hindi words written in Roman script (not dish names, which both languages share).
HINGLISH_WORDS = {
    "chahiye", "kuch", "hai", "hain", "hoon", "hu", "mujhe", "mera", "meri", "kar", "karo", "karna", "ke", "ka",
    "ki", "ko", "andar", "nahi", "nahin", "haan", "accha", "acha", "bhai", "aur", "kya", "kaun", "kab", "kahan",
    "kitna", "kitne", "se", "liye", "wala", "wali", "abhi", "jaldi", "thoda", "zyada", "kam", "bahut", "dena",
    "dedo", "lekin", "par", "toh", "bhi", "yeh", "woh", "ruko", "mat", "chalega", "pakka", "theek", "bilkul",
    "khana", "teekha", "meetha", "halka", "mangwa", "mangao", "batao", "dikhao", "ji",
}
# Common English words: a message with these (and no Hindi words) is English.
ENGLISH_WORDS = {
    "i", "me", "my", "the", "a", "an", "and", "or", "but", "is", "are", "it", "this", "that", "want", "need",
    "please", "show", "list", "give", "get", "what", "which", "who", "how", "some", "something", "for", "with",
    "without", "under", "order", "add", "yes", "no", "okay", "ok", "can", "you", "should", "of", "them", "to",
}


# The language for this turn's reply, given the user's message and the conversation's language so far.
def reply_language(text: str, current: str = ENGLISH) -> str:
    words = re.findall(r"[a-z]+", text.lower())
    hindi = sum(w in HINGLISH_WORDS for w in words)
    english = sum(w in ENGLISH_WORDS for w in words)
    if hindi and hindi >= english:
        return HINGLISH
    if english:
        return ENGLISH
    return current
