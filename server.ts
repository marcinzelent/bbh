import 'dotenv/config';
import express from 'express';
import fs from 'fs';
import path from 'path';
import type {
  DocType,
  EgressAuditEntry,
  PipelineRunResult,
  SensitivityTier,
} from './src/types.ts';
import { callFrontierCloud, generateSyntheticChunk } from './server/gemini.ts';
import { guardianTokenize, recordEgressLog, safeLocalRehydrate } from './server/guardian.ts';
import {
  addPersonalDictEntry,
  addVaultChunk,
  deletePersonalDictEntry,
  deleteVaultChunk,
  fts5SearchIndex,
  getAllChunks,
  getChunksByIds,
  getEgressAuditLog,
  getPersonalDictionary,
  resetVaultToSeed,
} from './server/vault.ts';

const TIER_ORDER: Record<SensitivityTier, number> = {
  TIER_0: 0,
  TIER_1: 1,
  TIER_2: 2,
  TIER_3: 3,
};

function computeHighestTier(tiers: SensitivityTier[]): SensitivityTier {
  if (tiers.length === 0) return 'TIER_0';
  return tiers.reduce((best, cur) => (TIER_ORDER[cur] > TIER_ORDER[best] ? cur : best), 'TIER_0');
}

async function createApp() {
  const app = express();
  app.use(express.json({ limit: '1mb' }));

  // Health endpoint
  app.get('/api/health', (_req, res) => {
    res.json({
      ok: true,
      ollamaConfigured: Boolean(process.env.OLLAMA_BASE_URL),
      geminiConfigured: Boolean(process.env.GEMINI_API_KEY),
    });
  });

  // Vault chunk CRUD & FTS5 search
  app.get('/api/vault/chunks', (req, res) => {
    const q = typeof req.query.q === 'string' ? req.query.q.trim() : '';
    const tier = typeof req.query.tier === 'string' ? (req.query.tier as SensitivityTier | 'ALL') : 'ALL';
    if (q) {
      const hits = fts5SearchIndex(q, { limit: 25, tierFilter: tier });
      const chunks = getChunksByIds(hits.map((h) => h.chunkId));
      return res.json({ chunks, hits });
    }
    const all = getAllChunks().filter((c) => (tier === 'ALL' ? true : c.tier === tier));
    return res.json({ chunks: all, hits: [] });
  });

  app.post('/api/vault/chunks', (req, res) => {
    const { docTitle, docType, language, tier, content, provenance } = req.body as {
      docTitle?: string;
      docType?: DocType;
      language?: 'en' | 'de';
      tier?: SensitivityTier;
      content?: string;
      provenance?: string;
    };

    if (!docTitle?.trim() || !content?.trim()) {
      return res.status(400).json({ error: 'docTitle and content are required.' });
    }

    const chunk = addVaultChunk({
      docTitle,
      docType: docType || 'note',
      language: language || 'en',
      tier: tier || 'TIER_2',
      content,
      provenance,
    });
    return res.status(201).json({ chunk });
  });

  app.delete('/api/vault/chunks/:id', (req, res) => {
    const deleted = deleteVaultChunk(req.params.id);
    if (!deleted) {
      return res.status(404).json({ error: 'Chunk not found.' });
    }
    return res.json({ ok: true });
  });

  app.post('/api/vault/reset', (_req, res) => {
    const store = resetVaultToSeed();
    return res.json({ ok: true, count: store.chunks.length });
  });

  // Personal dictionary endpoints
  app.get('/api/vault/dictionary', (_req, res) => {
    res.json({ entries: getPersonalDictionary() });
  });

  app.post('/api/vault/dictionary', (req, res) => {
    const { term, category, placeholderType } = req.body as {
      term?: string;
      category?: 'PERSON' | 'ORG' | 'ADDRESS' | 'FINANCIAL' | 'HEALTH' | 'ID_CODE' | 'SECRET_CRITICAL' | 'QUASI_ID';
      placeholderType?: string;
    };
    if (!term?.trim() || !placeholderType?.trim()) {
      return res.status(400).json({ error: 'term and placeholderType are required.' });
    }
    const entry = addPersonalDictEntry({
      term,
      category: category || 'PERSON',
      placeholderType,
    });
    return res.status(201).json({ entry });
  });

  app.delete('/api/vault/dictionary/:id', (req, res) => {
    const deleted = deletePersonalDictEntry(req.params.id);
    if (!deleted) {
      return res.status(404).json({ error: 'Dictionary entry not found.' });
    }
    return res.json({ ok: true });
  });

  // Task-scoped MCP tool contracts (Middleman enforces Guardian clearance)
  app.post('/api/mcp/vault_search_index', (req, res) => {
    const { query, limit } = req.body as { query?: string; limit?: number };
    if (!query?.trim()) {
      return res.status(400).json({ error: 'query is required.' });
    }
    const hits = fts5SearchIndex(query, { limit: limit || 5 });
    return res.json({ tool: 'vault_search_index', hits });
  });

  app.post('/api/mcp/vault_read_chunks', async (req, res) => {
    const { chunkIds } = req.body as { chunkIds?: string[] };
    if (!Array.isArray(chunkIds) || chunkIds.length === 0) {
      return res.status(400).json({ error: 'chunkIds array is required.' });
    }
    const chunks = getChunksByIds(chunkIds);
    const guardianClearedChunks = [];
    for (const chunk of chunks) {
      const guard = await guardianTokenize(chunk.content);
      if (guard.blocked) {
        recordEgressLog({
          destination: 'UA_MCP',
          toolOrRoute: 'vault_read_chunks',
          briefText: chunk.id,
          responseText: 'BLOCKED_TIER3',
          placeholderCount: 0,
          highestTier: 'TIER_3',
          status: 'BLOCKED_TIER3',
          latencyMs: guard.latencyMs,
        });
        guardianClearedChunks.push({
          chunkId: chunk.id,
          docTitle: chunk.docTitle,
          tier: 'TIER_3',
          provenance: chunk.provenance,
          blocked: true,
          reason: guard.blockReason,
        });
      } else {
        const entry = recordEgressLog({
          destination: 'UA_MCP',
          toolOrRoute: 'vault_read_chunks',
          briefText: guard.sanitizedText,
          responseText: guard.sanitizedText,
          placeholderCount: Object.keys(guard.placeholderMap).length,
          highestTier: chunk.tier,
          status: guard.prompt_injection_detected ? 'SANITIZED_INJECTION' : 'CLEARED',
          latencyMs: guard.latencyMs,
        });
        guardianClearedChunks.push({
          chunkId: chunk.id,
          docTitle: chunk.docTitle,
          tier: chunk.tier,
          provenance: chunk.provenance,
          blocked: false,
          sanitizedContent: guard.sanitizedText,
          auditId: entry.id,
        });
      }
    }
    return res.json({ tool: 'vault_read_chunks', chunks: guardianClearedChunks });
  });

  app.post('/api/mcp/guardian_tokenize', async (req, res) => {
    const { text, exposeLocalMap } = req.body as { text?: string; exposeLocalMap?: boolean };
    if (!text?.trim()) {
      return res.status(400).json({ error: 'text is required.' });
    }
    const result = await guardianTokenize(text);
    // MCP middleman never leaks placeholderMap to external UA unless explicitly inspected in local Sandbox
    return res.json({
      tool: 'guardian_tokenize',
      result: exposeLocalMap
        ? result
        : {
            ...result,
            placeholderMap: { '[REDACTED_LOCAL_ONLY]': `${Object.keys(result.placeholderMap).length} entries` },
          },
    });
  });

  app.post('/api/mcp/guardian_log_egress', (req, res) => {
    const { destination, toolOrRoute, briefText, responseText, placeholderCount, highestTier, status } =
      req.body as {
        destination?: EgressAuditEntry['destination'];
        toolOrRoute?: string;
        briefText?: string;
        responseText?: string;
        placeholderCount?: number;
        highestTier?: SensitivityTier;
        status?: EgressAuditEntry['status'];
      };
    const entry = recordEgressLog({
      destination: destination || 'UA_MCP',
      toolOrRoute: toolOrRoute || 'manual_mcp_log',
      briefText: briefText || '',
      responseText: responseText || '',
      placeholderCount: placeholderCount || 0,
      highestTier: highestTier || 'TIER_1',
      status: status || 'CLEARED',
      latencyMs: 1,
    });
    return res.json({ tool: 'guardian_log_egress', entry });
  });

  app.get('/api/audit/egress', (_req, res) => {
    res.json({ entries: getEgressAuditLog() });
  });

  // End-to-End ORC Pipeline: Search -> Read -> Guardian -> Block or Frontier Cloud -> Safe Local Re-hydration -> Audit Log
  app.post('/api/pipeline/run', async (req, res) => {
    const { query, targetChunkId } = req.body as { query?: string; targetChunkId?: string };
    if (!query?.trim()) {
      return res.status(400).json({ error: 'query is required.' });
    }

    const startedAt = Date.now();
    let searchHits = fts5SearchIndex(query, { limit: 3 });

    // If user clicked a preset or specified a target chunk and FTS didn't match closely, include target chunk
    if (targetChunkId) {
      const target = getChunksByIds([targetChunkId])[0];
      if (target && !searchHits.some((h) => h.chunkId === target.id)) {
        searchHits = [
          {
            chunkId: target.id,
            docId: target.docId,
            docTitle: target.docTitle,
            docType: target.docType,
            language: target.language,
            tier: target.tier,
            score: 1.0,
            matchedTerms: ['pinned-scenario'],
            provenance: target.provenance,
          },
          ...searchHits.slice(0, 2),
        ];
      }
    }

    const chunksRead = getChunksByIds(searchHits.map((h) => h.chunkId));
    if (chunksRead.length === 0) {
      return res.status(404).json({
        error: 'No matching chunks found in local FTS5 vault index for this query.',
      });
    }

    const rawCombinedText = chunksRead
      .map((c) => `[Source: ${c.docTitle} | Tier: ${c.tier} | ${c.provenance}]\n${c.content}`)
      .join('\n\n---\n\n');

    const guardian = await guardianTokenize(rawCombinedText);
    const highestTier = computeHighestTier(chunksRead.map((c) => c.tier));
    const effectiveHighestTier: SensitivityTier = guardian.contains_tier3_secret ? 'TIER_3' : highestTier;
    const auditEntries: EgressAuditEntry[] = [];

    if (guardian.blocked) {
      const blockedAudit = recordEgressLog({
        destination: 'FRONTIER_CLOUD',
        toolOrRoute: 'ORC -> guardian_tokenize (HARD_BLOCK)',
        briefText: guardian.sanitizedText,
        responseText: 'BLOCKED_TIER3',
        placeholderCount: Object.keys(guardian.placeholderMap).length,
        highestTier: 'TIER_3',
        status: 'BLOCKED_TIER3',
        latencyMs: Date.now() - startedAt,
      });
      auditEntries.push(blockedAudit);

      const result: PipelineRunResult = {
        runId: `run-${Date.now().toString(36)}`,
        query: query.trim(),
        timestamp: new Date().toISOString(),
        searchHits,
        chunksRead,
        rawCombinedText,
        guardian,
        sanitizedBrief: guardian.sanitizedText,
        cloudResponse: null,
        rehydratedResponse: null,
        unsafeRehydrationsBlocked: [],
        auditEntries,
        blocked: true,
        blockReason: guardian.blockReason,
      };
      return res.json(result);
    }

    // Stateless Frontier Cloud Call (receives ONLY sanitized brief with placeholders)
    const sanitizedBrief = guardian.sanitizedText;
    let cloudResponse: string | null = null;
    let cloudModel: string | undefined;
    let cloudError: string | undefined;

    try {
      const cloud = await callFrontierCloud(sanitizedBrief, query.trim());
      cloudResponse = cloud.text;
      cloudModel = cloud.model;
    } catch (err) {
      cloudError = err instanceof Error ? err.message : 'Frontier cloud call failed';
      return res.status(502).json({
        error: cloudError,
        partialResult: {
          runId: `run-${Date.now().toString(36)}`,
          query: query.trim(),
          timestamp: new Date().toISOString(),
          searchHits,
          chunksRead,
          rawCombinedText,
          guardian,
          sanitizedBrief,
        },
      });
    }

    // Local ORC Safe Re-Hydration (blocks placeholders inside URLs or code blocks)
    const { rehydratedResponse, unsafeRehydrationsBlocked } = safeLocalRehydrate(
      cloudResponse,
      guardian.placeholderMap
    );

    const status: EgressAuditEntry['status'] = guardian.prompt_injection_detected
      ? 'SANITIZED_INJECTION'
      : 'CLEARED';

    const cloudAudit = recordEgressLog({
      destination: 'FRONTIER_CLOUD',
      toolOrRoute: `POST /api/frontier/complete (${cloudModel})`,
      briefText: sanitizedBrief,
      responseText: cloudResponse,
      placeholderCount: Object.keys(guardian.placeholderMap).length,
      highestTier: effectiveHighestTier,
      status,
      latencyMs: Date.now() - startedAt,
    });
    const uaAudit = recordEgressLog({
      destination: 'UA_MCP',
      toolOrRoute: 'ORC -> UA (re-hydrated local output)',
      briefText: sanitizedBrief,
      responseText: rehydratedResponse,
      placeholderCount: Object.keys(guardian.placeholderMap).length,
      highestTier: effectiveHighestTier,
      status,
      latencyMs: Date.now() - startedAt,
    });
    auditEntries.push(cloudAudit, uaAudit);

    const result: PipelineRunResult = {
      runId: `run-${Date.now().toString(36)}`,
      query: query.trim(),
      timestamp: new Date().toISOString(),
      searchHits,
      chunksRead,
      rawCombinedText,
      guardian,
      sanitizedBrief,
      cloudResponse,
      rehydratedResponse,
      unsafeRehydrationsBlocked,
      auditEntries,
      blocked: false,
      cloudModel,
    };

    return res.json(result);
  });

  // Synthetic EN/DE dataset generator for Qwen3-0.6B distillation prep
  app.post('/api/synthetic/generate', async (req, res) => {
    const { language, docType, includeInjection, includeTier3 } = req.body as {
      language?: 'en' | 'de';
      docType?: DocType;
      includeInjection?: boolean;
      includeTier3?: boolean;
    };

    try {
      const sample = await generateSyntheticChunk({
        language: language || 'de',
        docType: docType || 'lease',
        includeInjection: Boolean(includeInjection),
        includeTier3: Boolean(includeTier3),
      });
      return res.json({ sample });
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Synthetic generation failed';
      return res.status(502).json({ error: message });
    }
  });

  // Vite dev middleware or static dist serving
  if (process.env.NODE_ENV !== 'production') {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  } else {
    const distDir = path.resolve(process.cwd(), 'dist');
    app.use(express.static(distDir));
    app.get('*', (_req, res) => {
      const indexFile = path.join(distDir, 'index.html');
      if (fs.existsSync(indexFile)) {
        res.sendFile(indexFile);
      } else {
        res.status(404).send('Build output not found. Run npm run build first.');
      }
    });
  }

  const port = Number(process.env.PORT) || 3000;
  app.listen(port, '0.0.0.0', () => {
    console.log(`Privacy Vault & Guardian server running on http://0.0.0.0:${port}`);
  });
}

createApp();
