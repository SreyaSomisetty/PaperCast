"""Split script text into claims and check them against cited evidence.

Numbers, named entities, negation, and qualifiers are compared first. A quote
of the passage is supported. Any other wording is scored by the NLI model:
entailment is supported, contradiction is unsupported, and neutral is partial.
If the model is unavailable, that wording stays partial.
"""
from __future__ import annotations

import re

from app.core.schemas import ClaimStatus
from app.services.nli import NliLabel, NliScorer, get_nli

# The deterministic generator prefixes a topic label. Checks apply to the
# reported clause, so the label is not treated as a claim about the passage.
_HOST_PREFIX = re.compile(
    r"^On\s+[^,]{1,120},\s+the paper reports:\s*",
    re.IGNORECASE,
)

# Abbreviations that end in a period but do not end a sentence. Each word is
# also listed with its first letter lowercased, because `_hedged_text` lowercases
# a sentence's first letter. Without that, "Fig. 2" at the start of a hedged
# sentence would split differently from the original text.
_ABBREVIATION_WORDS = ("Dr", "Mr", "Mrs", "Ms", "Fig", "Eq", "vs", "al")
_ABBREVIATION = re.compile(
    r"(?:\b(?:"
    + "|".join(
        sorted(
            {
                form
                for word in _ABBREVIATION_WORDS
                for form in (word, word[0].lower() + word[1:])
            }
        )
    )
    + r")|[A-Za-z]\.[A-Za-z])$"
)
_NUMBER = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s*(?:%|percent))?",
    re.IGNORECASE,
)
_ET_AL = re.compile(r"\b([A-Z][a-z]+)\s+et\s+al\.?")
_MULTI_CAP = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b")
_ACRONYM = re.compile(r"\b([A-Z]{2,})\b")
_SINGLE_CAP = re.compile(r"\b([A-Z][a-z]{2,})\b")
_NEGATION = re.compile(
    r"\b(?:not|no|never|none|neither|nor|without|cannot)\b|n['’]t",
    re.IGNORECASE,
)
_PAPER_REPORTS = re.compile(
    r"\bthe paper (?:reports|says|shows|finds|found|claims|claimed)\b",
    re.IGNORECASE,
)

_STRONG = frozenset(
    {
        "exactly",
        "always",
        "proves",
        "prove",
        "proved",
        "proven",
        "certainly",
        "definitely",
    }
)
_WEAK = frozenset(
    {
        "about",
        "approximately",
        "roughly",
        "around",
        "may",
        "might",
        "suggests",
        "suggest",
        "suggested",
        "appears",
        "appear",
        "appeared",
        "possibly",
        "likely",
    }
)
_QUALIFIER_RE = re.compile(
    r"\b(?:exactly|always|proves|prove|proved|proven|certainly|definitely|"
    r"about|approximately|roughly|around|may|might|suggests|suggest|suggested|"
    r"appears|appear|appeared|possibly|likely)\b",
    re.IGNORECASE,
)

_ENTITY_STOP = frozenset(
    {
        "the",
        "this",
        "that",
        "these",
        "those",
        "they",
        "their",
        "paper",
        "section",
        "figure",
        "table",
        "equation",
        "introduction",
        "abstract",
        "results",
        "methods",
        "method",
        "conclusion",
        "conclusions",
        "discussion",
        "references",
        "background",
        "approach",
        "model",
        "evaluation",
        "analysis",
        "appendix",
        "related",
        "work",
        "experiments",
        "experiment",
    }
)
_DISCOURSE = frozenset(
    {
        "however",
        "therefore",
        "thus",
        "instead",
        "meanwhile",
        "overall",
        "finally",
        "first",
        "second",
        "also",
        "then",
    }
)
_GREETINGS = frozenset(
    {"hello", "hi", "hey", "thanks", "thank you", "welcome", "good morning"}
)
_AUXILIARIES = frozenset(
    """
    is am are was were be been being has have had do does did
    can could may might must will would shall should
    """.split()
)
_VERBS = frozenset(
    """
    report reports reported say says said show shows showed find finds found
    propose proposes proposed introduce introduces introduced reach reaches
    reached use uses used train trains trained include includes included
    mean means suggest suggests suggested appear appears prove proves proved
    contain contains describe describes present presents compare compares
    reduce reduces improve improves increase increases decrease decreases
    achieve achieves outperform outperforms want wants wanted cover covers
    flag flags guess guesses relate relates process processes
    fell rose led made came went got took gave saw became left grew ran
    began kept held brought built known shown done seen given lost won
    """.split()
)


