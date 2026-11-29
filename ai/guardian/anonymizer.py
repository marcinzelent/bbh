"""Local entity/PII/name/address/number detector and consistent session pseudonymizer.

Provides:
  1. Detects people's names (e.g. 'CFO Anna Meyer', 'Lukas Weber'), company/customer names
     ('Acme GmbH', plus arbitrary customer names registered on files/KG), street addresses
     (German/European and English formats), numbers/financial figures, and standard PII/secrets.
  2. Replaces detected spans in a single non-overlapping pass either with `[REDACTED_<CATEGORY>]`
     placeholders or with consistent per-session stand-ins (`Client A`, `Person 1`, `Address 1`,
     `Phone 1`, `Amount 1`, ...) that remain stable across a conversation.
  3. Supports configurable per-sandbox `redact_categories` and optional SQLite persistence of
     session pseudonym mappings.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from ai.storage.sqlite_store import SQLiteVaultBackend

# Canonical category names configurable per sandbox
ALL_REDACT_CATEGORIES: tuple[str, ...] = (
    "API_KEY",
    "CONN_URI",
    "PASSWORD",
    "IBAN",
    "SSN_TAX",
    "MRN",
    "EMAIL",
    "PHONE",
    "SALARY",
    "ADDRESS",
    "COMPANY",
    "PERSON",
    "NUMBER",
)

DEFAULT_ANONYMIZE_CATEGORIES: tuple[str, ...] = (
    "API_KEY",
    "CONN_URI",
    "PASSWORD",
    "IBAN",
    "SSN_TAX",
    "MRN",
    "EMAIL",
    "PHONE",
    "SALARY",
    "ADDRESS",
    "COMPANY",
    "PERSON",
)

_CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "NAME": ("PERSON", "COMPANY"),
    "NAMES": ("PERSON", "COMPANY"),
    "PEOPLE": ("PERSON",),
    "CLIENT": ("COMPANY",),
    "CLIENTS": ("COMPANY",),
    "ORGANIZATION": ("COMPANY",),
    "ORGANIZATIONS": ("COMPANY",),
    "ADDRESSES": ("ADDRESS",),
    "NUMBERS": ("NUMBER", "SALARY", "IBAN", "PHONE", "SSN_TAX", "MRN"),
    "PII": ("PERSON", "ADDRESS", "EMAIL", "PHONE", "IBAN", "SSN_TAX", "SALARY", "MRN"),
    "SECRETS": ("API_KEY", "CONN_URI", "PASSWORD"),
    "ALL": ALL_REDACT_CATEGORIES,
}

# Raw credentials should always be redacted rather than given correlatable stand-ins
_NON_PSEUDONYM_SECRET_LABELS = frozenset({"API_KEY", "CONN_URI", "PASSWORD"})

# Core structured PII & secret regexes (shared with GuardianClient)
CORE_SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[0-9A-Z]{4}){3,7}(?:\s?[0-9A-Z]{1,4})?\b")),
    (
        "API_KEY",
        re.compile(
            r"\b(?:sk_live_|sk_test_|rk_live_|whsec_|ghp_|github_pat_|AKIA|xox[baprs]-)[A-Za-z0-9_\-]{8,}\b"
        ),
    ),
    ("CONN_URI", re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb|redis)://[^\s\"']+")),
    ("PASSWORD", re.compile(r"(?i)\b(?:password|passwd|secret|pin|token)\s*(?:is|[:=])\s*[^\s,;\"')]+")),
    ("SSN_TAX", re.compile(r"\b(?:\d{3}-\d{2}-\d{4}|\d{2}/\d{3}/\d{5})\b")),
    (
        "SALARY",
        re.compile(
            r"(?i)(?:(?:salary|compensation|income|einkommen)[^.\n]{0,30}?(?:EUR|USD|GBP|CHF|€|\$|£)\s?[\d,.]+"
            r"|(?:EUR|USD|GBP|CHF|€|\$|£)\s?[\d,.]+\s+(?:base\s+)?(?:salary|compensation|income))"
        ),
    ),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    (
        "PHONE",
        re.compile(
            r"(?:(?:\+|00)\d{1,3}[\s.-]?)(?:\(?\d{2,4}\)?[\s.-]?)\d{3,4}[\s.-]?\d{3,5}\b"
            r"|\b0\d{2,4}[\s/-]\d{3,4}[\s/-]?\d{3,5}\b"
            r"|\b(?:\(\d{3}\)\s*|\d{3}[-\s.])\d{3}[-\s.]\d{4}\b"
        ),
    ),
    ("MRN", re.compile(r"\b(?:MRN|MED|EMP)-?\d{4,10}\b")),
]

# Street addresses (German/European street+house+postal+city and English number+street+suffix)
_ADDRESS_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"\b[A-ZÄÖÜ][A-Za-zäöüÄÖÜß.\-]{1,30}(?:\s+[A-ZÄÖÜa-zäöüß.\-]{2,25}){0,2}"
        r"(?:straße|strasse|str\.|weg|platz|allee|ring|ufer|gasse|damm|chaussee|kai)\s+"
        r"\d{1,4}[a-zA-Z]?(?:,\s*\d{4,5}\s+[A-ZÄÖÜ][A-Za-zäöüÄÖÜß\-]+(?:\s+[A-ZÄÖÜ][A-Za-zäöüÄÖÜß\-]+)?)?"
    ),
    re.compile(
        r"\b\d{1,5}\s+[A-Z][A-Za-z0-9.]{1,25}(?:\s+[A-Z][A-Za-z0-9.]{1,25}){0,2}\s+"
        r"(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Lane|Ln\.?|Drive|Dr\.?|Way|Court|Ct\.?|Parkway|Pkwy\.?)"
        r"(?:(?:,\s*|\s+)(?:Suite|Ste\.?|Apt\.?|Unit|Floor|Fl\.?)\s*[A-Za-z0-9\-]+)?"
        r"(?:,\s*[A-Z][A-Za-z\s]{2,25}(?:,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?)?)?\b"
    ),
]

# Corporate / customer entity suffixes
_COMPANY_RE = re.compile(
    r"\b([A-ZÄÖÜ][A-Za-z0-9äöüÄÖÜß&.\-]+(?:\s+[A-ZÄÖÜ][A-Za-z0-9äöüÄÖÜß&.\-]+){0,4}\s+"
    r"(?:GmbH(?:\s*&\s*Co\.\s*KG)?|AG|SE|KGaA|KG|OHG|UG|e\.V\.|Corp\.?|Corporation|Inc\.?|LLC|Ltd\.?|PLC|S\.A\.|S\.A\.S\.|B\.V\.|N\.V\.|Oy|AB|LLP))\b"
)

# Role/title prefixes whose following capitalized 2-3 token span is a PERSON name (group 1 = name only)
_ROLE_PREFIXED_PERSON_RE = re.compile(
    r"\b(?:"
    r"Dr\.|Prof\.|Mr\.|Ms\.|Mrs\.|Herr|Frau"
    r"|CFO|CEO|CTO|CISO|COO|CMO|DPO"
    r"|(?:CFO|CEO|CTO|CISO|Primary|Billing|Technical|Client|Account|Legal)\s+Contact:?"
    r"|Contact:|Prepared\s+by:?|Approved\s+by:?|Signed\s+by:?|Author:?|Owner:?|Reviewer:?|Advisor:?"
    r"|(?:Principal|Senior|Staff|Lead|Chief|Head\s+of|VP(?:\s+of)?|Vice\s+President(?:\s+of)?|Managing)\s+"
    r"(?:[A-Z][a-z]+\s+){0,2}?(?:Engineer|Architect|Director|Manager|Counsel|Partner|Officer|Analyst|Consultant|Lead)"
    r"|(?:Project|Team|Account|Clinical|Operations)\s+(?:Lead|Manager|Director):?"
    r")\s+([A-ZÄÖÜ][a-zäöüß]{1,20}(?:\s+[A-ZÄÖÜ][a-zäöüß\-]{1,24}){1,2})\b"
)

# Action/context patterns indicating a 2-3 word person name (group 1 = name only)
_CONTEXT_PERSON_RE = re.compile(
    r"(?:"
    r"\b(?:led\s+by|managed\s+by|authored\s+by|reported\s+by|assigned\s+to|escalated\s+to|for\s+client\s+rep)\s+"
    r")([A-ZÄÖÜ][a-zäöüß]{1,20}(?:\s+[A-ZÄÖÜ][a-zäöüß\-]{1,24}){1,2})\b"
)

# Name immediately followed by employee ID, email, or phone in parentheses/comma: `Anna Meyer (+49...)` or `Lukas Weber (EMP-4091)`
_PAREN_PII_PERSON_RE = re.compile(
    r"\b([A-ZÄÖÜ][a-zäöüß]{2,20}\s+[A-ZÄÖÜ][a-zäöüß\-]{2,24})"
    r"(?=\s*(?:\(\s*(?:EMP-|MRN-|MED-|\+\d|[A-Za-z0-9._%+-]+@)|,\s*(?:\+\d|[A-Za-z0-9._%+-]+@)))"
)

# Financial amounts, percentages, and standalone figures when NUMBER redaction is enabled
_NUMBER_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"(?:(?:EUR|USD|GBP|CHF)\s?\d[\d,.]*(?:\s?(?:million|billion|thousand|mn|bn|k|M|B))?"
        r"|[€$£]\s?\d[\d,.]*(?:\s?(?:million|billion|thousand|mn|bn|k|M|B))?)"
    ),
    re.compile(r"\b(?:INV|PO|CR|CASE|MATTER)-\d{2,6}(?:-\d{2,8})?\b"),
    re.compile(r"\b\d+(?:[.,]\d+)?%"),
    re.compile(r"\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d{3,}\b"),
]

_NON_PERSON_TOKENS = frozenset(
    {
        "acme", "northwind", "helios", "nordstern", "baltic", "verdepulse", "vektorpulse",
        "project", "team", "workspace", "central", "library", "berlin", "hamburg", "munich",
        "frankfurt", "rostock", "gdansk", "klaipeda", "cottbus", "germany", "european", "union",
        "master", "services", "agreement", "vendor", "contract", "invoice", "statement",
        "executive", "summary", "steering", "committee", "diagnostic", "cloud", "architecture",
        "compliance", "audit", "report", "security", "incident", "clinical", "pilot", "total",
        "annual", "quarterly", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
        "sunday", "january", "february", "march", "april", "june", "july", "august", "september",
        "october", "november", "december", "net", "sepa", "iban", "postgresql", "redis", "datadog",
        "enterprise", "subscription", "primary", "bank", "account", "taxable", "income", "base",
        "salary", "engineering", "leadership", "compensation", "analytics", "platform", "gateway",
        "uptime", "active", "sensors", "clean", "energy", "capacity", "studio", "nord",
    }
)

_EXISTING_PLACEHOLDER_RE = re.compile(r"\[REDACTED_[A-Z0-9_]+\]")

# Priority order when two candidate spans overlap (lower index wins on equal length; longer span wins first)
_CATEGORY_PRIORITY: dict[str, int] = {
    "CONN_URI": 0,
    "API_KEY": 1,
    "PASSWORD": 2,
    "IBAN": 3,
    "SSN_TAX": 4,
    "SALARY": 5,
    "EMAIL": 6,
    "PHONE": 7,
    "MRN": 8,
    "ADDRESS": 9,
    "COMPANY": 10,
    "PERSON": 11,
    "NUMBER": 12,
}


@dataclass(slots=True, frozen=True)
class DetectedSpan:
    start: int
    end: int
    category: str
    text: str


def normalize_redact_categories(categories: Iterable[str] | None) -> list[str]:
    """Expand aliases (`NAMES`, `NUMBERS`, `PII`, ...) and deduplicate into canonical category names."""
    if not categories:
        return []
    out: list[str] = []
    seen: set[str] = set()
    valid = set(ALL_REDACT_CATEGORIES)
    for raw in categories:
        key = str(raw).strip().upper().replace("-", "_").replace(" ", "_")
        if not key:
            continue
        expanded = _CATEGORY_ALIASES.get(key, (key,))
        for cat in expanded:
            if cat not in valid:
                raise ValueError(
                    f"Unsupported redact category '{raw}'. "
                    f"Valid categories: {', '.join(ALL_REDACT_CATEGORIES)} "
                    f"(or aliases: {', '.join(sorted(_CATEGORY_ALIASES))})."
                )
            if cat not in seen:
                seen.add(cat)
                out.append(cat)
    return out


def _looks_like_person_span(candidate: str) -> bool:
    tokens = [re.sub(r"[^A-Za-zäöüÄÖÜß\-]", "", t) for t in candidate.split()]
    tokens = [t for t in tokens if t]
    if not (2 <= len(tokens) <= 3):
        return False
    for tok in tokens:
        if len(tok) < 2 or not tok[0].isupper():
            return False
        if tok.lower() in _NON_PERSON_TOKENS:
            return False
    return True


def _alpha_index(n: int) -> str:
    """Convert 1-based integer into Excel-style letters: 1 -> 'A', 2 -> 'B', 26 -> 'Z', 27 -> 'AA'."""
    chars: list[str] = []
    cur = max(1, n)
    while cur > 0:
        cur, rem = divmod(cur - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _canonical_entity_key(category: str, raw_text: str) -> str:
    collapsed = re.sub(r"\s+", " ", raw_text.strip())
    if category in {"PHONE", "IBAN"}:
        return re.sub(r"[\s.\-/()]", "", collapsed).upper()
    return collapsed.lower()


def detect_entities_and_spans(
    text: str,
    *,
    categories: set[str] | frozenset[str] | None = None,
    known_persons: Iterable[str] = (),
    known_companies: Iterable[str] = (),
) -> list[DetectedSpan]:
    """Detect non-overlapping sensitive/entity spans across `text` for the enabled `categories`."""
    if not text:
        return []
    active = set(ALL_REDACT_CATEGORIES) if categories is None else set(categories)
    if not active:
        return []

    protected_ranges = [(m.start(), m.end()) for m in _EXISTING_PLACEHOLDER_RE.finditer(text)]

    def _overlaps_protected(s: int, e: int) -> bool:
        return any(not (e <= ps or s >= pe) for ps, pe in protected_ranges)

    raw_spans: list[DetectedSpan] = []

    def _add(s: int, e: int, cat: str) -> None:
        if s >= e or cat not in active or _overlaps_protected(s, e):
            return
        raw_spans.append(DetectedSpan(start=s, end=e, category=cat, text=text[s:e]))

    # 1. Core regex patterns (IBAN, API_KEY, CONN_URI, PASSWORD, SSN_TAX, SALARY, EMAIL, PHONE, MRN)
    for label, pattern in CORE_SENSITIVE_PATTERNS:
        if label not in active:
            continue
        for m in pattern.finditer(text):
            _add(m.start(), m.end(), label)

    # 2. Street addresses
    if "ADDRESS" in active:
        for pat in _ADDRESS_PATTERNS:
            for m in pat.finditer(text):
                _add(m.start(), m.end(), "ADDRESS")

    # 3. Company / client names (regex + known KG organizations / customer IDs)
    if "COMPANY" in active:
        for m in _COMPANY_RE.finditer(text):
            _add(m.start(1), m.end(1), "COMPANY")
        for comp in known_companies:
            clean_c = comp.strip()
            if len(clean_c) < 3:
                continue
            c_pat = re.compile(rf"(?<!\w){re.escape(clean_c)}(?!\w)", re.IGNORECASE)
            for m in c_pat.finditer(text):
                _add(m.start(), m.end(), "COMPANY")

    # 4. Person names (role-prefixed, contextual, parenthetical-PII, + known KG PERSON nodes)
    if "PERSON" in active:
        for pat in (_ROLE_PREFIXED_PERSON_RE, _CONTEXT_PERSON_RE, _PAREN_PII_PERSON_RE):
            for m in pat.finditer(text):
                cand = m.group(1)
                if _looks_like_person_span(cand):
                    _add(m.start(1), m.end(1), "PERSON")
        for person in known_persons:
            clean_p = person.strip()
            if len(clean_p) < 3:
                continue
            p_pat = re.compile(rf"(?<!\w){re.escape(clean_p)}(?!\w)", re.IGNORECASE)
            for m in p_pat.finditer(text):
                _add(m.start(), m.end(), "PERSON")

    # 5. Numbers / financial figures (skipping Net-30 style standard payment window labels only? No: when
    #    a user explicitly sets NUMBER redaction ("redact names and numbers"), redact currency, percentages,
    #    invoice codes, and multi-digit figures cleanly).
    if "NUMBER" in active:
        for pat in _NUMBER_PATTERNS:
            for m in pat.finditer(text):
                _add(m.start(), m.end(), "NUMBER")

    if not raw_spans:
        return []

    # Resolve overlaps deterministically: prefer higher-priority / longer spans, then sort left-to-right
    raw_spans.sort(
        key=lambda sp: (
            -(sp.end - sp.start),
            _CATEGORY_PRIORITY.get(sp.category, 99),
            sp.start,
        )
    )
    accepted: list[DetectedSpan] = []
    for cand in raw_spans:
        if any(not (cand.end <= kept.start or cand.start >= kept.end) for kept in accepted):
            continue
        accepted.append(cand)

    accepted.sort(key=lambda sp: sp.start)
    return accepted


class SessionPseudonymizer:
    """Maintains consistent stand-ins (`Client A`, `Person 1`, `Address 1`, ...) per conversation/session."""

    _PREFIX_BY_CATEGORY: dict[str, str] = {
        "PERSON": "Person",
        "ADDRESS": "Address",
        "EMAIL": "Email",
        "PHONE": "Phone",
        "IBAN": "Account",
        "SALARY": "Compensation",
        "SSN_TAX": "TaxID",
        "MRN": "RecordID",
        "NUMBER": "Amount",
    }

    def __init__(self, sqlite_backend: SQLiteVaultBackend | None = None) -> None:
        self._lock = threading.RLock()
        self._sqlite = sqlite_backend
        # session_id -> category -> canonical_key -> pseudonym
        self._forward: dict[str, dict[str, dict[str, str]]] = {}
        # session_id -> category -> raw_examples (kept in memory for surname/known-entity continuity)
        self._known_session_entities: dict[str, dict[str, set[str]]] = {}

        if self._sqlite is not None:
            for row in self._sqlite.load_pseudonyms():
                sid = row["session_id"]
                cat = row["category"]
                raw_v = row["raw_value"]
                pseudo = row["pseudonym"]
                ckey = _canonical_entity_key(cat, raw_v)
                self._forward.setdefault(sid, {}).setdefault(cat, {})[ckey] = pseudo
                self._known_session_entities.setdefault(sid, {}).setdefault(cat, set()).add(raw_v)

    def clear(self) -> None:
        with self._lock:
            self._forward.clear()
            self._known_session_entities.clear()

    def get_or_assign(self, session_id: str, category: str, raw_value: str) -> str:
        if category in _NON_PSEUDONYM_SECRET_LABELS:
            return f"[REDACTED_{category}]"
        sid = (session_id or "default").strip() or "default"
        ckey = _canonical_entity_key(category, raw_value)
        with self._lock:
            cat_map = self._forward.setdefault(sid, {}).setdefault(category, {})
            if ckey in cat_map:
                return cat_map[ckey]
            next_idx = len(cat_map) + 1
            if category == "COMPANY":
                pseudo = f"Client {_alpha_index(next_idx)}"
            else:
                prefix = self._PREFIX_BY_CATEGORY.get(category, category.title())
                pseudo = f"{prefix} {next_idx}"
            cat_map[ckey] = pseudo
            self._known_session_entities.setdefault(sid, {}).setdefault(category, set()).add(raw_value.strip())
            if self._sqlite is not None:
                self._sqlite.save_pseudonym(sid, category, ckey, raw_value.strip(), pseudo)
            return pseudo

    def known_entities_for_session(self, session_id: str) -> tuple[set[str], set[str]]:
        sid = (session_id or "default").strip() or "default"
        with self._lock:
            by_cat = self._known_session_entities.get(sid, {})
            return set(by_cat.get("PERSON", set())), set(by_cat.get("COMPANY", set()))

    def transform(
        self,
        text: str,
        *,
        session_id: str = "default",
        categories: set[str] | frozenset[str] | None = None,
        use_pseudonyms: bool = True,
        known_persons: Iterable[str] = (),
        known_companies: Iterable[str] = (),
    ) -> tuple[str, list[str]]:
        """Replace detected spans in `text` in a single pass. Returns `(sanitized_text, matched_categories)`."""
        sess_persons, sess_companies = self.known_entities_for_session(session_id)
        merged_persons = list(dict.fromkeys([*known_persons, *sess_persons]))
        merged_companies = list(dict.fromkeys([*known_companies, *sess_companies]))

        spans = detect_entities_and_spans(
            text,
            categories=categories,
            known_persons=merged_persons,
            known_companies=merged_companies,
        )
        if not spans:
            return text, []

        out_parts: list[str] = []
        matched_cats: list[str] = []
        seen_cats: set[str] = set()
        cursor = 0

        for sp in spans:
            out_parts.append(text[cursor : sp.start])
            if use_pseudonyms and sp.category not in _NON_PSEUDONYM_SECRET_LABELS:
                replacement = self.get_or_assign(session_id, sp.category, sp.text)
            else:
                replacement = f"[REDACTED_{sp.category}]"
            out_parts.append(replacement)
            if sp.category not in seen_cats:
                seen_cats.add(sp.category)
                matched_cats.append(sp.category)
            cursor = sp.end

        out_parts.append(text[cursor:])
        return "".join(out_parts), matched_cats
