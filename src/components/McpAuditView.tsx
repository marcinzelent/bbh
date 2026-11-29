import { useEffect, useState } from 'react';
import { Ban, CheckCircle2, Play, ShieldAlert, Terminal } from 'lucide-react';
import type { EgressAuditEntry } from '../types.ts';

interface McpAuditViewProps {
  auditRefreshKey: number;
}

type McpToolName =
  | 'vault_search_index'
  | 'vault_read_chunks'
  | 'guardian_tokenize'
  | 'guardian_log_egress';

const TOOL_DEFAULTS: Record<McpToolName, { desc: string; payload: string }> = {
  vault_search_index: {
    desc: 'Search local FTS5 index; returns chunk IDs, sensitivity tiers, and BM25 scores without raw text.',
    payload: JSON.stringify({ query: 'IBAN Oranienstraße', limit: 3 }, null, 2),
  },
  vault_read_chunks: {
    desc: 'Read specific chunks through the MCP middleman; every chunk is Guardian-cleared before returning to UA.',
    payload: JSON.stringify({ chunkIds: ['chk-lease-de-01', 'chk-secret-t3-01'] }, null, 2),
  },
  guardian_tokenize: {
    desc: 'Run Guardian Layers 1–3 on text; returns sanitized text while keeping placeholderMap strictly local.',
    payload: JSON.stringify(
      {
        text: 'Mieter Lukas Weber zahlt auf IBAN DE89370400440532013000.',
        exposeLocalMap: false,
      },
      null,
      2
    ),
  },
  guardian_log_egress: {
    desc: 'Append SHA-256 egress metadata record locally (never logs raw text).',
    payload: JSON.stringify(
      {
        destination: 'UA_MCP',
        toolOrRoute: 'manual_mcp_test',
        briefText: 'Sanitized brief with {{PERSON_1}}',
        responseText: 'Cleared response',
        placeholderCount: 1,
        highestTier: 'TIER_2',
        status: 'CLEARED',
      },
      null,
      2
    ),
  },
};

