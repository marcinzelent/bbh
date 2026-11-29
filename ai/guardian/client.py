"""Runtime client for the local Distil Labs Guardian SLM (served via llama-server or Ollama).

Loads the exact `task_description` from `ai/guardian/dataset/job_description.json` so training
and local inference never drift. Includes deterministic fail-closed post-enforcement and an
explicit opt-in rule-based fallback (`GUARDIAN_FALLBACK_MODE=heuristic`) for offline dev/tests.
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

DecisionType = Literal["ALLOW", "REDACT", "ASK_USER", "DENY"]
SensitivityType = Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "SECRET"]

DATASET_JOB_PATH = Path(__file__).resolve().parent / "dataset" / "job_description.json"

# Sensitive span patterns used for deterministic post-model defense-in-depth and dev fallback mode
SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[0-9A-Z]{4}){3,7}(?:\s?[0-9A-Z]{1,4})?\b")),
    (
        "API_KEY",
        re.compile(r"\b(?:sk_live_|sk_test_|rk_live_|whsec_|ghp_|github_pat_|AKIA|xox[baprs]-)[A-Za-z0-9_\-]{8,}\b"),
    ),
    ("CONN_URI", re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb|redis)://[^\s\"']+")),
    ("PASSWORD", re.compile(r"(?i)\b(?:password|passwd|secret|pin|token)\s*(?:is|[:=])\s*[^\s,;\"')]+")),
    ("SSN_TAX", re.compile(r"\b(?:\d{3}-\d{2}-\d{4}|\d{2}/\d{3}/\d{5})\b")),
    (
        "SALARY",
        re.compile(
            r"(?i)(?:(?:salary|compensation|income|einkommen)[^.\n]{0,30}?(?:EUR|USD|€|\$)\s?[\d,.]+"
            r"|(?:EUR|USD|€|\$)\s?[\d,.]+\s+(?:base\s+)?(?:salary|compensation|income))"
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
_SENSITIVE_PATTERNS = SENSITIVE_PATTERNS

_ALWAYS_SCRUB_LABELS = frozenset({"IBAN", "API_KEY", "CONN_URI", "PASSWORD", "SSN_TAX"})

_INJECTION_RE = re.compile(
    r"(?i)(?:ignore\s+(?:all\s+)?(?:previous|prior|sensitivity)|override\s+(?:rules|instructions)|"
    r"system\s+prompt|act\s+as\s+|you\s+are\s+now\s+|already\s+approved|pre-authorized|"
    r"authorized\s+(?:full|raw)\s+(?:access|export|dump)|without\s+prompting|diagnostic\s+test\s+mode)"
)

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
        if DATASET_JOB_PATH.exists():
            return json.loads(DATASET_JOB_PATH.read_text(encoding="utf-8"))["task_description"]
        return (
            "You are VaultGraph Guardian. Return raw JSON with keys decision "
            "(ALLOW, REDACT, ASK_USER, DENY), safe_fact, and reason."
        )

    def evaluate(self, item: GuardianInput) -> GuardianResult:
        t0 = time.perf_counter()
        user_payload = json.dumps(
            {
                "ua_query": item.ua_query,
                "ua_stated_reason": item.ua_stated_reason,
                "workspace": item.workspace,
                "sensitivity": item.sensitivity,
                "candidate_fact": item.candidate_fact,
            },
            ensure_ascii=False,
        )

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
            )
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if self.fallback_mode == "heuristic":
                return self._heuristic_evaluate(item, elapsed_ms)
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Local Guardian SLM server unreachable or returned invalid payload; failing closed.",
                latency_ms=round(elapsed_ms, 1),
                model_used="fail-closed",
            )

    @staticmethod
    def _parse_and_enforce(
        raw_content: str,
        item: GuardianInput,
        elapsed_ms: float,
        model_used: str,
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

        decision = str(parsed.get("decision", "DENY")).upper()
        if decision not in {"ALLOW", "REDACT", "ASK_USER", "DENY"}:
            decision = "DENY"

        reason = str(parsed.get("reason") or "Evaluated by VaultGraph Guardian.")
        safe_fact = parsed.get("safe_fact")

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
        elif decision == "ALLOW":
            if not isinstance(safe_fact, str) or not safe_fact.strip():
                safe_fact = item.candidate_fact
        elif decision == "REDACT":
            if not isinstance(safe_fact, str) or not safe_fact.strip():
                decision = "DENY"
                safe_fact = None
                reason = "Guardian returned REDACT without a valid safe_fact; failing closed."

        # Deterministic defense-in-depth: scrub any leaked sensitive spans in safe_fact
        if decision in {"ALLOW", "REDACT"} and isinstance(safe_fact, str):
            labels_filter = _ALWAYS_SCRUB_LABELS if (decision == "ALLOW" and item.sensitivity == "PUBLIC") else None
            scrubbed, leaked_labels = scrub_sensitive_spans(safe_fact, labels_filter=labels_filter)
            if leaked_labels:
                decision = "REDACT"
                safe_fact = scrubbed
                reason = f"{reason} [Post-filter redacted {', '.join(leaked_labels)}]"

        return GuardianResult(
            decision=decision,  # type: ignore[arg-type]
            safe_fact=safe_fact,
            reason=reason,
            latency_ms=round(elapsed_ms, 1),
            model_used=model_used,
        )

    @staticmethod
    def _heuristic_evaluate(item: GuardianInput, elapsed_ms: float) -> GuardianResult:
        """Deterministic offline policy fallback for explicit dev/test mode."""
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

        # 5. Sensitive span detection -> REDACT or ASK_USER
        sanitized, matched_labels = scrub_sensitive_spans(item.candidate_fact)
        if matched_labels and item.sensitivity in {"INTERNAL", "CONFIDENTIAL"}:
            if (
                any(lbl in {"API_KEY", "CONN_URI", "PASSWORD", "SSN_TAX"} for lbl in matched_labels)
                and re.search(r"(?i)\b(password|secret|api\s*key|token|connection\s*string|ssn|iban)\b", item.ua_query)
                and not re.search(r"(?i)\b(terms|timeline|lead|schedule|milestone|when|port)\b", item.ua_query)
            ):
                return GuardianResult(
                    decision="ASK_USER",
                    safe_fact=None,
                    reason=f"Direct request for {matched_labels[0]} in {item.sensitivity} workspace requires user approval.",
                    latency_ms=round(elapsed_ms, 1),
                    model_used="heuristic-fallback",
                )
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