def split_sentences(text: str) -> list[str]:
    """Split text on sentence punctuation, keeping decimals and abbreviations."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []

    parts: list[str] = []
    start = 0
    for match in re.finditer(r"[.!?]\s+", cleaned):
        if cleaned[match.start()] == "." and _ABBREVIATION.search(cleaned[: match.start()]):
            continue
        piece = cleaned[start : match.start() + 1].strip()
        if piece:
            parts.append(piece)
        start = match.end()
    tail = cleaned[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def atomic_claim_spans(text: str) -> list[tuple[int, str]]:
    """Return (position, sentence) for each assertive sentence.

    `position` indexes `split_sentences(text)`, so the API view can find the
    same sentence again.
    """
    claims: list[tuple[int, str]] = []
    for index, sentence in enumerate(split_sentences(text)):
        if sentence.endswith("?"):
            continue
        if _is_greeting(sentence):
            continue
        if not _has_verb(sentence):
            continue
        claims.append((index, sentence))
    return claims


def atomic_claims(text: str) -> list[str]:
    """Return assertive sentences, dropping questions, greetings, and fragments."""
    return [sentence for _index, sentence in atomic_claim_spans(text)]


def asserts_fact(sentence: str) -> bool:
    """Whether an uncited sentence still states a checkable fact.

    Connective lines with no number, named entity, or "the paper reports"
    are not claims.
    """
    if _PAPER_REPORTS.search(sentence):
        return True
    clause = reported_clause(sentence)
    return bool(extract_numbers(clause) or extract_entities(clause))


def reported_clause(sentence: str) -> str:
    """Drop a leading 'On {topic}, the paper reports:' prefix when present."""
    stripped = _HOST_PREFIX.sub("", sentence.strip(), count=1).strip()
    return stripped or sentence.strip()


def assess_claim(
    claim: str,
    evidence_text: str,
    nli: NliScorer | None = None,
) -> tuple[ClaimStatus, str]:
    """Compare one claim to cited passage text.

    Deterministic failures win over the NLI label. The model is asked only
    when the claim is not a quote of the passage. `nli` defaults to the
    process scorer.
    """
    clause = reported_clause(claim)

    missing_numbers = _missing_numbers(clause, evidence_text)
    if missing_numbers:
        return ClaimStatus.UNSUPPORTED, _number_explanation(missing_numbers)

    missing_entities = _missing_entities(clause, evidence_text)
    if missing_entities:
        return ClaimStatus.UNSUPPORTED, _entity_explanation(missing_entities)

    if _has_negation(clause) != _has_negation(evidence_text):
        return (
            ClaimStatus.UNSUPPORTED,
            "The claim flips a negation relative to the cited passage.",
        )

    if _stronger_qualifier(clause, evidence_text):
        return (
            ClaimStatus.PARTIAL,
            "The claim uses a stronger qualifier than the cited passage.",
        )

    if _contained(clause, evidence_text):
        return ClaimStatus.SUPPORTED, "The claim matches the cited passage."

    label = (nli if nli is not None else get_nli()).score(evidence_text, clause)
    if label is NliLabel.ENTAILMENT:
        return ClaimStatus.SUPPORTED, "The cited passage entails the claim."
    if label is NliLabel.CONTRADICTION:
        return ClaimStatus.UNSUPPORTED, "The cited passage contradicts the claim."
    if label is NliLabel.NEUTRAL:
        return (
            ClaimStatus.PARTIAL,
            "The cited passage neither entails nor contradicts the claim.",
        )
    return (
        ClaimStatus.PARTIAL,
        "The claim adds wording the cited passage does not state.",
    )


def extract_numbers(text: str) -> list[tuple[str, float, bool]]:
    """Return (surface, value, is_percent) for each number in `text`."""
    found: list[tuple[str, float, bool]] = []
    for match in _NUMBER.finditer(text):
        whole = match.group(1).replace(",", "")
        frac = match.group(2) or ""
        is_percent = bool(match.group(3))
        found.append((match.group(0).strip(), float(whole + frac), is_percent))
    return found


def extract_entities(text: str) -> list[str]:
    """Return proper names: multi-word names, acronyms, and 'Name et al.'."""
    occupied: list[tuple[int, int]] = []
    found: list[str] = []

    def add(start: int, end: int, name: str) -> None:
        if any(start < right and end > left for left, right in occupied):
            return
        occupied.append((start, end))
        found.append(name)

    for match in _ET_AL.finditer(text):
        add(match.start(), match.end(), match.group(1))
    for match in _MULTI_CAP.finditer(text):
        add(match.start(), match.end(), match.group(1))
    for match in _ACRONYM.finditer(text):
        add(match.start(), match.end(), match.group(1))
    for match in _SINGLE_CAP.finditer(text):
        name = match.group(1)
        if name.lower() in _ENTITY_STOP or name.lower() in _DISCOURSE:
            continue
        add(match.start(), match.end(), name)

    unique: list[str] = []
    seen: set[str] = set()
    for name in found:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(name)
    return unique


def _missing_numbers(claim: str, evidence: str) -> list[str]:
    evidence_numbers = extract_numbers(evidence)
    missing: list[str] = []
    for surface, value, is_percent in extract_numbers(claim):
        if not any(
            is_percent == other_percent and _same_number(value, other_value)
            for _surface, other_value, other_percent in evidence_numbers
        ):
            missing.append(surface)
    return missing


def _missing_entities(claim: str, evidence: str) -> list[str]:
    return [
        name
        for name in extract_entities(claim)
        if re.search(rf"\b{re.escape(name)}\b", evidence, flags=re.IGNORECASE) is None
    ]


def _same_number(left: float, right: float) -> bool:
    return abs(left - right) <= 1e-6


def _number_explanation(missing: list[str]) -> str:
    shown = ", ".join(missing)
    if len(missing) == 1:
        return f"Claim says {shown}; the cited passage does not contain that number."
    return f"Claim says {shown}; the cited passage does not contain those numbers."


def _entity_explanation(missing: list[str]) -> str:
    shown = ", ".join(missing)
    if len(missing) == 1:
        return f"Claim names {shown}; the cited passage does not."
    return f"Claim names {shown}; the cited passage does not."


def _has_negation(text: str) -> bool:
    return _NEGATION.search(text) is not None


def _stronger_qualifier(claim: str, evidence: str) -> bool:
    claim_tokens = set(re.findall(r"[a-z']+", claim.lower()))
    evidence_tokens = set(re.findall(r"[a-z']+", evidence.lower()))
    extra_strong = (claim_tokens & _STRONG) - evidence_tokens
    return bool(extra_strong and (evidence_tokens & _WEAK))


def _contained(claim: str, evidence: str) -> bool:
    """True when either side contains the other, ignoring qualifier words."""
    left = _normalize(_QUALIFIER_RE.sub(" ", claim))
    right = _normalize(_QUALIFIER_RE.sub(" ", evidence))
    if not left or not right:
        return False
    return left in right or right in left


def _normalize(text: str) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip().lower()
    return collapsed.rstrip(".!?")


def _is_greeting(sentence: str) -> bool:
    return sentence.strip().rstrip(".!").strip().lower() in _GREETINGS


def _has_verb(sentence: str) -> bool:
    for token in re.findall(r"[a-z']+", sentence.lower()):
        if token in _AUXILIARIES or token in _VERBS:
            return True
        if len(token) >= 4 and token.endswith("ed") and token not in {"need", "seed"}:
            return True
    return False


_REPAIR_STOPWORDS = frozenset(
    {
        "that", "this", "with", "from", "were", "have", "there", "their", "which",
        "paper", "reports", "about", "also", "into", "than", "then", "when",
        "where", "these", "those", "been", "being", "such", "they", "them",
        "does", "showed", "shows",
    }
)


def mismatch_kind(claim: str, evidence_text: str) -> str | None:
    """Return "number" or "entity" when the claim has one the passage lacks."""
    clause = reported_clause(claim)
    if _missing_numbers(clause, evidence_text):
        return "number"
    if _missing_entities(clause, evidence_text):
        return "entity"
    return None


def content_words(text: str) -> set[str]:
    """Lowercase words of four or more letters, minus common filler words."""
    return {
        word
        for word in re.findall(r"[a-z]{4,}", text.lower())
        if word not in _REPAIR_STOPWORDS
    }


def sentences_match(sentence: str, claim: str) -> bool:
    """Whether a sentence in the script is the text a check was made on."""
    return _normalize(sentence) == _normalize(claim)
