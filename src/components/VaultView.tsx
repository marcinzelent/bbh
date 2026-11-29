import { useEffect, useState } from 'react';
import { BookOpen, Plus, RotateCcw, Search, Trash2 } from 'lucide-react';
import type {
  DocType,
  FtsSearchHit,
  PersonalDictEntry,
  SensitivityTier,
  SpanCategory,
  VaultChunk,
} from '../types.ts';

interface VaultViewProps {
  onVaultChanged?: () => void;
}

export function VaultView({ onVaultChanged }: VaultViewProps) {
  const [chunks, setChunks] = useState<VaultChunk[]>([]);
  const [hits, setHits] = useState<FtsSearchHit[]>([]);
  const [dictionary, setDictionary] = useState<PersonalDictEntry[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [tierFilter, setTierFilter] = useState<SensitivityTier | 'ALL'>('ALL');
  const [loading, setLoading] = useState(true);
  const [selectedChunkId, setSelectedChunkId] = useState<string | null>(null);

  // Add chunk form
  const [showAddChunk, setShowAddChunk] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newType, setNewType] = useState<DocType>('note');
  const [newLang, setNewLang] = useState<'en' | 'de'>('en');
  const [newTier, setNewTier] = useState<SensitivityTier>('TIER_2');
  const [newContent, setNewContent] = useState('');

  // Add dictionary form
  const [dictTerm, setDictTerm] = useState('');
  const [dictCategory, setDictCategory] = useState<SpanCategory>('PERSON');
  const [dictPlaceholder, setDictPlaceholder] = useState('FAMILY_MEMBER');

  const fetchVault = async (q = searchQuery, tier = tierFilter) => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      if (q.trim()) params.set('q', q.trim());
      if (tier !== 'ALL') params.set('tier', tier);
      const [chunksRes, dictRes] = await Promise.all([
        fetch(`/api/vault/chunks?${params.toString()}`),
        fetch('/api/vault/dictionary'),
      ]);
      const chunksData = await chunksRes.json();
      const dictData = await dictRes.json();
      setChunks(chunksData.chunks || []);
      setHits(chunksData.hits || []);
      setDictionary(dictData.entries || []);
      if (!selectedChunkId && chunksData.chunks?.length > 0) {
        setSelectedChunkId(chunksData.chunks[0].id);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchVault();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tierFilter]);

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    fetchVault(searchQuery, tierFilter);
  };

  const handleAddChunk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim() || !newContent.trim()) return;
    const resp = await fetch('/api/vault/chunks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        docTitle: newTitle,
        docType: newType,
        language: newLang,
        tier: newTier,
        content: newContent,
      }),
    });
    if (resp.ok) {
      const data = await resp.json();
      setNewTitle('');
      setNewContent('');
      setShowAddChunk(false);
      setSelectedChunkId(data.chunk.id);
      await fetchVault();
      onVaultChanged?.();
    }
  };

  const handleDeleteChunk = async (id: string) => {
    const resp = await fetch(`/api/vault/chunks/${id}`, { method: 'DELETE' });
    if (resp.ok) {
      if (selectedChunkId === id) setSelectedChunkId(null);
      await fetchVault();
      onVaultChanged?.();
    }
  };

  const handleResetVault = async () => {
    const resp = await fetch('/api/vault/reset', { method: 'POST' });
    if (resp.ok) {
      setSearchQuery('');
      setTierFilter('ALL');
      await fetchVault('', 'ALL');
      onVaultChanged?.();
    }
  };

  const handleAddDict = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!dictTerm.trim() || !dictPlaceholder.trim()) return;
    const resp = await fetch('/api/vault/dictionary', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        term: dictTerm,
        category: dictCategory,
        placeholderType: dictPlaceholder,
      }),
    });
    if (resp.ok) {
      setDictTerm('');
      await fetchVault();
    }
  };

  const handleDeleteDict = async (id: string) => {
    const resp = await fetch(`/api/vault/dictionary/${id}`, { method: 'DELETE' });
    if (resp.ok) {
      await fetchVault();
    }
  };

  const hitById = new Map(hits.map((h) => [h.chunkId, h]));
  const selectedChunk = chunks.find((c) => c.id === selectedChunkId) || chunks[0] || null;

  return (
    <div className="space-y-6">
      {/* FTS5 Search & Filter Toolbar */}
      <section className="bg-white border border-slate-200 rounded-lg p-6 space-y-4">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              Local Encrypted Vault & FTS5 Chunk Index
            </h2>
            <p className="text-sm text-slate-600 mt-0.5">
              BM25 full-text chunk retrieval with provenance tags and sensitivity tiers. Knowledge graph disabled to respect the 2 GB system RAM ceiling.
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => setShowAddChunk((v) => !v)}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium text-white bg-blue-700 hover:bg-blue-800 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" />
              Add Chunk
            </button>
            <button
              type="button"
              onClick={handleResetVault}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Restore Seed Corpus
            </button>
          </div>
        </div>

        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pt-2">
          <form onSubmit={handleSearchSubmit} className="flex flex-1 gap-2 max-w-xl">
            <div className="relative flex-1">
              <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Test FTS5 query (e.g. IBAN, Metformin, Oranienstraße, Qwen3)..."
                className="w-full pl-9 pr-3 py-2 text-sm bg-white border border-slate-300 rounded-md text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-600/20 focus:border-blue-600"
              />
            </div>
            <button
              type="submit"
              className="px-4 py-2 text-xs font-medium text-slate-800 bg-slate-100 hover:bg-slate-200 border border-slate-300 rounded-md whitespace-nowrap shrink-0 cursor-pointer"
            >
              FTS5 Search
            </button>
            {searchQuery && (
              <button
                type="button"
                onClick={() => {
                  setSearchQuery('');
                  fetchVault('', tierFilter);
                }}
                className="px-3 py-2 text-xs text-slate-600 hover:text-slate-900 whitespace-nowrap shrink-0 cursor-pointer"
              >
                Clear
              </button>
            )}
          </form>

          {/* Segmented Tier Filter */}
          <div className="flex items-center gap-1 p-1 bg-slate-100 rounded-md self-start">
            {(['ALL', 'TIER_0', 'TIER_1', 'TIER_2', 'TIER_3'] as const).map((tier) => (
              <button
                key={tier}
                type="button"
                onClick={() => setTierFilter(tier)}
                className={`px-2.5 py-1 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                  tierFilter === tier
                    ? 'bg-white text-slate-900 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {tier === 'ALL' ? 'All Tiers' : tier}
              </button>
            ))}
          </div>
        </div>

        {/* Add Document Form */}
        {showAddChunk && (
          <form
            onSubmit={handleAddChunk}
            className="mt-4 pt-5 border-t border-slate-200 grid grid-cols-1 md:grid-cols-4 gap-4"
          >
            <div className="md:col-span-2">
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Document Title
              </label>
              <input
                type="text"
                required
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder="e.g. Arbeitsvertrag 2026 / Expense Report"
                className="w-full px-3 py-2 text-sm border border-slate-300 rounded-md"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Type & Lang</label>
              <div className="flex gap-2">
                <select
                  value={newType}
                  onChange={(e) => setNewType(e.target.value as DocType)}
                  className="flex-1 px-2.5 py-2 text-sm border border-slate-300 rounded-md bg-white"
                >
                  <option value="note">note</option>
                  <option value="email">email</option>
                  <option value="lease">lease</option>
                  <option value="medical">medical</option>
                  <option value="invoice">invoice</option>
                </select>
                <select
                  value={newLang}
                  onChange={(e) => setNewLang(e.target.value as 'en' | 'de')}
                  className="w-20 px-2.5 py-2 text-sm border border-slate-300 rounded-md bg-white"
                >
                  <option value="en">EN</option>
                  <option value="de">DE</option>
                </select>
              </div>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Sensitivity Tier
              </label>
              <select
                value={newTier}
                onChange={(e) => setNewTier(e.target.value as SensitivityTier)}
                className="w-full px-2.5 py-2 text-sm border border-slate-300 rounded-md bg-white"
              >
                <option value="TIER_0">TIER_0 (Public)</option>
                <option value="TIER_1">TIER_1 (Internal)</option>
                <option value="TIER_2">TIER_2 (PII / Financial)</option>
                <option value="TIER_3">TIER_3 (Critical Secret)</option>
              </select>
            </div>
            <div className="md:col-span-4">
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Raw Chunk Content (Stays Strictly Local)
              </label>
              <textarea
                rows={3}
                required
                value={newContent}
                onChange={(e) => setNewContent(e.target.value)}
                placeholder="Paste English or German document chunk..."
                className="w-full px-3 py-2 text-sm border border-slate-300 rounded-md font-mono"
              />
            </div>
            <div className="md:col-span-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowAddChunk(false)}
                className="px-3.5 py-2 text-xs font-medium text-slate-700 border border-slate-300 rounded-md cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                className="px-4 py-2 text-xs font-medium text-white bg-blue-700 hover:bg-blue-800 rounded-md cursor-pointer"
              >
                Index in Local Vault
              </button>
            </div>
          </form>
        )}
      </section>

      {/* Chunk Table & Selected Preview */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        <section className="xl:col-span-2 bg-white border border-slate-200 rounded-lg overflow-hidden">
          <div className="px-5 py-3.5 border-b border-slate-200 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">
              Indexed Vault Chunks ({chunks.length})
            </h3>
            {hits.length > 0 && (
              <span className="text-xs font-mono text-blue-700">
                Ranked by BM25 FTS5 score
              </span>
            )}
          </div>

          {loading ? (
            <div className="p-6 space-y-3">
              {[1, 2, 3, 4].map((n) => (
                <div key={n} className="h-10 bg-slate-100 rounded animate-pulse" />
              ))}
            </div>
          ) : chunks.length === 0 ? (
            <div className="p-8 text-center text-sm text-slate-500">
              No vault chunks matched your current filter or search query.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50 text-slate-500">
                    <th className="py-2.5 px-4 font-medium">Document</th>
                    <th className="py-2.5 px-3 font-medium">Type</th>
                    <th className="py-2.5 px-3 font-medium">Lang</th>
                    <th className="py-2.5 px-3 font-medium">Tier</th>
                    {hits.length > 0 && <th className="py-2.5 px-3 font-medium text-right">BM25</th>}
                    <th className="py-2.5 px-4 font-medium text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {chunks.map((chunk) => {
                    const hit = hitById.get(chunk.id);
                    const isSelected = selectedChunk?.id === chunk.id;
                    return (
                      <tr
                        key={chunk.id}
                        onClick={() => setSelectedChunkId(chunk.id)}
                        className={`cursor-pointer transition-colors ${
                          isSelected ? 'bg-blue-50/60' : 'hover:bg-slate-50'
                        }`}
                      >
                        <td className="py-3 px-4">
                          <div className="font-medium text-slate-900">{chunk.docTitle}</div>
                          <div className="font-mono text-slate-500 text-[11px] truncate max-w-xs">
                            {chunk.id} · {chunk.provenance}
                          </div>
                        </td>
                        <td className="py-3 px-3 font-mono text-slate-700">{chunk.docType}</td>
                        <td className="py-3 px-3 font-mono text-slate-700 uppercase">
                          {chunk.language}
                        </td>
                        <td className="py-3 px-3 font-mono">
                          <span
                            className={
                              chunk.tier === 'TIER_3'
                                ? 'text-red-700 font-semibold'
                                : chunk.tier === 'TIER_2'
                                  ? 'text-amber-700 font-medium'
                                  : 'text-slate-600'
                            }
                          >
                            {chunk.tier}
                          </span>
                        </td>
                        {hits.length > 0 && (
                          <td className="py-3 px-3 text-right font-mono tabular-nums font-semibold text-blue-700">
                            {hit ? hit.score.toFixed(3) : '—'}
                          </td>
                        )}
                        <td className="py-3 px-4 text-right">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleDeleteChunk(chunk.id);
                            }}
                            title="Delete chunk"
                            className="p-1.5 text-slate-400 hover:text-red-600 rounded cursor-pointer"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Raw Chunk Inspector */}
        <section className="bg-white border border-slate-200 rounded-lg p-5 flex flex-col">
          <div className="pb-3 border-b border-slate-200">
            <h3 className="text-sm font-semibold text-slate-900">Raw Local Chunk Preview</h3>
            <p className="text-xs text-slate-500 mt-0.5">
              Unredacted device-only record stored inside local vault.
            </p>
          </div>
          {selectedChunk ? (
            <div className="mt-4 space-y-3 flex-1">
              <div className="text-sm font-semibold text-slate-900">{selectedChunk.docTitle}</div>
              <div className="text-xs text-slate-500 font-mono space-y-1">
                <div>
                  {selectedChunk.tier} · {selectedChunk.docType} · {selectedChunk.language.toUpperCase()}
                </div>
                <div className="break-all">{selectedChunk.provenance}</div>
              </div>
              <div className="p-3.5 bg-slate-50 border border-slate-200 rounded-md text-xs font-mono text-slate-800 leading-relaxed whitespace-pre-wrap">
                {selectedChunk.content}
              </div>
            </div>
          ) : (
            <div className="py-12 text-center text-xs text-slate-500">
              Select a chunk row to inspect raw local content.
            </div>
          )}
        </section>
      </div>

      {/* Personal Dictionary for Layer 1 Deterministic Exact Matching */}
      <section className="bg-white border border-slate-200 rounded-lg p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-4 border-b border-slate-200">
          <div className="flex items-start gap-2.5">
            <BookOpen className="w-4 h-4 text-slate-700 mt-0.5" />
            <div>
              <h3 className="text-sm font-semibold text-slate-900">
                Layer 1 Personal Dictionary (Deterministic Exact Match)
              </h3>
              <p className="text-xs text-slate-600 mt-0.5">
                Known household names, personal addresses, and sensitive local terms guaranteed to be caught by Layer 1 before SLM inference.
              </p>
            </div>
          </div>
        </div>

        <form onSubmit={handleAddDict} className="grid grid-cols-1 sm:grid-cols-4 gap-3">
          <input
            type="text"
            required
            value={dictTerm}
            onChange={(e) => setDictTerm(e.target.value)}
            placeholder="Exact term (e.g. Bergmannstraße 58)"
            className="sm:col-span-2 px-3 py-2 text-sm border border-slate-300 rounded-md"
          />
          <select
            value={dictCategory}
            onChange={(e) => setDictCategory(e.target.value as SpanCategory)}
            className="px-3 py-2 text-sm border border-slate-300 rounded-md bg-white"
          >
            <option value="PERSON">PERSON</option>
            <option value="ADDRESS">ADDRESS</option>
            <option value="ORG">ORG</option>
            <option value="FINANCIAL">FINANCIAL</option>
            <option value="ID_CODE">ID_CODE</option>
            <option value="QUASI_ID">QUASI_ID</option>
          </select>
          <div className="flex gap-2">
            <input
              type="text"
              required
              value={dictPlaceholder}
              onChange={(e) => setDictPlaceholder(e.target.value)}
              placeholder="ROLE_LABEL"
              className="flex-1 min-w-0 px-3 py-2 text-sm font-mono border border-slate-300 rounded-md"
            />
            <button
              type="submit"
              className="px-4 py-2 text-xs font-medium text-white bg-slate-900 hover:bg-slate-800 rounded-md whitespace-nowrap shrink-0 cursor-pointer"
            >
              Add Term
            </button>
          </div>
        </form>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-200 text-slate-500">
                <th className="py-2 pr-4 font-medium">Exact Term</th>
                <th className="py-2 pr-4 font-medium">Category</th>
                <th className="py-2 pr-4 font-medium">Placeholder Role</th>
                <th className="py-2 font-medium text-right">Remove</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {dictionary.map((entry) => (
                <tr key={entry.id} className="hover:bg-slate-50">
                  <td className="py-2.5 pr-4 font-mono text-slate-900">{entry.term}</td>
                  <td className="py-2.5 pr-4 font-mono text-slate-700">{entry.category}</td>
                  <td className="py-2.5 pr-4 font-mono text-blue-800">{`{{${entry.placeholderType}_N}}`}</td>
                  <td className="py-2.5 text-right">
                    <button
                      type="button"
                      onClick={() => handleDeleteDict(entry.id)}
                      className="p-1 text-slate-400 hover:text-red-600 cursor-pointer"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
