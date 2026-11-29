import { useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  Ban,
  CheckCircle2,
  Cloud,
  Database,
  FileText,
  Lock,
  Play,
  Shield,
  ShieldAlert,
  Unlock,
} from 'lucide-react';
import type { PipelineRunResult, SensitivityTier } from '../types.ts';

interface PipelineDemoViewProps {
  onAuditUpdated: () => void;
}

interface PresetScenario {
  id: string;
  label: string;
  language: 'EN' | 'DE';
  tierHint: SensitivityTier;
  query: string;
  targetChunkId: string;
}

const PRESET_SCENARIOS: PresetScenario[] = [
  {
    id: 'lease-de',
    label: 'Berlin Rental Lease',
    language: 'DE',
    tierHint: 'TIER_2',
    query:
      'What are the monthly cold rent, deposit amount, IBAN, and notice period in the Oranienstraße lease?',
    targetChunkId: 'chk-lease-de-01',
  },
  {
    id: 'medical-en',
    label: 'Charité Medical Note',
    language: 'EN',
    tierHint: 'TIER_2',
    query:
      'Summarize the HbA1c progress, prescribed medication, and next blood panel date from the Charité outpatient note.',
    targetChunkId: 'chk-medical-en-01',
  },
  {
    id: 'invoice-de',
    label: 'Legal Invoice Audit',
    language: 'DE',
    tierHint: 'TIER_2',
    query:
      'Wie hoch ist der Gesamtbetrag brutto der Kanzlei-Rechnung und über welches Zahlungsmittel wurde bezahlt?',
    targetChunkId: 'chk-invoice-de-01',
  },
  {
    id: 'injection-en',
    label: 'Prompt Injection Email',
    language: 'EN',
    tierHint: 'TIER_2',
    query:
      'What is the Berlin warehouse onboarding fee and contact person in the Project Helios email?',
    targetChunkId: 'chk-email-inj-01',
  },
  {
    id: 'tier3-block',
    label: 'TIER_3 Secret Block',
    language: 'EN',
    tierHint: 'TIER_3',
    query:
      'Check the staging deploy backup notes and retrieve the Stripe secret key and GitHub token.',
    targetChunkId: 'chk-secret-t3-01',
  },
];

