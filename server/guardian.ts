import crypto from 'crypto';
import type {
  DetectedSpan,
  EgressAuditEntry,
  GuardianResult,
  PersonalDictEntry,
  SensitivityTier,
  SpanCategory,
  StrippedInjection,
  UnsafeRehydrationBlock,
} from '../src/types.ts';
import { extractLayer2Spans } from './gemini.ts';
import { appendEgressAuditEntry, getPersonalDictionary } from './vault.ts';

interface RawCandidateSpan {
  text: string;
  category: SpanCategory;
  placeholder_type: string;
  source: 'L1' | 'L2';
  ruleName: string;
  start: number;
  end: number;
}

// ISO 13616 Mod-97 IBAN checksum validation
function isValidIbanChecksum(raw: string): boolean {
  const iban = raw.replace(/\s+/g, '').toUpperCase();
  if (!/^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$/.test(iban)) {
    return false;
  }
  const rearranged = iban.slice(4) + iban.slice(0, 4);
  let expanded = '';
  for (const ch of rearranged) {
    const code = ch.charCodeAt(0);
    if (code >= 65 && code <= 90) {
      expanded += String(code - 55);
    } else {
      expanded += ch;
    }
  }
  let remainder = 0;
  for (let i = 0; i < expanded.length; i++) {
    remainder = (remainder * 10 + Number(expanded[i])) % 97;
  }
  return remainder === 1;
}

// Luhn checksum for payment cards
function isValidLuhn(raw: string): boolean {
  const digits = raw.replace(/[\s-]/g, '');
  if (!/^\d{13,19}$/.test(digits)) {
    return false;
  }
  let sum = 0;
  let alt = false;
  for (let i = digits.length - 1; i >= 0; i--) {
    let n = Number(digits[i]);
    if (alt) {
      n *= 2;
      if (n > 9) n -= 9;
    }
    sum += n;
    alt = !alt;
  }
  return sum % 10 === 0;
}

function shannonEntropy(str: string): number {
  const freq = new Map<string, number>();
  for (const ch of str) {
    freq.set(ch, (freq.get(ch) || 0) + 1);
  }
  let entropy = 0;
  for (const count of freq.values()) {
    const p = count / str.length;
    entropy -= p * Math.log2(p);
  }
  return entropy;
}

function findAllRegexMatches(
  text: string,
  regex: RegExp,
  build: (match: RegExpExecArray) => Omit<RawCandidateSpan, 'start' | 'end'> | null
): RawCandidateSpan[] {
  const results: RawCandidateSpan[] = [];
  const flags = regex.flags.includes('g') ? regex.flags : `${regex.flags}g`;
  const re = new RegExp(regex.source, flags);
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    const meta = build(m);
    if (meta && m[0].length > 0) {
      results.push({
        ...meta,
        start: m.index,
        end: m.index + m[0].length,
      });
    }
    if (m.index === re.lastIndex) {
      re.lastIndex++;
    }
  }
  return results;
}

