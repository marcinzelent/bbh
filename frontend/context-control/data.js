'use strict';

window.ContextSeed = (() => {
  const hoursAgo = (hours) => new Date(Date.now() - hours * 3600000).toISOString();
  const entries = [
    {
      id: 'business', title: 'Business', name: 'BUSINESS.md', icon: 'briefcase', color: 'purple', level: 'low', updated: hoursAgo(0.25),
      description: 'Business model, positioning and current goals.',
      terms: ['business', 'position', 'company', 'strategy', 'goal', 'quarter', 'pilot', 'customer', 'geschäft', 'ziele'],
      content: `# Business

## Positioning
Studio Nord builds a context control layer for teams. It brings company knowledge into one workspace and shares task-relevant excerpts with agents.

## Business model
The team plan is billed per workspace. Its first customers are small product teams that work with multiple AI assistants.

## Current goals
- Onboard three pilot workspaces in December.
- Reduce the time to the first approved MCP request to under five minutes.
- Make each sharing decision traceable in the activity log.`
    },
    {
      id: 'product', title: 'Product', name: 'PRODUCT.md', icon: 'cube', color: 'blue', level: 'low', updated: hoursAgo(2),
      description: 'Product vision, core features and the next milestone.',
      terms: ['product', 'roadmap', 'feature', 'library', 'log', 'release', 'mvp', 'mcp', 'produkt', 'funktion'],
      content: `# Product

## Product vision
Give teams a shared place to maintain company context and let agents request the parts relevant to a task.

## Core features
- A context library with editable Markdown files.
- MCP requests with section-level context selection.
- Sensitivity rules and an activity log for sharing decisions.

## Next milestone
The pilot release supports documented approvals per request and a full-context export.`
    },
    {
      id: 'investors', title: 'Investors', name: 'INVESTORS.md', icon: 'trend', color: 'peach', level: 'high', updated: hoursAgo(24),
      description: 'Fundraising notes, investor conversations and metrics.',
      terms: ['investor', 'fundraising', 'funding', 'financing', 'capital', 'metrics', 'runway', 'finanzier', 'kennzahl'],
      content: `# Investors

## Funding
Studio Nord is preparing a pre-seed round. The fundraising target is €1.2 million.

## Investor conversations
Two introductory meetings are ready. The briefing materials include a product walkthrough and feedback from the pilot programme.

## Internal metrics
The current runway is twelve months. The team reviews this figure monthly.`
    },
    {
      id: 'team', title: 'Team', name: 'TEAM.md', icon: 'users', color: 'green', level: 'medium', updated: hoursAgo(48),
      description: 'Roles, ownership and how the team works together.',
      terms: ['team', 'role', 'owner', 'responsib', 'people', 'contact', 'onboarding', 'zuständig', 'mitarbeiter'],
      content: `# Team

## Responsibilities
- Lena Fischer leads product and design.
- Mara Engel owns backend development and MCP.
- Noah Weber supports pilot customers and handles support requests.

## Collaboration
Key decisions live in the relevant context file. The team reviews open changes every Tuesday.

## Onboarding
New teammates start with the Business, Product and Operations files.`
    },
    {
      id: 'brand', title: 'Brand & voice', name: 'BRAND.md', icon: 'palette', color: 'pink', level: 'low', updated: hoursAgo(72),
      description: 'Brand values, writing style and communication examples.',
      terms: ['brand', 'tone', 'language', 'voice', 'writing', 'communication', 'style', 'marke', 'sprache'],
      content: `# Brand & voice

## Writing style
Write clearly, directly and naturally. Use short sentences and introduce technical terms where they help the reader.

## Brand values
- Transparency: make sharing decisions traceable.
- Care: record where context came from and who owns it.
- Simplicity: keep common tasks short and easy to follow.

## Example
“The agent received two sections” gives the reader the result in plain language.`
    },
    {
      id: 'operations', title: 'Operations', name: 'OPERATIONS.md', icon: 'workflow', color: 'slate', level: 'medium', updated: hoursAgo(168),
      description: 'Internal workflows, approvals and operating policies.',
      terms: ['operation', 'process', 'approv', 'workflow', 'policy', 'sensitiv', 'review', 'freigab', 'prozess'],
      content: `# Operations

## MCP approvals
The default policy automatically shares relevant excerpts labelled low or medium sensitivity. High-sensitivity excerpts require individual approval.

## Context review
File owners review changes before accepting them. The next review takes place during the weekly team meeting.

## Support
The team records pilot customer requests and prioritises them by urgency.`
    }
  ];
  const weekly = {
    id: 'weekly', docId: 'operations', title: 'Clarify the context review schedule', instruction: 'Specify when the team reviews and publishes approved changes.',
    original: entries[5].content,
    proposed: entries[5].content.replace('The next review takes place during the weekly team meeting.', 'The team reviews changes during its Tuesday meeting and records approved updates in the context library.')
  };

  // Localise original records whose stored fields still match the starter data.
  const old = {
    business: [131837803, 3850082967, 2536988056], product: [1655805108, 2693633333, 2623381681],
    investors: [3232469706, 3860822398, 2829379194], team: [589941036, 807941008, 1126223741],
    brand: [3582178576, 4154198662, 4273552350], operations: [2599039510, 1949508885, 2375086952]
  };

  function fingerprint(text) {
    let value = 2166136261;
    for (let i = 0; i < text.length; i += 1) value = Math.imul(value ^ text.charCodeAt(i), 16777619);
    return value >>> 0;
  }

  function localise(stored) {
    if (!Array.isArray(stored.docs)) return stored;
    for (const doc of stored.docs) {
      const translated = entries.find(entry => entry.id === doc.id);
      const markers = old[doc.id];
      if (!translated || !markers) continue;
      for (const [index, name] of ['title', 'description', 'content'].entries()) {
        if (typeof doc[name] === 'string' && fingerprint(doc[name]) === markers[index]) doc[name] = translated[name];
      }
      if (doc.id === 'investors' && typeof doc.content === 'string' && fingerprint(doc.content) === 1605199148) doc.content = translated.content;
      if (Array.isArray(doc.terms)) doc.terms = [...new Set([...doc.terms, ...translated.terms])];
    }
    if (Array.isArray(stored.suggestions)) {
      stored.suggestions = stored.suggestions.map(suggestion =>
        suggestion.id === weekly.id && typeof suggestion.proposed === 'string' && fingerprint(suggestion.proposed) === 511723818
          ? { ...weekly } : suggestion
      );
    }
    return stored;
  }

  function make() {
    return {
      docs: structuredClone(entries), threshold: 'medium', settings: { runtime: '', mcp: '' },
      agents: [
        { id: 'chatgpt', name: 'ChatGPT', color: 'green', actor: 'Lena Fischer', enabled: true },
        { id: 'claude', name: 'Claude', color: 'peach', actor: 'Mara Engel', enabled: true }
      ],
      suggestions: [{ ...weekly }], audit: [], chat: []
    };
  }

  return { make, hoursAgo, localise };
})();