export function McpAuditView({ auditRefreshKey }: McpAuditViewProps) {
  const [selectedTool, setSelectedTool] = useState<McpToolName>('vault_read_chunks');
  const [payloadText, setPayloadText] = useState(TOOL_DEFAULTS.vault_read_chunks.payload);
  const [toolOutput, setToolOutput] = useState<string>('');
  const [runningTool, setRunningTool] = useState(false);

  const [auditEntries, setAuditEntries] = useState<EgressAuditEntry[]>([]);
  const [statusFilter, setStatusFilter] = useState<'ALL' | EgressAuditEntry['status']>('ALL');
  const [loadingAudit, setLoadingAudit] = useState(true);

  const fetchAudit = async () => {
    setLoadingAudit(true);
    try {
      const resp = await fetch('/api/audit/egress');
      const data = await resp.json();
      setAuditEntries(data.entries || []);
    } finally {
      setLoadingAudit(false);
    }
  };

  useEffect(() => {
    fetchAudit();
  }, [auditRefreshKey]);

  const handleSelectTool = (tool: McpToolName) => {
    setSelectedTool(tool);
    setPayloadText(TOOL_DEFAULTS[tool].payload);
    setToolOutput('');
  };

  const handleInvokeTool = async () => {
    setRunningTool(true);
    try {
      const parsed = JSON.parse(payloadText);
      const resp = await fetch(`/api/mcp/${selectedTool}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(parsed),
      });
      const data = await resp.json();
      setToolOutput(JSON.stringify(data, null, 2));
      await fetchAudit();
    } catch (err) {
      setToolOutput(
        JSON.stringify(
          { error: err instanceof Error ? err.message : 'Invalid JSON payload' },
          null,
          2
        )
      );
    } finally {
      setRunningTool(false);
    }
  };

  const filteredAudit = auditEntries.filter((e) =>
    statusFilter === 'ALL' ? true : e.status === statusFilter
  );

  return (
    <div className="space-y-6">
      {/* MCP Tool Contract Inspector */}
      <section className="bg-white border border-slate-200 rounded-lg p-6 space-y-4">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-slate-200">
          <div className="flex items-start gap-2.5">
            <Terminal className="w-4 h-4 text-slate-700 mt-0.5" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                MCP Middleman Tool Contract Inspector
              </h2>
              <p className="text-sm text-slate-600 mt-0.5">
                Invoke the four task-scoped MCP tools directly. Every response to an external User Agent is Guardian-cleared and stripped of local placeholder maps.
              </p>
            </div>
          </div>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {(Object.keys(TOOL_DEFAULTS) as McpToolName[]).map((tool) => (
            <button
              key={tool}
              type="button"
              onClick={() => handleSelectTool(tool)}
              className={`px-3 py-1.5 text-xs font-mono font-medium rounded-md border transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                selectedTool === tool
                  ? 'bg-slate-900 text-white border-slate-900'
                  : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
              }`}
            >
              {tool}
            </button>
          ))}
        </div>

        <p className="text-xs text-slate-600">{TOOL_DEFAULTS[selectedTool].desc}</p>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-700">MCP JSON Request</span>
              <button
                type="button"
                disabled={runningTool}
                onClick={handleInvokeTool}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium text-white bg-blue-700 hover:bg-blue-800 rounded-md cursor-pointer"
              >
                <Play className="w-3 h-3" />
                {runningTool ? 'Calling...' : `Invoke ${selectedTool}`}
              </button>
            </div>
            <textarea
              rows={8}
              value={payloadText}
              onChange={(e) => setPayloadText(e.target.value)}
              className="w-full p-3.5 text-xs font-mono bg-white border border-slate-300 rounded-md text-slate-900"
            />
          </div>

          <div className="space-y-2">
            <div className="text-xs font-semibold text-slate-700">
              MCP Middleman Response (UA View)
            </div>
            <pre className="p-3.5 bg-slate-900 text-slate-100 rounded-md text-xs font-mono overflow-x-auto h-[186px]">
              {toolOutput || '// Click Invoke to inspect Guardian-enforced MCP tool output'}
            </pre>
          </div>
        </div>
      </section>

      {/* Append-Only Egress Audit Ledger (SHA-256 Hashes Only) */}
      <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-900">
              Local Egress Audit Ledger (SHA-256 Hashes & Metadata Only)
            </h3>
            <p className="text-xs text-slate-500 mt-0.5">
              Hard rule: every cloud and MCP egress is hashed and logged locally without storing raw text.
            </p>
          </div>
          <div className="flex items-center gap-1 p-1 bg-slate-100 rounded-md self-start">
            {(['ALL', 'CLEARED', 'SANITIZED_INJECTION', 'BLOCKED_TIER3'] as const).map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`px-2.5 py-1 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                  statusFilter === st
                    ? 'bg-white text-slate-900 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {st === 'ALL' ? 'All' : st}
              </button>
            ))}
          </div>
        </div>

        {loadingAudit ? (
          <div className="p-6 space-y-2">
            {[1, 2, 3].map((n) => (
              <div key={n} className="h-9 bg-slate-100 rounded animate-pulse" />
            ))}
          </div>
        ) : filteredAudit.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            No egress audit entries match the selected filter.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-slate-500">
                  <th className="py-2.5 px-4 font-medium">Timestamp</th>
                  <th className="py-2.5 px-3 font-medium">Destination</th>
                  <th className="py-2.5 px-3 font-medium">Route / Tool</th>
                  <th className="py-2.5 px-3 font-medium">Brief SHA-256</th>
                  <th className="py-2.5 px-3 font-medium text-right">Placeholders</th>
                  <th className="py-2.5 px-3 font-medium">Tier</th>
                  <th className="py-2.5 px-4 font-medium">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredAudit.map((entry) => (
                  <tr key={entry.id} className="hover:bg-slate-50">
                    <td className="py-2.5 px-4 font-mono tabular-nums text-slate-600 whitespace-nowrap">
                      {new Date(entry.timestamp).toLocaleString()}
                    </td>
                    <td className="py-2.5 px-3 font-mono text-slate-900 whitespace-nowrap">
                      {entry.destination}
                    </td>
                    <td className="py-2.5 px-3 font-mono text-slate-700 max-w-[220px] truncate">
                      {entry.toolOrRoute}
                    </td>
                    <td className="py-2.5 px-3 font-mono tabular-nums text-slate-600">
                      {entry.briefSha256.slice(0, 14)}…
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-800">
                      {entry.placeholderCount}
                    </td>
                    <td className="py-2.5 px-3 font-mono text-slate-700">{entry.highestTier}</td>
                    <td className="py-2.5 px-4 whitespace-nowrap">
                      {entry.status === 'CLEARED' && (
                        <span className="inline-flex items-center gap-1 text-emerald-700 font-mono font-medium">
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          CLEARED
                        </span>
                      )}
                      {entry.status === 'SANITIZED_INJECTION' && (
                        <span className="inline-flex items-center gap-1 text-amber-700 font-mono font-medium">
                          <ShieldAlert className="w-3.5 h-3.5" />
                          SANITIZED_INJECTION
                        </span>
                      )}
                      {entry.status === 'BLOCKED_TIER3' && (
                        <span className="inline-flex items-center gap-1 text-red-700 font-mono font-semibold">
                          <Ban className="w-3.5 h-3.5" />
                          BLOCKED_TIER3
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
