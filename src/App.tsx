import { useState } from 'react';
import {
  Activity,
  Database,
  Lock,
  Menu,
  Shield,
  Terminal,
  X,
} from 'lucide-react';
import { GuardianSandboxView } from './components/GuardianSandboxView.tsx';
import { McpAuditView } from './components/McpAuditView.tsx';
import { PipelineDemoView } from './components/PipelineDemoView.tsx';
import { VaultView } from './components/VaultView.tsx';

type WorkspaceTab = 'pipeline' | 'vault' | 'guardian' | 'mcp';

const NAV_ITEMS: Array<{
  id: WorkspaceTab;
  label: string;
  subtitle: string;
  icon: typeof Activity;
}> = [
  {
    id: 'pipeline',
    label: 'Pipeline Demo',
    subtitle: 'End-to-End UA Flow',
    icon: Activity,
  },
  {
    id: 'vault',
    label: 'Local Vault',
    subtitle: 'FTS5 Index & Dictionary',
    icon: Database,
  },
  {
    id: 'guardian',
    label: 'Guardian Sandbox',
    subtitle: 'Firewall & Qwen3-0.6B',
    icon: Shield,
  },
  {
    id: 'mcp',
    label: 'MCP & Audit',
    subtitle: 'Tools & SHA-256 Ledger',
    icon: Terminal,
  },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<WorkspaceTab>('pipeline');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [auditRefreshKey, setAuditRefreshKey] = useState(0);

  const activeNav = NAV_ITEMS.find((item) => item.id === activeTab) || NAV_ITEMS[0];

  const handleSelectTab = (tab: WorkspaceTab) => {
    setActiveTab(tab);
    setMobileMenuOpen(false);
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900 flex">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:flex lg:w-[252px] lg:flex-col lg:fixed lg:inset-y-0 bg-white border-r border-slate-200">
        <div className="h-16 px-5 flex items-center gap-2.5 border-b border-slate-200">
          <Lock className="w-4 h-4 text-blue-700 shrink-0" />
          <span className="text-base font-bold tracking-tight text-slate-900 whitespace-nowrap shrink-0">
            Privacy Vault
          </span>
        </div>

        <nav className="flex-1 p-3 space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => handleSelectTab(item.id)}
                className={`w-full flex items-start gap-3 px-3 py-2.5 rounded-md text-left transition-colors cursor-pointer ${
                  active
                    ? 'bg-blue-50 text-blue-800'
                    : 'text-slate-700 hover:bg-slate-100 hover:text-slate-900'
                }`}
              >
                <Icon
                  className={`w-4 h-4 mt-0.5 shrink-0 ${
                    active ? 'text-blue-700' : 'text-slate-500'
                  }`}
                />
                <div className="min-w-0">
                  <div className="text-sm font-medium leading-tight whitespace-nowrap truncate">
                    {item.label}
                  </div>
                  <div className="text-xs text-slate-500 mt-0.5 truncate">{item.subtitle}</div>
                </div>
              </button>
            );
          })}
        </nav>

        <div className="p-4 border-t border-slate-200 text-xs text-slate-600 space-y-1.5">
          <div className="font-semibold text-slate-900">Edge Target Profile</div>
          <div className="font-mono tabular-nums text-[11px] text-slate-600 leading-relaxed">
            2 GB Total System RAM
            <br />
            Qwen3-0.6B Q4_K_M · Ollama
            <br />
            SQLite FTS5 Retrieval Only
          </div>
        </div>
      </aside>

      {/* Mobile Drawer */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-40 lg:hidden flex">
          <div
            className="fixed inset-0 bg-slate-900/30"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="relative z-50 w-64 bg-white h-full border-r border-slate-200 flex flex-col">
            <div className="h-16 px-5 flex items-center justify-between border-b border-slate-200">
              <div className="flex items-center gap-2">
                <Lock className="w-4 h-4 text-blue-700" />
                <span className="text-base font-bold text-slate-900">Privacy Vault</span>
              </div>
              <button
                type="button"
                onClick={() => setMobileMenuOpen(false)}
                className="p-1.5 text-slate-500 hover:text-slate-900 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <nav className="p-3 space-y-1">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active = activeTab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => handleSelectTab(item.id)}
                    className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-md text-left text-sm font-medium cursor-pointer ${
                      active ? 'bg-blue-50 text-blue-800' : 'text-slate-700 hover:bg-slate-100'
                    }`}
                  >
                    <Icon className="w-4 h-4 shrink-0" />
                    <span>{item.label}</span>
                  </button>
                );
              })}
            </nav>
          </aside>
        </div>
      )}

      {/* Main Content Viewport */}
      <div className="flex-1 lg:pl-[252px] min-w-0 flex flex-col">
        <header className="h-16 bg-white border-b border-slate-200 px-6 flex items-center justify-between gap-6 sticky top-0 z-20">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              className="lg:hidden p-1.5 text-slate-600 hover:text-slate-900 rounded cursor-pointer"
              aria-label="Open navigation"
            >
              <Menu className="w-5 h-5" />
            </button>
            <div className="flex items-center gap-2 text-sm min-w-0 truncate">
              <span className="text-slate-500 whitespace-nowrap">Vault Studio</span>
              <span className="text-slate-400" aria-hidden="true">
                /
              </span>
              <h1 className="font-semibold text-slate-900 whitespace-nowrap truncate">
                {activeNav.label}
              </h1>
            </div>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            <button
              type="button"
              onClick={() => handleSelectTab(activeTab === 'mcp' ? 'pipeline' : 'mcp')}
              className="px-3.5 py-2 text-xs font-medium text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
            >
              {activeTab === 'mcp' ? 'Back to Pipeline' : 'Inspect Audit Log'}
            </button>
          </div>
        </header>

        <main className="flex-1 p-6 max-w-[1320px] w-full mx-auto">
          {activeTab === 'pipeline' && (
            <PipelineDemoView onAuditUpdated={() => setAuditRefreshKey((k) => k + 1)} />
          )}
          {activeTab === 'vault' && (
            <VaultView onVaultChanged={() => setAuditRefreshKey((k) => k + 1)} />
          )}
          {activeTab === 'guardian' && <GuardianSandboxView />}
          {activeTab === 'mcp' && <McpAuditView auditRefreshKey={auditRefreshKey} />}
        </main>
      </div>
    </div>
  );
}