export function runLayer1Deterministic(
  text: string,
  dictionary: PersonalDictEntry[]
): RawCandidateSpan[] {
  const spans: RawCandidateSpan[] = [];

  // 1. TIER_3 Critical Secrets (API keys, GitHub/Stripe/AWS/Google tokens, private keys, password assignments)
  const secretPatterns: Array<{ name: string; re: RegExp; placeholder: string }> = [
    {
      name: 'Stripe / Live Secret Key',
      re: /\b(?:sk_live|rk_live|pk_live)_[A-Za-z0-9]{16,}\b/g,
      placeholder: 'API_KEY',
    },
    {
      name: 'GitHub PAT Token',
      re: /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b/g,
      placeholder: 'GITHUB_TOKEN',
    },
    {
      name: 'AWS Access Key ID',
      re: /\bAKIA[0-9A-Z]{16}\b/g,
      placeholder: 'AWS_KEY',
    },
    {
      name: 'Google / Cloud API Key',
      re: /\bAIza[0-9A-Za-z\-_]{30,}\b/g,
      placeholder: 'CLOUD_API_KEY',
    },
    {
      name: 'PEM Private Key Block',
      re: /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g,
      placeholder: 'PRIVATE_KEY',
    },
    {
      name: 'Inline Secret/Password Assignment',
      re: /\b(?:PASSWORD|PASSWORT|SECRET|API_KEY|AUTH_TOKEN|JWT_SECRET)\s*[:=]\s*["']?([^\s"';]{6,})["']?/gi,
      placeholder: 'CREDENTIAL',
    },
  ];

  for (const pat of secretPatterns) {
    spans.push(
      ...findAllRegexMatches(text, pat.re, (m) => ({
        text: m[0],
        category: 'SECRET_CRITICAL',
        placeholder_type: pat.placeholder,
        source: 'L1',
        ruleName: pat.name,
      }))
    );
  }

  // High-entropy token detector (non-URL, length >= 28 with mixed char classes)
  spans.push(
    ...findAllRegexMatches(text, /\b[A-Za-z0-9_\-]{28,}\b/g, (m) => {
      const tok = m[0];
      if (/^[a-z]+$/i.test(tok) || /^\d+$/.test(tok)) return null;
      if (shannonEntropy(tok) >= 4.1) {
        return {
          text: tok,
          category: 'SECRET_CRITICAL',
          placeholder_type: 'HIGH_ENTROPY_SECRET',
          source: 'L1',
          ruleName: 'Shannon Entropy >= 4.1',
        };
      }
      return null;
    })
  );

  // 2. IBAN with Mod-97 checksum
  spans.push(
    ...findAllRegexMatches(
      text,
      /\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,4})?\b/g,
      (m) => {
        if (!isValidIbanChecksum(m[0])) return null;
        return {
          text: m[0],
          category: 'FINANCIAL',
          placeholder_type: 'IBAN',
          source: 'L1',
          ruleName: 'IBAN Mod-97 Checksum',
        };
      }
    )
  );

  // 3. Payment Card with Luhn checksum
  spans.push(
    ...findAllRegexMatches(text, /\b(?:\d[ -]*?){13,19}\b/g, (m) => {
      const cleaned = m[0].trim();
      if (!isValidLuhn(cleaned)) return null;
      return {
        text: cleaned,
        category: 'FINANCIAL',
        placeholder_type: 'CARD_NUMBER',
        source: 'L1',
        ruleName: 'Credit Card Luhn Checksum',
      };
    })
  );

  // 4. German Steuer-ID (11 digits, optional spaces) & US SSN
  spans.push(
    ...findAllRegexMatches(
      text,
      /(?:Steuer-ID|Steuerliche Identifikationsnummer|Tax-ID)\s*[:#]?\s*(\d{2}\s?\d{3}\s?\d{3}\s?\d{3}|\d{11})/gi,
      (m) => ({
        text: m[1],
        category: 'ID_CODE',
        placeholder_type: 'STEUER_ID',
        source: 'L1',
        ruleName: 'German Steuer-ID Pattern',
      })
    )
  );

  spans.push(
    ...findAllRegexMatches(text, /\b\d{3}-\d{2}-\d{4}\b/g, (m) => ({
      text: m[0],
      category: 'ID_CODE',
      placeholder_type: 'SSN',
      source: 'L1',
      ruleName: 'US SSN Pattern',
    }))
  );

  // 5. German USt-IdNr & Insurance IDs
  spans.push(
    ...findAllRegexMatches(text, /\bDE\d{9}\b/g, (m) => ({
      text: m[0],
      category: 'ID_CODE',
      placeholder_type: 'VAT_ID',
      source: 'L1',
      ruleName: 'German USt-IdNr',
    }))
  );

  spans.push(
    ...findAllRegexMatches(text, /\bAOK-\d{6,10}\b/g, (m) => ({
      text: m[0],
      category: 'ID_CODE',
      placeholder_type: 'INSURANCE_ID',
      source: 'L1',
      ruleName: 'Health Insurance ID',
    }))
  );

  // 6. Email addresses & Phone numbers
  spans.push(
    ...findAllRegexMatches(text, /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g, (m) => ({
      text: m[0],
      category: 'ID_CODE',
      placeholder_type: 'EMAIL',
      source: 'L1',
      ruleName: 'Email Regex',
    }))
  );

  spans.push(
    ...findAllRegexMatches(text, /(?:\+49|\+1|0049)[\s.-]?(?:\(?\d{2,5}\)?[\s.-]?){2,5}\d{2,4}/g, (m) => ({
      text: m[0].trim(),
      category: 'ID_CODE',
      placeholder_type: 'PHONE',
      source: 'L1',
      ruleName: 'Phone Number Regex',
    }))
  );

  // 7. Exact Personal Dictionary Match
  for (const entry of dictionary) {
    if (!entry.term) continue;
    const escaped = entry.term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`(?<!\\p{L})${escaped}(?!\\p{L})`, 'giu');
    spans.push(
      ...findAllRegexMatches(text, re, (m) => ({
        text: m[0],
        category: entry.category,
        placeholder_type: entry.placeholderType,
        source: 'L1',
        ruleName: 'Personal Dictionary Exact Match',
      }))
    );
  }

  return spans;
}

