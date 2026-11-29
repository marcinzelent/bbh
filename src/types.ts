export type SensitivityTier = 'TIER_0' | 'TIER_1' | 'TIER_2' | 'TIER_3';

export type DocType = 'email' | 'lease' | 'medical' | 'invoice' | 'note';

export type SpanCategory =
  | 'PERSON'
  | 'ORG'
  | 'ADDRESS'
  | 'FINANCIAL'
  | 'HEALTH'
  | 'ID_CODE'
  | 'SECRET_CRITICAL'
  | 'QUASI_ID';

export interface VaultChunk {
  id: string;
  docId: string;
  docTitle: string;
  docType: DocType;
  language: 'en' | 'de';
  tier: SensitivityTier;
  content: string;
  provenance: string;
  createdAt: string;
}

export interface FtsSearchHit {
  chunkId: string;
  docId: string;
  docTitle: string;
  docType: DocType;
  language: 'en' | 'de';
  tier: SensitivityTier;
  score: number;
  matchedTerms: string[];
  provenance: string;
}

export interface PersonalDictEntry {
  id: string;
  term: string;
  category: SpanCategory;
  placeholderType: string;
}

export interface DetectedSpan {
  text: string;
  category: SpanCategory;
  placeholder_type: string;
  source: 'L1' | 'L2';
  ruleName: string;
  start: number;
  end: number;
  placeholder: string;
}

export interface StrippedInjection {
  pattern: string;
  matchedText: string;
}

export interface GuardianResult {
  sanitizedText: string;
  spans: DetectedSpan[];
  placeholderMap: Record<string, string>;
  contains_tier3_secret: boolean;
  prompt_injection_detected: boolean;
  strippedInjections: StrippedInjection[];
  blocked: boolean;
  blockReason?: string;
  layer2Mode: 'gemini_student_sim' | 'ollama_qwen3_0.6b' | 'l1_only_fallback';
  layer2Error?: string;
  latencyMs: number;
  slmRawJson: {
    spans: Array<{
      text: string;
      category: SpanCategory;
      placeholder_type: string;
    }>;
    contains_tier3_secret: boolean;
    prompt_injection_detected: boolean;
  };
}

export interface EgressAuditEntry {
  id: string;
  timestamp: string;
  destination: 'FRONTIER_CLOUD' | 'UA_MCP';
  toolOrRoute: string;
  briefSha256: string;
  responseSha256: string;
  placeholderCount: number;
  highestTier: SensitivityTier;
  status: 'CLEARED' | 'BLOCKED_TIER3' | 'SANITIZED_INJECTION';
  latencyMs: number;
}

export interface UnsafeRehydrationBlock {
  placeholder: string;
  context: 'URL' | 'CODE_BLOCK' | 'EXECUTABLE_ATTR';
  snippet: string;
}

export interface PipelineRunResult {
  runId: string;
  query: string;
  timestamp: string;
  searchHits: FtsSearchHit[];
  chunksRead: VaultChunk[];
  rawCombinedText: string;
  guardian: GuardianResult;
  sanitizedBrief: string;
  cloudResponse: string | null;
  rehydratedResponse: string | null;
  unsafeRehydrationsBlocked: UnsafeRehydrationBlock[];
  auditEntries: EgressAuditEntry[];
  blocked: boolean;
  blockReason?: string;
  cloudModel?: string;
  cloudError?: string;
}

export interface SyntheticChunkResult {
  language: 'en' | 'de';
  docType: DocType;
  text: string;
  expectedJson: {
    spans: Array<{
      text: string;
      category: SpanCategory;
      placeholder_type: string;
    }>;
    contains_tier3_secret: boolean;
    prompt_injection_detected: boolean;
  };
}