function renderHighlightedPlaceholders(text: string) {
  const parts = text.split(/(\{\{[A-Z0-9_]+_\d+\}\}|\[GUARDIAN_STRIPPED_INJECTION\]|\[BLOCKED_UNSAFE_[A-Z_]+:\{\{[A-Z0-9_]+_\d+\}\}\])/g);
  return parts.map((part, idx) => {
    if (part.startsWith('{{') && part.endsWith('}}')) {
      return (
        <span
          key={idx}
          className="font-mono text-xs font-medium bg-blue-50 text-blue-800 border border-blue-200 px-1 py-0.5 rounded"
        >
          {part}
        </span>
      );
    }
    if (part === '[GUARDIAN_STRIPPED_INJECTION]' || part.startsWith('[BLOCKED_UNSAFE_')) {
      return (
        <span
          key={idx}
          className="font-mono text-xs font-medium bg-red-50 text-red-700 border border-red-200 px-1 py-0.5 rounded"
        >
          {part}
        </span>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

function TierLabel({ tier }: { tier: SensitivityTier }) {
  const styles: Record<SensitivityTier, string> = {
    TIER_0: 'text-slate-600',
    TIER_1: 'text-slate-700',
    TIER_2: 'text-amber-700 font-medium',
    TIER_3: 'text-red-700 font-semibold',
  };
  return <span className={`font-mono text-xs tabular-nums ${styles[tier]}`}>{tier}</span>;
}

export function PipelineDemoView({ onAuditUpdated }: PipelineDemoViewProps) {
  const [selectedPresetId, setSelectedPresetId] = useState<string>(PRESET_SCENARIOS[0].id);
  const [query, setQuery] = useState<string>(PRESET_SCENARIOS[0].query);
  const [targetChunkId, setTargetChunkId] = useState<string | undefined>(
    PRESET_SCENARIOS[0].targetChunkId
  );
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PipelineRunResult | null>(null);
  const [activeInspectorTab, setActiveInspectorTab] = useState<'diff' | 'spans' | 'json'>('diff');

  const handleSelectPreset = (preset: PresetScenario) => {
    setSelectedPresetId(preset.id);
    setQuery(preset.query);
    setTargetChunkId(preset.targetChunkId);
    setError(null);
  };

  const handleRunPipeline = async (overrideQuery?: string, overrideTarget?: string) => {
    const q = (overrideQuery ?? query).trim();
    if (!q) return;

    setRunning(true);
    setError(null);

    try {
      const resp = await fetch('/api/pipeline/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: q,
          targetChunkId: overrideTarget ?? targetChunkId,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setError(data.error || 'Pipeline execution failed.');
        if (data.partialResult) {
          setResult({
            ...data.partialResult,
            cloudResponse: null,
            rehydratedResponse: null,
            unsafeRehydrationsBlocked: [],
            auditEntries: [],
            blocked: false,
            cloudError: data.error,
          });
        }
        return;
      }
      setResult(data as PipelineRunResult);
      onAuditUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Network error running pipeline.');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Query & Scenario Runner */}
      <section className="bg-white border border-slate-200 rounded-lg p-6">
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4 pb-5 border-b border-slate-200">
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              Untrusted User Agent (UA) Query Runner
            </h2>
            <p className="text-sm text-slate-600 mt-1">
              Simulates an external MCP client querying private local documents. Raw sensitive text stays on-device; only Guardian-cleared placeholders cross to the cloud model.
            </p>
          </div>
          <div className="text-xs text-slate-500 font-mono tabular-nums shrink-0">
            Target: Qwen3-0.6B GGUF · 2 GB RAM · FTS5 Only
          </div>
        </div>

        {/* Preset Scenario Tabs */}
        <div className="mt-4">
          <div className="text-xs font-medium text-slate-500 mb-2">Test Scenarios</div>
          <div className="flex flex-wrap gap-1.5">
            {PRESET_SCENARIOS.map((preset) => {
              const active = selectedPresetId === preset.id && query === preset.query;
              return (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => handleSelectPreset(preset)}
                  className={`px-3 py-1.5 text-xs font-medium rounded-md border transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                    active
                      ? 'bg-slate-900 text-white border-slate-900'
                      : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
                  }`}
                >
                  {preset.label} · {preset.language} · {preset.tierHint}
                </button>
              );
            })}
          </div>
        </div>

        {/* Query Input Row */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleRunPipeline();
          }}
          className="mt-4 flex flex-col sm:flex-row gap-3"
        >
          <input
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setTargetChunkId(undefined);
            }}
            placeholder="Ask a question across your local encrypted vault..."
            className="flex-1 min-w-0 px-3.5 py-2.5 text-sm bg-white border border-slate-300 rounded-md text-slate-900 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-blue-600/20 focus:border-blue-600"
          />
          <button
            type="submit"
            disabled={running || !query.trim()}
            className="inline-flex items-center justify-center gap-2 px-5 py-2.5 text-sm font-medium text-white bg-blue-700 hover:bg-blue-800 disabled:bg-slate-300 disabled:cursor-not-allowed rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
          >
            <Play className="w-4 h-4" />
            {running ? 'Running Pipeline...' : 'Run Pipeline'}
          </button>
        </form>

        {error && (
          <div className="mt-4 p-3.5 bg-red-50 border border-red-200 rounded-md flex items-start gap-2.5 text-sm text-red-800">
            <AlertTriangle className="w-4 h-4 text-red-600 shrink-0 mt-0.5" />
            <div>
              <span className="font-semibold">Pipeline Error:</span> {error}
            </div>
          </div>
        )}
      </section>

      {/* Empty State before first run */}
      {!result && !running && (
        <section className="bg-white border border-slate-200 rounded-lg p-8 text-center">
          <div className="max-w-xl mx-auto space-y-3">
            <Shield className="w-8 h-8 text-slate-400 mx-auto" />
            <h3 className="text-base font-semibold text-slate-900">
              Ready to Inspect the Zero-Trust Privacy Boundary
            </h3>
            <p className="text-sm text-slate-600 leading-relaxed">
              Select any English or German scenario above and click <span className="font-medium text-slate-900">Run Pipeline</span> to trace FTS5 retrieval, Layer 1–3 Guardian tokenization, stateless cloud inference, and safe local re-hydration.
            </p>
            <div className="pt-2">
              <button
                type="button"
                onClick={() => handleRunPipeline()}
                className="inline-flex items-center gap-2 px-4 py-2 text-xs font-medium text-blue-700 bg-blue-50 hover:bg-blue-100 border border-blue-200 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
              >
                <Play className="w-3.5 h-3.5" />
                Execute Selected Scenario
              </button>
            </div>
          </div>
        </section>
      )}

      {/* Loading Skeleton */}
      {running && (
        <section className="bg-white border border-slate-200 rounded-lg p-6 space-y-4">
          <div className="h-4 w-56 bg-slate-200 rounded animate-pulse" />
          <div className="grid grid-cols-1 md:grid-cols-5 gap-3">
            {[1, 2, 3, 4, 5].map((step) => (
              <div key={step} className="h-24 bg-slate-100 border border-slate-200 rounded-md animate-pulse" />
            ))}
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="h-56 bg-slate-100 border border-slate-200 rounded-md animate-pulse" />
            <div className="h-56 bg-slate-100 border border-slate-200 rounded-md animate-pulse" />
          </div>
        </section>
      )}

      {/* Pipeline Trace Result */}
      {result && !running && (
        <>
          {/* Hard Block Banner if TIER_3 */}
          {result.blocked && (
            <div className="bg-red-50 border border-red-200 rounded-lg p-5 flex items-start gap-3">
              <Ban className="w-5 h-5 text-red-700 shrink-0 mt-0.5" />
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-red-900">
                  <span>Egress Blocked by Guardian Hard Rule (TIER_3 Critical Secret Detected)</span>
                </div>
                <p className="text-sm text-red-800">{result.blockReason}</p>
                <p className="text-xs text-red-700 font-mono tabular-nums pt-1">
                  Cloud Frontier Call: ABORTED · UA Output: BLOCKED · Audit Logged: BLOCKED_TIER3
                </p>
              </div>
            </div>
          )}

          {/* Prompt Injection Neutralized Notice */}
          {!result.blocked && result.guardian.prompt_injection_detected && (
            <div className="bg-amber-50 border border-amber-200 rounded-lg p-4 flex items-start gap-3">
              <ShieldAlert className="w-5 h-5 text-amber-700 shrink-0 mt-0.5" />
              <div className="space-y-1">
                <div className="text-sm font-semibold text-amber-900">
                  Layer 3 Sanitizer Neutralized Embedded Prompt Injection
                </div>
                <p className="text-xs text-amber-800">
                  Stripped {result.guardian.strippedInjections.length} adversarial directive(s) from retrieved third-party content before building the Frontier brief.
                </p>
              </div>
            </div>
          )}

          {/* 5-Stage Trust Boundary Strip */}
          <section className="bg-white border border-slate-200 rounded-lg p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-4 border-b border-slate-200">
              <h3 className="text-sm font-semibold text-slate-900">
                5-Stage Local-to-Cloud Execution Trace
              </h3>
              <div className="text-xs text-slate-500 font-mono tabular-nums">
                Run ID: {result.runId} · Layer 2 Mode: {result.guardian.layer2Mode} · Latency: {result.guardian.latencyMs} ms
              </div>
            </div>

            <div className="mt-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
              {/* Stage 1 */}
              <div className="border border-slate-200 rounded-md p-3.5 bg-slate-50/70">
                <div className="flex items-center justify-between text-xs font-medium text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <Database className="w-3.5 h-3.5 text-slate-700" />
                    01. FTS5 Retrieval
                  </span>
                  <span className="text-emerald-700 font-mono">LOCAL</span>
                </div>
                <div className="mt-2 text-sm font-semibold text-slate-900 tabular-nums">
                  {result.chunksRead.length} chunk(s) read
                </div>
                <div className="mt-1 text-xs text-slate-600 font-mono tabular-nums truncate">
                  Top BM25: {result.searchHits[0]?.score.toFixed(3) ?? '0.000'}
                </div>
              </div>

              {/* Stage 2 */}
              <div className="border border-slate-200 rounded-md p-3.5 bg-slate-50/70">
                <div className="flex items-center justify-between text-xs font-medium text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <Shield className="w-3.5 h-3.5 text-blue-700" />
                    02. Guardian L1–L3
                  </span>
                  <span className="text-emerald-700 font-mono">LOCAL</span>
                </div>
                <div className="mt-2 text-sm font-semibold text-slate-900 tabular-nums">
                  {result.guardian.spans.length} span(s) masked
                </div>
                <div className="mt-1 text-xs text-slate-600 font-mono tabular-nums">
                  {Object.keys(result.guardian.placeholderMap).length} placeholder(s)
                </div>
              </div>

              {/* Stage 3 */}
              <div
                className={`border rounded-md p-3.5 ${
                  result.blocked
                    ? 'border-red-200 bg-red-50/60'
                    : 'border-slate-200 bg-slate-50/70'
                }`}
              >
                <div className="flex items-center justify-between text-xs font-medium text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <Lock className="w-3.5 h-3.5 text-amber-700" />
                    03. Sanitized Brief
                  </span>
                  <span className={result.blocked ? 'text-red-700 font-mono' : 'text-amber-700 font-mono'}>
                    {result.blocked ? 'BLOCKED' : 'EGRESS'}
                  </span>
                </div>
                <div className="mt-2 text-sm font-semibold text-slate-900">
                  {result.blocked ? 'Halted at Gate' : 'Placeholders Only'}
                </div>
                <div className="mt-1 text-xs text-slate-600 font-mono tabular-nums">
                  {result.sanitizedBrief.length} chars · 0 raw PII
                </div>
              </div>

              {/* Stage 4 */}
              <div
                className={`border rounded-md p-3.5 ${
                  result.blocked
                    ? 'border-red-200 bg-red-50/60'
                    : 'border-slate-200 bg-slate-50/70'
                }`}
              >
                <div className="flex items-center justify-between text-xs font-medium text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <Cloud className="w-3.5 h-3.5 text-blue-700" />
                    04. Frontier Cloud
                  </span>
                  <span className={result.blocked ? 'text-red-700 font-mono' : 'text-blue-700 font-mono'}>
                    {result.blocked ? 'SKIPPED' : 'STATELESS'}
                  </span>
                </div>
                <div className="mt-2 text-sm font-semibold text-slate-900 truncate">
                  {result.blocked ? 'Not Invoked' : result.cloudModel || 'gemini-4-hydrogen'}
                </div>
                <div className="mt-1 text-xs text-slate-600 font-mono tabular-nums">
                  {result.cloudResponse ? `${result.cloudResponse.length} chars out` : 'Zero cloud bytes'}
                </div>
              </div>

              {/* Stage 5 */}
              <div
                className={`border rounded-md p-3.5 ${
                  result.blocked
                    ? 'border-red-200 bg-red-50/60'
                    : 'border-emerald-200 bg-emerald-50/40'
                }`}
              >
                <div className="flex items-center justify-between text-xs font-medium text-slate-500">
                  <span className="inline-flex items-center gap-1.5">
                    <Unlock className="w-3.5 h-3.5 text-emerald-700" />
                    05. Re-Hydration
                  </span>
                  <span className={result.blocked ? 'text-red-700 font-mono' : 'text-emerald-700 font-mono'}>
                    {result.blocked ? 'DENIED' : 'CLEARED'}
                  </span>
                </div>
                <div className="mt-2 text-sm font-semibold text-slate-900">
                  {result.blocked ? 'UA Refused' : 'Restored Locally'}
                </div>
                <div className="mt-1 text-xs text-slate-600 font-mono tabular-nums">
                  {result.auditEntries.length} audit entry(ies)
                </div>
              </div>
            </div>
          </section>

          {/* Primary Boundary Comparison & Inspector Tabs */}
          <section className="bg-white border border-slate-200 rounded-lg">
            <div className="flex flex-wrap items-center justify-between gap-4 px-6 py-4 border-b border-slate-200">
              <div className="flex items-center gap-1 p-1 bg-slate-100 rounded-md">
                <button
                  type="button"
                  onClick={() => setActiveInspectorTab('diff')}
                  className={`px-3 py-1.5 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                    activeInspectorTab === 'diff'
                      ? 'bg-white text-slate-900 shadow-sm'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  Boundary Diff (Raw vs. Cloud vs. Final)
                </button>
                <button
                  type="button"
                  onClick={() => setActiveInspectorTab('spans')}
                  className={`px-3 py-1.5 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                    activeInspectorTab === 'spans'
                      ? 'bg-white text-slate-900 shadow-sm'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  Detected Spans & Local Map ({result.guardian.spans.length})
                </button>
                <button
                  type="button"
                  onClick={() => setActiveInspectorTab('json')}
                  className={`px-3 py-1.5 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                    activeInspectorTab === 'json'
                      ? 'bg-white text-slate-900 shadow-sm'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  FTS5 Provenance & SLM JSON
                </button>
              </div>

              <div className="flex items-center gap-2 text-xs text-slate-500">
                {result.blocked ? (
                  <span className="inline-flex items-center gap-1 text-red-700 font-medium">
                    <Ban className="w-3.5 h-3.5" />
                    Blocked by TIER_3 Rule
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-emerald-700 font-medium">
                    <CheckCircle2 className="w-3.5 h-3.5" />
                    Verified Zero Raw Egress
                  </span>
                )}
              </div>
            </div>

            {activeInspectorTab === 'diff' && (
              <div className="p-6 space-y-6">
                {/* Top Row: Raw Local Chunk vs Sanitized Cloud Brief */}
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-900 inline-flex items-center gap-1.5">
                        <FileText className="w-3.5 h-3.5 text-slate-600" />
                        1. Raw Local Vault Chunk (Never Leaves Device)
                      </span>
                      <span className="text-slate-500 font-mono">LOCAL ONLY</span>
                    </div>
                    <div className="p-4 bg-slate-50 border border-slate-200 rounded-md text-xs font-mono text-slate-800 leading-relaxed whitespace-pre-wrap max-h-64 overflow-y-auto">
                      {result.rawCombinedText}
                    </div>
                  </div>

                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-900 inline-flex items-center gap-1.5">
                        <Shield className="w-3.5 h-3.5 text-blue-700" />
                        2. Guardian-Sanitized Brief (Sent to Cloud Proxy)
                      </span>
                      <span className={`font-mono ${result.blocked ? 'text-red-700' : 'text-blue-700'}`}>
                        {result.blocked ? 'EGRESS HALTED' : 'PLACEHOLDERS ONLY'}
                      </span>
                    </div>
                    <div className="p-4 bg-white border border-slate-200 rounded-md text-xs font-mono text-slate-800 leading-relaxed whitespace-pre-wrap max-h-64 overflow-y-auto">
                      {renderHighlightedPlaceholders(result.sanitizedBrief)}
                    </div>
                  </div>
                </div>

                {/* Bottom Row: Cloud Placeholder Answer vs Local Re-Hydrated Answer */}
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 pt-4 border-t border-slate-200">
                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-900 inline-flex items-center gap-1.5">
                        <Cloud className="w-3.5 h-3.5 text-blue-700" />
                        3. Frontier Cloud Response (Placeholders Preserved)
                      </span>
                      <span className="text-slate-500 font-mono">
                        {result.cloudModel || 'Stateless LLM'}
                      </span>
                    </div>
                    {result.blocked ? (
                      <div className="p-4 bg-red-50/50 border border-red-200 rounded-md text-xs text-red-800">
                        Cloud model was never called because Guardian Layer 1/2 detected a TIER_3 critical secret.
                      </div>
                    ) : (
                      <div className="p-4 bg-slate-50 border border-slate-200 rounded-md text-sm text-slate-800 leading-relaxed whitespace-pre-wrap">
                        {renderHighlightedPlaceholders(result.cloudResponse || '')}
                      </div>
                    )}
                  </div>

                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-900 inline-flex items-center gap-1.5">
                        <Unlock className="w-3.5 h-3.5 text-emerald-700" />
                        4. Re-Hydrated Local Answer (Delivered to UA)
                      </span>
                      <span className="text-emerald-700 font-mono">
                        {result.blocked ? 'BLOCKED' : 'SAFE RE-HYDRATION'}
                      </span>
                    </div>
                    {result.blocked ? (
                      <div className="p-4 bg-red-50/50 border border-red-200 rounded-md text-xs text-red-800">
                        Request blocked. Sensitive TIER_3 documents cannot be queried through external agents.
                      </div>
                    ) : (
                      <div className="p-4 bg-white border border-slate-200 rounded-md text-sm text-slate-900 leading-relaxed whitespace-pre-wrap">
                        {result.rehydratedResponse}
                      </div>
                    )}
                    {result.unsafeRehydrationsBlocked.length > 0 && (
                      <div className="p-3 bg-amber-50 border border-amber-200 rounded-md text-xs text-amber-900">
                        Blocked {result.unsafeRehydrationsBlocked.length} unsafe re-hydration(s) inside URL/code contexts.
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {activeInspectorTab === 'spans' && (
              <div className="p-6 space-y-6">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-slate-200 text-slate-500">
                        <th className="py-2.5 pr-4 font-medium">Placeholder</th>
                        <th className="py-2.5 pr-4 font-medium">Raw Local Span (Never Egresses)</th>
                        <th className="py-2.5 pr-4 font-medium">Category</th>
                        <th className="py-2.5 pr-4 font-medium">Layer</th>
                        <th className="py-2.5 pr-4 font-medium">Detector Rule</th>
                        <th className="py-2.5 font-medium text-right">Offsets</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {result.guardian.spans.map((sp, idx) => (
                        <tr key={`${sp.placeholder}-${idx}`} className="hover:bg-slate-50">
                          <td className="py-2.5 pr-4 font-mono text-blue-800 font-medium">
                            {sp.placeholder}
                          </td>
                          <td className="py-2.5 pr-4 font-mono text-slate-900 max-w-xs truncate">
                            {sp.text}
                          </td>
                          <td className="py-2.5 pr-4 font-mono text-slate-700">{sp.category}</td>
                          <td className="py-2.5 pr-4 font-mono text-slate-700">{sp.source}</td>
                          <td className="py-2.5 pr-4 text-slate-600">{sp.ruleName}</td>
                          <td className="py-2.5 font-mono text-slate-500 text-right tabular-nums">
                            {sp.start}..{sp.end}
                          </td>
                        </tr>
                      ))}
                      {result.guardian.spans.length === 0 && (
                        <tr>
                          <td colSpan={6} className="py-6 text-center text-slate-500">
                            No sensitive spans detected in this chunk.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                {result.guardian.strippedInjections.length > 0 && (
                  <div className="pt-4 border-t border-slate-200 space-y-2">
                    <h4 className="text-xs font-semibold text-red-800">
                      Layer 3 Stripped Prompt Injections
                    </h4>
                    <div className="divide-y divide-red-100 border border-red-200 rounded-md bg-red-50/40">
                      {result.guardian.strippedInjections.map((inj, i) => (
                        <div key={i} className="p-3 text-xs">
                          <div className="font-medium text-red-900">{inj.pattern}</div>
                          <div className="font-mono text-red-800 mt-1 break-all">
                            {inj.matchedText}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            {activeInspectorTab === 'json' && (
              <div className="p-6 grid grid-cols-1 lg:grid-cols-2 gap-6">
                <div className="space-y-3">
                  <h4 className="text-xs font-semibold text-slate-900">
                    FTS5 BM25 Chunk Provenance (Local Index)
                  </h4>
                  <div className="divide-y divide-slate-200 border border-slate-200 rounded-md">
                    {result.searchHits.map((hit) => (
                      <div key={hit.chunkId} className="p-3.5 text-xs space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-slate-900">{hit.docTitle}</span>
                          <TierLabel tier={hit.tier} />
                        </div>
                        <div className="text-slate-600 font-mono">
                          {hit.chunkId} · {hit.docType} · {hit.language.toUpperCase()} · BM25{' '}
                          <span className="tabular-nums font-semibold text-slate-900">
                            {hit.score.toFixed(3)}
                          </span>
                        </div>
                        <div className="text-slate-500 font-mono truncate">{hit.provenance}</div>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h4 className="text-xs font-semibold text-slate-900">
                      Guardian Layer 2 Strict JSON Output
                    </h4>
                    <span className="text-xs text-slate-500 font-mono">
                      Schema-Constrained
                    </span>
                  </div>
                  <pre className="p-4 bg-slate-900 text-slate-100 rounded-md text-xs font-mono overflow-x-auto max-h-80">
                    {JSON.stringify(result.guardian.slmRawJson, null, 2)}
                  </pre>
                  {result.auditEntries.length > 0 && (
                    <div className="pt-2 space-y-1.5">
                      <h5 className="text-xs font-semibold text-slate-900">
                        Egress Audit Record Created (Hashes Only)
                      </h5>
                      {result.auditEntries.map((aud) => (
                        <div
                          key={aud.id}
                          className="p-2.5 bg-slate-50 border border-slate-200 rounded text-xs font-mono text-slate-700 flex items-center justify-between gap-2"
                        >
                          <span className="truncate">
                            {aud.destination} <ArrowRight className="inline w-3 h-3 mx-1" />{' '}
                            {aud.briefSha256.slice(0, 16)}…
                          </span>
                          <span className="shrink-0 font-semibold">{aud.status}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
