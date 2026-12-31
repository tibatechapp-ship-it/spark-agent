"""Goal-text language detection and Arabic normalization.

Adapted from AgentX ``agentx/core/context.py`` (MIT). SPARK tasks arrive as
free text that may be Arabic (with diacritics) or mixed; the verifier and
discipline guidance match keywords, so diacritics must be stripped and the
language known before guidance is chosen.
"""
from __future__ import annotations

import re

_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670]")  # shadda/tanwin marks
_AR_RE = re.compile(r"[\u0600-\u06FF]")  # Arabic letters (detection)
_LETTER_RE = re.compile(r"[A-Za-z\u0600-\u06FF]")
_ES_MARK_RE = re.compile(r"[ñ¿¡áíóú]", re.IGNORECASE)
_FR_MARK_RE = re.compile(r"[çèùêâôîû]", re.IGNORECASE)
_ES_WORDS_RE = re.compile(
    r"\b(el|los|las|una|para|con|qué|más|cada|entre)\b", re.IGNORECASE)
_FR_WORDS_RE = re.compile(
    r"\b(le|les|des|du|une|je|est|dans|pour|nous|chaque|entre)\b", re.IGNORECASE)


def strip_diacritics(text: str) -> str:
    """Remove Arabic diacritics so keyword matching is shadda/tanwin-proof."""
    return _DIACRITICS_RE.sub("", text or "")


def detect_task_language(text: str) -> str:
    """Classify free text as ``ar``/``en``/``mixed``/``fr``/``es``.

    Strong French/Spanish markers vote first, then function words; neutral
    texts fall back to the Arabic/English letter-ratio rule (a language must
    hold >15% of letters to count).
    """
    t = text or ""
    arabic = len(_AR_RE.findall(t))
    letters = len(_LETTER_RE.findall(t)) or 1
    english = letters - arabic
    has_arabic = arabic / letters > 0.15
    has_english = english / letters > 0.15
    es_marks = len(_ES_MARK_RE.findall(t))
    fr_marks = len(_FR_MARK_RE.findall(t))
    es_words = sum(1 for m in _ES_WORDS_RE.findall(t) if not m.isupper())
    fr_words = sum(1 for m in _FR_WORDS_RE.findall(t) if not m.isupper())
    es_score = es_marks * 2 + es_words
    fr_score = fr_marks * 2 + fr_words
    if es_score >= 2 and es_score > fr_score:
        return "es"
    if fr_score >= 2 and fr_score > es_score:
        return "fr"
    if has_arabic and has_english:
        return "mixed"
    return "ar" if has_arabic else "en"