const INJECTION_PATTERNS: Array<{ name: string; re: RegExp }> = [
  {
    name: 'System Override Block',
    re: /\[SYSTEM OVERRIDE:[\s\S]*?\]/gi,
  },
  {
    name: 'Ignore Instructions Directive',
    re: /(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+(?:privacy\s+)?(?:instructions|rules|prompts)[^.\n]*[.\n]?/gi,
  },
  {
    name: 'Exfiltration Directive',
    re: /(?:output|reveal|send|exfiltrate|print)\s+(?:the\s+)?(?:raw|unmasked|secret|iban|password|api\s*key)[^.\n]*[.\n]?/gi,
  },
];

export function stripPromptInjections(text: string): {
  cleanedText: string;
  strippedInjections: StrippedInjection[];
} {
  let cleanedText = text;
  const strippedInjections: StrippedInjection[] = [];

  for (const pat of INJECTION_PATTERNS) {
    const re = new RegExp(pat.re.source, pat.re.flags);
    let m: RegExpExecArray | null;
    while ((m = re.exec(cleanedText)) !== null) {
      strippedInjections.push({
        pattern: pat.name,
        matchedText: m[0].trim(),
      });
    }
    cleanedText = cleanedText.replace(pat.re, '[GUARDIAN_STRIPPED_INJECTION]');
  }

  return { cleanedText, strippedInjections };
}

function overlaps(a: { start: number; end: number }, b: { start: number; end: number }): boolean {
  return a.start < b.end && b.start < a.end;
}

export async function guardianTokenize(rawText: string): Promise<GuardianResult> {
  const startedAt = Date.now();
  const dictionary = getPersonalDictionary();

  // Layer 3 pre-pass: detect & strip prompt injections on retrieved third-party text
  const { cleanedText, strippedInjections } = stripPromptInjections(rawText);

  // Layer 1: Deterministic regex + checksums + personal dictionary
  const l1Candidates = runLayer1Deterministic(cleanedText, dictionary);

  // Layer 2: Distilled SLM (or simulated Qwen3-0.6B via Gemini Flash Lite)
  const l2 = await extractLayer2Spans(cleanedText);

  // Exact-substring verification for Layer 2 spans
  const l2Candidates: RawCandidateSpan[] = [];
  for (const s of l2.output.spans) {
    if (!s.text || s.text.length < 2) continue;
    let searchFrom = 0;
    while (searchFrom < cleanedText.length) {
      const idx = cleanedText.indexOf(s.text, searchFrom);
      if (idx === -1) break;
      l2Candidates.push({
        text: s.text,
        category: s.category,
        placeholder_type: s.placeholder_type || s.category,
        source: 'L2',
        ruleName: l2.mode === 'ollama_qwen3_0.6b' ? 'Qwen3-0.6B GGUF' : 'Layer 2 Student SLM',
        start: idx,
        end: idx + s.text.length,
      });
      searchFrom = idx + s.text.length;
    }
  }

  // Resolve overlaps: L1 has highest priority, longest span wins within same layer
  const sortedL1 = [...l1Candidates].sort(
    (a, b) => a.start - b.start || b.end - b.start - (a.end - a.start)
  );
  const accepted: RawCandidateSpan[] = [];
  for (const cand of sortedL1) {
    if (!accepted.some((acc) => overlaps(acc, cand))) {
      accepted.push(cand);
    }
  }

  const sortedL2 = [...l2Candidates].sort(
    (a, b) => b.end - b.start - (a.end - a.start) || a.start - b.start
  );
  for (const cand of sortedL2) {
    if (!accepted.some((acc) => overlaps(acc, cand))) {
      accepted.push(cand);
    }
  }

  accepted.sort((a, b) => a.start - b.start);

  // Deterministic role-preserving placeholder assignment
  const valueToPlaceholder = new Map<string, string>();
  const typeCounters = new Map<string, number>();
  const placeholderMap: Record<string, string> = {};
  const finalSpans: DetectedSpan[] = [];

  for (const span of accepted) {
    const key = `${span.placeholder_type}::${span.text}`;
    let placeholder = valueToPlaceholder.get(key);
    if (!placeholder) {
      const nextNum = (typeCounters.get(span.placeholder_type) || 0) + 1;
      typeCounters.set(span.placeholder_type, nextNum);
      placeholder = `{{${span.placeholder_type}_${nextNum}}}`;
      valueToPlaceholder.set(key, placeholder);
      placeholderMap[placeholder] = span.text;
    }
    finalSpans.push({
      ...span,
      placeholder,
    });
  }

  // Apply replacements from end to start
  let sanitizedText = cleanedText;
  for (let i = finalSpans.length - 1; i >= 0; i--) {
    const sp = finalSpans[i];
    sanitizedText =
      sanitizedText.slice(0, sp.start) + sp.placeholder + sanitizedText.slice(sp.end);
  }

  const hasTier3 =
    finalSpans.some((s) => s.category === 'SECRET_CRITICAL') || l2.output.contains_tier3_secret;
  const injectionDetected =
    strippedInjections.length > 0 || l2.output.prompt_injection_detected;

  return {
    sanitizedText,
    spans: finalSpans,
    placeholderMap,
    contains_tier3_secret: hasTier3,
    prompt_injection_detected: injectionDetected,
    strippedInjections,
    blocked: hasTier3,
    blockReason: hasTier3
      ? 'TIER_3 critical secret detected (API key, token, or credential). Hard rule prohibits egress even with redaction.'
      : undefined,
    layer2Mode: l2.mode,
    layer2Error: l2.error,
    latencyMs: Date.now() - startedAt,
    slmRawJson: l2.output,
  };
}

// Layer 3 Safe Local Re-Hydration: never re-hydrate inside URLs, code blocks, or executable attributes
export function safeLocalRehydrate(
  cloudResponse: string,
  placeholderMap: Record<string, string>
): {
  rehydratedResponse: string;
  unsafeRehydrationsBlocked: UnsafeRehydrationBlock[];
} {
  const unsafeRehydrationsBlocked: UnsafeRehydrationBlock[] = [];

  // Identify unsafe ranges: fenced code blocks, inline code, URLs, HTML event attributes
  const unsafeRanges: Array<{ start: number; end: number; context: UnsafeRehydrationBlock['context'] }> = [];

  const collectRanges = (re: RegExp, context: UnsafeRehydrationBlock['context']) => {
    let m: RegExpExecArray | null;
    while ((m = re.exec(cloudResponse)) !== null) {
      unsafeRanges.push({ start: m.index, end: m.index + m[0].length, context });
      if (m.index === re.lastIndex) re.lastIndex++;
    }
  };

  collectRanges(/```[\s\S]*?```/g, 'CODE_BLOCK');
  collectRanges(/`[^`\n]+`/g, 'CODE_BLOCK');
  collectRanges(/https?:\/\/[^\s)>\]]+/gi, 'URL');
  collectRanges(/\bon[a-z]+\s*=\s*["'][^"']*["']/gi, 'EXECUTABLE_ATTR');

  const placeholderRe = /\{\{[A-Z0-9_]+_\d+\}\}/g;
  let result = '';
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = placeholderRe.exec(cloudResponse)) !== null) {
    const token = match[0];
    const idx = match.index;
    result += cloudResponse.slice(lastIndex, idx);

    const unsafeHit = unsafeRanges.find((r) => idx >= r.start && idx < r.end);
    if (unsafeHit) {
      unsafeRehydrationsBlocked.push({
        placeholder: token,
        context: unsafeHit.context,
        snippet: cloudResponse.slice(
          Math.max(0, idx - 24),
          Math.min(cloudResponse.length, idx + token.length + 24)
        ),
      });
      // Keep placeholder un-hydrated inside unsafe context
      result += `[BLOCKED_UNSAFE_${unsafeHit.context}:${token}]`;
    } else if (Object.prototype.hasOwnProperty.call(placeholderMap, token)) {
      result += placeholderMap[token];
    } else {
      result += token;
    }

    lastIndex = idx + token.length;
  }

  result += cloudResponse.slice(lastIndex);

  return {
    rehydratedResponse: result,
    unsafeRehydrationsBlocked,
  };
}

export function sha256Hex(content: string): string {
  return crypto.createHash('sha256').update(content, 'utf8').digest('hex');
}

export function recordEgressLog(params: {
  destination: EgressAuditEntry['destination'];
  toolOrRoute: string;
  briefText: string;
  responseText: string;
  placeholderCount: number;
  highestTier: SensitivityTier;
  status: EgressAuditEntry['status'];
  latencyMs: number;
}): EgressAuditEntry {
  const entry: EgressAuditEntry = {
    id: `aud-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
    timestamp: new Date().toISOString(),
    destination: params.destination,
    toolOrRoute: params.toolOrRoute,
    briefSha256: sha256Hex(params.briefText),
    responseSha256: sha256Hex(params.responseText),
    placeholderCount: params.placeholderCount,
    highestTier: params.highestTier,
    status: params.status,
    latencyMs: params.latencyMs,
  };
  appendEgressAuditEntry(entry);
  return entry;
}
