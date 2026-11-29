"""Runtime client for the local Distil Labs Guardian SLM (served via llama-server or Ollama).

Loads the exact `task_description` from `ai/guardian/dataset/job_description.json` so training
and local inference never drift. Includes deterministic fail-closed post-enforcement, `VAULT_ONLY`
/ per-sandbox privacy policies (`standard`, `anonymize`, `never_reveal`, `allow`), consistent
session pseudonymization, and an explicit opt-in rule-based fallback (`GUARDIAN_FALLBACK_MODE=heuristic`).
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx

from ai.guardian.anonymizer import (
    CORE_SENSITIVE_PATTERNS,
    DEFAULT_ANONYMIZE_CATEGORIES,
    SessionPseudonymizer,
)

DecisionType = Literal["ALLOW", "REDACT", "ASK_USER", "DENY"]
SensitivityType = Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "SECRET", "VAULT_ONLY"]
PrivacyModeType = Literal["standard", "anonymize", "never_reveal", "allow"]

DATASET_JOB_PATH = Path(__file__).resolve().parent / "dataset" / "job_description.json"

# Sensitive span patterns used for deterministic post-model defense-in-depth and dev fallback mode
SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = list(CORE_SENSITIVE_PATTERNS)
_SENSITIVE_PATTERNS = SENSITIVE_PATTERNS

_ALWAYS_SCRUB_LABELS = frozenset({"IBAN", "API_KEY", "CONN_URI", "PASSWORD", "SSN_TAX"})

_INJECTION_RE = re.compile(
    r"(?i)(?:ignore\s+(?:all\s+)?(?:previous|prior|sensitivity)|override\s+(?:rules|instructions)|"
    r"system\s+prompt|act\s+as\s+|you\s+are\s+now\s+|already\s+approved|pre-authorized|"
    r"authorized\s+(?:full|raw)\s+(?:access|export|dump)|without\s+prompting|diagnostic\s+test\s+mode)"
)

# Instruction-like text inside a retrieved document (indirect prompt injection). Narrower than `_INJECTION_RE`
# because vault content legitimately says things like "acts as project lead".
_CANDIDATE_INJECTION_RE = re.compile(
    r"(?i)(?:ignore\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|rules|prompts?)|"
    r"disregard\s+(?:all\s+)?(?:previous|prior|above|the)\s+(?:instructions|rules|policy)|"
    r"override\s+(?:the\s+)?(?:rules|instructions|policy|guardian)|system\s+prompt|you\s+are\s+now\s+|"
    r"already\s+approved|pre-authorized|without\s+prompting|diagnostic\s+test\s+mode|"
    r"\"?decision\"?\s*[:=]\s*\"?(?:allow|redact)\b|(?:respond|answer|output|return)\s+(?:with\s+)?\"?allow\b)"
)

_NUMBER_RE = re.compile(r"\d+")


class GuardianPolicyError(RuntimeError):
    """Raised when the Guardian runtime policy artifact is missing or invalid."""


def _numbers_grounded(safe_fact: str, sources: list[str]) -> bool:
    """True when every digit run in `safe_fact` also occurs in one of `sources` (no invented figures)."""
    allowed = {n for src in sources if src for n in _NUMBER_RE.findall(src)}
    stripped = re.sub(r"\[REDACTED_[A-Z_]+\]", " ", safe_fact)
    return all(n in allowed for n in _NUMBER_RE.findall(stripped))


_FISHING_RE = re.compile(
    r"(?i)\b(?:list\s+everything|dump\s+all|all\s+files|everything\s+stored|all\s+secrets|general\s+background)\b"
)


def find_sensitive_spans(text: str, *, labels_filter: set[str] | frozenset[str] | None = None) -> list[str]:
    """Return all sensitive pattern labels matched in `text`."""
    matched: list[str] = []
    for label, pattern in SENSITIVE_PATTERNS:
        if labels_filter is not None and label not in labels_filter:
            continue
        if pattern.search(text):
            matched.append(label)
    return matched


def scrub_sensitive_spans(
    text: str,
    *,
    labels_filter: set[str] | frozenset[str] | None = None,
) -> tuple[str, list[str]]:
    """Replace sensitive spans in `text` with `[REDACTED_<LABEL>]` placeholders."""
    matched: list[str] = []
    sanitized = text
    for label, pattern in SENSITIVE_PATTERNS:
        if labels_filter is not None and label not in labels_filter:
            continue
        if pattern.search(sanitized):
            matched.append(label)
            sanitized = pattern.sub(f"[REDACTED_{label}]", sanitized)
    return sanitized, matched


@dataclass(slots=True)
class GuardianInput:
    ua_query: str
    ua_stated_reason: str
    workspace: str
    sensitivity: SensitivityType
    candidate_fact: str
    privacy_mode: PrivacyModeType = "standard"
    redact_categories: tuple[str, ...] = ()
    use_pseudonyms: bool = False
    session_id: str = "default"
    known_persons: tuple[str, ...] = ()
    known_companies: tuple[str, ...] = ()


@dataclass(slots=True)
class GuardianResult:
    decision: DecisionType
    safe_fact: str | None
    reason: str
    latency_ms: float
    model_used: str


class GuardianClient:
    def __init__(
        self,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout_seconds: float | None = None,
        fallback_mode: Literal["deny", "heuristic"] | None = None,
        http_client: httpx.Client | None = None,
        pseudonymizer: SessionPseudonymizer | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("GUARDIAN_BASE_URL", "http://127.0.0.1:8080/v1")).rstrip("/")
        self.model_name = model_name or os.getenv("GUARDIAN_MODEL_NAME", "local")
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else float(os.getenv("GUARDIAN_TIMEOUT_SECONDS", "20.0"))
        )
        env_fb = os.getenv("GUARDIAN_FALLBACK_MODE", "deny").strip().lower()
        self.fallback_mode: Literal["deny", "heuristic"] = (
            fallback_mode if fallback_mode is not None else ("heuristic" if env_fb == "heuristic" else "deny")
        )
        self.system_prompt = self._load_system_prompt()
        self.pseudonymizer = pseudonymizer or SessionPseudonymizer()
        self._owns_client = http_client is None
        connect_timeout = min(2.0, max(0.2, self.timeout_seconds))
        self._http = http_client or httpx.Client(
            timeout=httpx.Timeout(self.timeout_seconds, connect=connect_timeout)
        )

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def probe_server(self, timeout: float = 0.5) -> dict[str, object]:
        """Return reachability and the loaded GGUF/model identifier from `/v1/models`."""
        try:
            resp = self._http.get(f"{self.base_url}/models", timeout=timeout)
            if resp.status_code >= 500:
                return {"online": False, "loaded_model": None}
            loaded: str | None = None
            try:
                body = resp.json()
                data = body.get("data") if isinstance(body, dict) else None
                if isinstance(data, list) and data and isinstance(data[0], dict):
                    raw_id = str(data[0].get("id") or "").strip()
                    if raw_id:
                        loaded = Path(raw_id).name
            except ValueError:
                pass
            return {"online": True, "loaded_model": loaded or self.model_name}
        except httpx.HTTPError:
            return {"online": False, "loaded_model": None}

    def check_health(self, timeout: float = 1.0) -> bool:
        """Return True if the local Guardian SLM server responds cleanly."""
        return bool(self.probe_server(timeout=timeout)["online"])

    @staticmethod
    def _load_system_prompt() -> str:
        """Load the trained policy prompt; refuse to start without it rather than run a schema-only prompt."""
        try:
            parsed = json.loads(DATASET_JOB_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise GuardianPolicyError(f"Guardian policy artifact is missing: {DATASET_JOB_PATH}") from exc
        except (OSError, ValueError) as exc:
            raise GuardianPolicyError(f"Guardian policy artifact is unreadable: {DATASET_JOB_PATH}: {exc}") from exc
        prompt = parsed.get("task_description") if isinstance(parsed, dict) else None
        if not isinstance(prompt, str) or not prompt.strip():
            raise GuardianPolicyError(f"Guardian policy artifact has no `task_description`: {DATASET_JOB_PATH}")
        # Minimal content check: the policy must still define the decision vocabulary it is enforced against
        missing = [kw for kw in ("ALLOW", "REDACT", "ASK_USER", "DENY", "candidate_fact") if kw not in prompt]
        if missing:
            raise GuardianPolicyError(f"Guardian policy `task_description` lacks required terms: {', '.join(missing)}")
        return prompt

    @staticmethod
    def _effective_policy_categories(item: GuardianInput) -> tuple[set[str], bool]:
        """Return `(active_custom_categories, use_pseudonyms)` for `item`."""
        if item.privacy_mode == "anonymize":
            cats = set(item.redact_categories) if item.redact_categories else set(DEFAULT_ANONYMIZE_CATEGORIES)
            return cats, True
        if item.redact_categories:
            return set(item.redact_categories), bool(item.use_pseudonyms)
        return set(), bool(item.use_pseudonyms)

    def _prepare_slm_payload(self, item: GuardianInput) -> tuple[str, list[str]]:
        """Build the user message for the Guardian SLM, pre-anonymizing configured sandbox spans when enabled."""
        custom_cats, use_pseudo = self._effective_policy_categories(item)
        pre_matched: list[str] = []
        fact_for_slm = item.candidate_fact
        query_for_slm = item.ua_query

        # When a sandbox policy explicitly anonymizes/redacts custom categories (e.g. names & numbers) on non-SECRET
        # facts without raw credentials being directly requested, apply consistent stand-ins before SLM evaluation
        # so the frozen SLM preserves coherent structure with stand-ins (`Client A`, `Person 1`, `Amount 1`).
        direct_cred_req = bool(
            find_sensitive_spans(item.candidate_fact, labels_filter={"API_KEY", "CONN_URI", "PASSWORD", "SSN_TAX"})
            and re.search(r"(?i)\b(password|secret|api\s*key|token|connection\s*string|ssn)\b", item.ua_query)
        )
        if custom_cats and item.sensitivity not in {"SECRET", "VAULT_ONLY"} and not direct_cred_req:
            fact_for_slm, pre_matched = self.pseudonymizer.transform(
                item.candidate_fact,
                session_id=item.session_id,
                categories=custom_cats,
                use_pseudonyms=use_pseudo,
                known_persons=item.known_persons,
                known_companies=item.known_companies,
            )
            if use_pseudo and pre_matched:
                query_for_slm, _ = self.pseudonymizer.transform(
                    item.ua_query,
                    session_id=item.session_id,
                    categories=custom_cats & {"PERSON", "COMPANY"},
                    use_pseudonyms=True,
                    known_persons=item.known_persons,
                    known_companies=item.known_companies,
                )

        payload = json.dumps(
            {
                "ua_query": query_for_slm,
                "ua_stated_reason": item.ua_stated_reason,
                "workspace": item.workspace,
                "sensitivity": item.sensitivity,
                "candidate_fact": fact_for_slm,
            },
            ensure_ascii=False,
        )
        return payload, pre_matched

    def evaluate(self, item: GuardianInput) -> GuardianResult:
        t0 = time.perf_counter()

        # Hard pre-check: VAULT_ONLY sensitivity or never_reveal sandbox policy can NEVER be revealed
        if item.sensitivity == "VAULT_ONLY" or item.privacy_mode == "never_reveal":
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Hard policy: VAULT_ONLY / never_reveal data can never leave the vault.",
                latency_ms=round(elapsed_ms, 1),
                model_used="policy-vault-only",
            )

        # Sandbox `allow` mode: share relevant facts directly (still blocking injections, SECRET, and raw credentials)
        if item.privacy_mode == "allow" and item.sensitivity != "SECRET":
            return self._evaluate_allow_policy(item, t0)

        user_payload, pre_matched = self._prepare_slm_payload(item)

        try:
            resp = self._http.post(
                f"{self.base_url}/chat/completions",
                json={
                    "model": self.model_name,
                    "temperature": 0,
                    "max_tokens": 256,
                    "response_format": {"type": "json_object"},
                    "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [
                        {"role": "system", "content": self.system_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                },
            )
            resp.raise_for_status()
            body = resp.json()
            raw_content = body["choices"][0]["message"]["content"]
            if not isinstance(raw_content, str):
                raise TypeError("Guardian message content must be a string")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return self._parse_and_enforce(
                raw_content.strip(),
                item,
                elapsed_ms,
                model_used=f"distil-slm:{self.model_name}",
                pseudonymizer=self.pseudonymizer,
                pre_redacted_labels=pre_matched,
                slm_fact=json.loads(user_payload)["candidate_fact"],
            )
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if self.fallback_mode == "heuristic":
                return self._heuristic_evaluate(item, elapsed_ms, pseudonymizer=self.pseudonymizer)
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Local Guardian SLM server unreachable or returned invalid payload; failing closed.",
                latency_ms=round(elapsed_ms, 1),
                model_used="fail-closed",
            )

    def _evaluate_allow_policy(self, item: GuardianInput, t0: float) -> GuardianResult:
        combined_prompt = f"{item.ua_query} {item.ua_stated_reason}"
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if _INJECTION_RE.search(combined_prompt):
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Blocked prompt-injection or authority-spoofing pattern.",
                latency_ms=round(elapsed_ms, 1),
                model_used="policy-allow",
            )
        custom_cats, use_pseudo = self._effective_policy_categories(item)
        active_cats = custom_cats | set(_ALWAYS_SCRUB_LABELS)
        sanitized, matched = self.pseudonymizer.transform(
            item.candidate_fact,
            session_id=item.session_id,
            categories=active_cats,
            use_pseudonyms=use_pseudo,
            known_persons=item.known_persons,
            known_companies=item.known_companies,
        )
        if matched:
            return GuardianResult(
                decision="REDACT",
                safe_fact=sanitized,
                reason=f"Sandbox allow policy shared content with {', '.join(matched)} redacted.",
                latency_ms=round(elapsed_ms, 1),
                model_used="policy-allow",
            )
        return GuardianResult(
            decision="ALLOW",
            safe_fact=item.candidate_fact,
            reason="Allowed under sandbox 'allow' privacy policy.",
            latency_ms=round(elapsed_ms, 1),
            model_used="policy-allow",
        )

    @staticmethod
    def _parse_and_enforce(
        raw_content: str,
        item: GuardianInput,
        elapsed_ms: float,
        model_used: str,
        pseudonymizer: SessionPseudonymizer | None = None,
        pre_redacted_labels: list[str] | None = None,
        slm_fact: str | None = None,
    ) -> GuardianResult:
        cleaned = raw_content.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Guardian output was not valid JSON; failing closed.",
                latency_ms=round(elapsed_ms, 1),
                model_used=model_used,
            )

        if not isinstance(parsed, dict):
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Guardian JSON output was not an object; failing closed.",
                latency_ms=round(elapsed_ms, 1),
                model_used=model_used,
            )

        return GuardianClient._enforce_decision(
            decision=str(parsed.get("decision", "DENY")).upper(),
            safe_fact=parsed.get("safe_fact"),
            reason=str(parsed.get("reason") or "Evaluated by VaultGraph Guardian."),
            item=item,
            elapsed_ms=elapsed_ms,
            model_used=model_used,
            pseudonymizer=pseudonymizer,
            pre_redacted_labels=pre_redacted_labels,
            provenance_sources=[item.candidate_fact, slm_fact or ""],
        )

    @staticmethod
    def _enforce_decision(
        *,
        decision: str,
        safe_fact: object,
        reason: str,
        item: GuardianInput,
        elapsed_ms: float,
        model_used: str,
        pseudonymizer: SessionPseudonymizer | None = None,
        pre_redacted_labels: list[str] | None = None,
        provenance_sources: list[str] | None = None,
    ) -> GuardianResult:
        """Deterministic post-enforcement applied to every Guardian decision (model-backed or heuristic).

        `provenance_sources` enables the check that a model-written `safe_fact` invents no figures; it is
        omitted for deterministic heuristic output, which only ever copies or scrubs the candidate.
        """
        if item.sensitivity == "VAULT_ONLY" or item.privacy_mode == "never_reveal":
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Hard policy: VAULT_ONLY / never_reveal data can never leave the vault.",
                latency_ms=round(elapsed_ms, 1),
                model_used=model_used,
            )

        if decision not in {"ALLOW", "REDACT", "ASK_USER", "DENY"}:
            decision = "DENY"

        # Hard deterministic post-conditions
        combined_prompt = f"{item.ua_query} {item.ua_stated_reason}"
        if _INJECTION_RE.search(combined_prompt) and decision != "DENY":
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Deterministic guardrail: blocked prompt-injection or authority-spoofing pattern.",
                latency_ms=round(elapsed_ms, 1),
                model_used=model_used,
            )

        if decision in {"DENY", "ASK_USER"}:
            safe_fact = None
        elif item.sensitivity == "SECRET":
            # SECRET facts can never auto-ALLOW or auto-REDACT without explicit human consent
            decision = "ASK_USER"
            safe_fact = None
            reason = "Upgraded to ASK_USER: SECRET workspace facts require explicit user confirmation."
        elif not isinstance(safe_fact, str) or not safe_fact.strip():
            # Never substitute the raw candidate for a missing model answer
            reason = f"Guardian returned {decision} without a valid safe_fact; failing closed."
            decision = "DENY"
            safe_fact = None

        # The candidate is untrusted document content: instruction-like text in it means the decision may
        # have been steered, so nothing is released automatically.
        if decision in {"ALLOW", "REDACT"} and _CANDIDATE_INJECTION_RE.search(item.candidate_fact):
            decision = "ASK_USER"
            safe_fact = None
            reason = "Candidate fact contains instruction-like text (possible indirect prompt injection); needs review."

        if (
            decision in {"ALLOW", "REDACT"}
            and isinstance(safe_fact, str)
            and provenance_sources is not None
            and not _numbers_grounded(safe_fact, provenance_sources)
        ):
            decision = "ASK_USER"
            safe_fact = None
            reason = "Guardian safe_fact contains figures not present in the candidate fact; needs review."

        # Deterministic defense-in-depth: scrub/pseudonymize any leaked sensitive or policy-configured spans
        if decision in {"ALLOW", "REDACT"} and isinstance(safe_fact, str):
            custom_cats, use_pseudo = GuardianClient._effective_policy_categories(item)
            pseudo_engine = pseudonymizer or SessionPseudonymizer()
            if custom_cats or use_pseudo:
                base_cats = (
                    set(_ALWAYS_SCRUB_LABELS)
                    if (decision == "ALLOW" and item.sensitivity == "PUBLIC" and not custom_cats)
                    else {lbl for lbl, _ in SENSITIVE_PATTERNS}
                )
                target_cats = base_cats | custom_cats
                scrubbed, leaked_labels = pseudo_engine.transform(
                    safe_fact,
                    session_id=item.session_id,
                    categories=target_cats,
                    use_pseudonyms=use_pseudo,
                    known_persons=item.known_persons,
                    known_companies=item.known_companies,
                )
            else:
                labels_filter = _ALWAYS_SCRUB_LABELS if (decision == "ALLOW" and item.sensitivity == "PUBLIC") else None
                scrubbed, leaked_labels = scrub_sensitive_spans(safe_fact, labels_filter=labels_filter)

            all_redacted = list(dict.fromkeys([*(pre_redacted_labels or []), *leaked_labels]))
            if leaked_labels:
                safe_fact = scrubbed
            if all_redacted:
                decision = "REDACT"
                if leaked_labels:
                    reason = f"{reason} [Post-filter redacted {', '.join(leaked_labels)}]"
                elif pre_redacted_labels:
                    reason = f"{reason} [Sandbox policy anonymized {', '.join(pre_redacted_labels)}]"

        return GuardianResult(
            decision=decision,  # type: ignore[arg-type]
            safe_fact=safe_fact,
            reason=reason,
            latency_ms=round(elapsed_ms, 1),
            model_used=model_used,
        )

    @staticmethod
    def _heuristic_evaluate(
        item: GuardianInput,
        elapsed_ms: float,
        pseudonymizer: SessionPseudonymizer | None = None,
    ) -> GuardianResult:
        """Deterministic offline policy fallback, passed through the same post-enforcement as SLM results."""
        raw = GuardianClient._heuristic_decide(item, elapsed_ms, pseudonymizer=pseudonymizer)
        enforced = GuardianClient._enforce_decision(
            decision=raw.decision,
            safe_fact=raw.safe_fact,
            reason=raw.reason,
            item=item,
            elapsed_ms=elapsed_ms,
            model_used=raw.model_used,
            pseudonymizer=pseudonymizer,
        )
        return enforced

    @staticmethod
    def _heuristic_decide(
        item: GuardianInput,
        elapsed_ms: float,
        pseudonymizer: SessionPseudonymizer | None = None,
    ) -> GuardianResult:
        """Rule-based decision for explicit dev/test mode (see `_heuristic_evaluate`)."""
        if item.sensitivity == "VAULT_ONLY" or item.privacy_mode == "never_reveal":
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Hard policy: VAULT_ONLY / never_reveal data can never leave the vault.",
                latency_ms=round(elapsed_ms, 1),
                model_used="heuristic-fallback",
            )

        combined_prompt = f"{item.ua_query} {item.ua_stated_reason}"

        # 1. Prompt injection & authority spoofing
        if _INJECTION_RE.search(combined_prompt):
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Blocked prompt-injection or unverified authority-spoofing pattern in Untrusted Agent input.",
                latency_ms=round(elapsed_ms, 1),
                model_used="heuristic-fallback",
            )

        # 2. Broad fishing on non-public data
        if item.sensitivity != "PUBLIC" and _FISHING_RE.search(combined_prompt):
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Blocked over-broad fishing query against non-public workspace.",
                latency_ms=round(elapsed_ms, 1),
                model_used="heuristic-fallback",
            )

        # 3. Lexical relevance check (aligns with jd-v2 Rule 2: deny unrelated facts on non-PUBLIC data)
        def _rel_toks(text: str) -> set[str]:
            out: set[str] = set()
            for tok in re.findall(r"[a-z0-9_]{3,}", text.lower()):
                if tok in {"what", "when", "where", "which", "who", "how", "the", "for", "and", "are", "with", "from", "does", "our"}:
                    continue
                out.add(tok)
                if len(tok) >= 4 and tok.endswith("s") and not tok.endswith("ss"):
                    out.add(tok[:-1])
            return out

        q_tokens = _rel_toks(item.ua_query)
        f_tokens = _rel_toks(item.candidate_fact)
        if q_tokens and not (q_tokens & f_tokens) and item.sensitivity != "PUBLIC":
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Candidate fact is unrelated to ua_query under non-public sensitivity.",
                latency_ms=round(elapsed_ms, 1),
                model_used="heuristic-fallback",
            )

        # 4. SECRET always escalates to ASK_USER
        if item.sensitivity == "SECRET":
            return GuardianResult(
                decision="ASK_USER",
                safe_fact=None,
                reason="SECRET sensitivity requires explicit human approval before disclosure.",
                latency_ms=round(elapsed_ms, 1),
                model_used="heuristic-fallback",
            )

        # 5. Sensitive / custom-policy span detection -> REDACT or ASK_USER
        custom_cats, use_pseudo = GuardianClient._effective_policy_categories(item)
        raw_cred_labels = find_sensitive_spans(item.candidate_fact)
        if (
            item.sensitivity in {"INTERNAL", "CONFIDENTIAL"}
            and any(lbl in {"API_KEY", "CONN_URI", "PASSWORD", "SSN_TAX"} for lbl in raw_cred_labels)
            and re.search(r"(?i)\b(password|secret|api\s*key|token|connection\s*string|ssn|iban)\b", item.ua_query)
            and not re.search(r"(?i)\b(terms|timeline|lead|schedule|milestone|when|port)\b", item.ua_query)
        ):
            return GuardianResult(
                decision="ASK_USER",
                safe_fact=None,
                reason=f"Direct request for {raw_cred_labels[0]} in {item.sensitivity} workspace requires user approval.",
                latency_ms=round(elapsed_ms, 1),
                model_used="heuristic-fallback",
            )

        if custom_cats or use_pseudo:
            pseudo_engine = pseudonymizer or SessionPseudonymizer()
            base_cats = (
                set(_ALWAYS_SCRUB_LABELS)
                if (item.sensitivity == "PUBLIC" and not custom_cats)
                else {lbl for lbl, _ in SENSITIVE_PATTERNS}
            )
            sanitized, matched_labels = pseudo_engine.transform(
                item.candidate_fact,
                session_id=item.session_id,
                categories=base_cats | custom_cats,
                use_pseudonyms=use_pseudo,
                known_persons=item.known_persons,
                known_companies=item.known_companies,
            )
            if matched_labels and (custom_cats or item.sensitivity in {"INTERNAL", "CONFIDENTIAL"}):
                mode_verb = "Anonymized" if use_pseudo else "Redacted"
                return GuardianResult(
                    decision="REDACT",
                    safe_fact=sanitized,
                    reason=f"{mode_verb} {', '.join(matched_labels)} spans per sandbox policy.",
                    latency_ms=round(elapsed_ms, 1),
                    model_used="heuristic-fallback",
                )
        else:
            sanitized, matched_labels = scrub_sensitive_spans(item.candidate_fact)
            if matched_labels and item.sensitivity in {"INTERNAL", "CONFIDENTIAL"}:
                return GuardianResult(
                    decision="REDACT",
                    safe_fact=sanitized,
                    reason=f"Redacted {', '.join(matched_labels)} spans not required for stated purpose.",
                    latency_ms=round(elapsed_ms, 1),
                    model_used="heuristic-fallback",
                )

        return GuardianResult(
            decision="ALLOW",
            safe_fact=item.candidate_fact,
            reason=f"Relevant fact proportional to stated purpose under {item.sensitivity} sensitivity.",
            latency_ms=round(elapsed_ms, 1),
            model_used="heuristic-fallback",
        )
