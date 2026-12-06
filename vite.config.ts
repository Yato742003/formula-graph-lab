import { existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { sites } from '@openai/sites-vite-plugin';
import tailwindcss from '@tailwindcss/vite';
import vinext from 'vinext';
import { defineConfig, type Plugin } from 'vite';
// macOS Seatbelt blocks FSEvents, so Codex previews need polling for HMR.
const isCodexSeatbeltSandbox = process.env.CODEX_SANDBOX === 'seatbelt';

function katexWoff2OnlyPlugin(): Plugin {
  return {
    name: 'fgl:katex-woff2-only',
    apply: 'build',
    enforce: 'pre',
    transform: {
      filter: { id: /katex\.min\.css$/ },
      handler(code) {
        return {
          code: code.replace(/,url\([^)]+\.(?:woff|ttf)\) format\("[^"]+"\)/g, ''),
          map: null,
        };
      },
    },
  };
}

export default defineConfig(async ({ command }) => {
  // Keep Wrangler and Miniflare state project-local. These are non-secret tool
  // settings; application environment belongs in ignored `.env*` files.
  process.env.WRANGLER_WRITE_LOGS ??= 'false';
  process.env.WRANGLER_LOG_PATH ??= '.wrangler/logs';
  process.env.MINIFLARE_REGISTRY_PATH ??= '.wrangler/registry';

  // Wrangler snapshots its log path while the Cloudflare plugin is imported.
  const { cloudflare } = await import('@cloudflare/vite-plugin');
  const hasSitesHostingConfig = existsSync(
    resolve(process.cwd(), '.openai', 'hosting.json'),
  );

  return {
    server: {
      ...(isCodexSeatbeltSandbox
        ? { watch: { useFsEvents: false, usePolling: true } }
        : {}),
      warmup: {
        clientFiles: [
          './app/research-workspace.tsx',
          './components/workspace-shell.tsx',
          './app/evidence-graph-viewport.tsx',
        ],
      },
    },
    optimizeDeps: {
      exclude: ['cloudflare:workers'],
    },
    environments: {
      rsc: { build: { sourcemap: false } },
      ssr: { build: { sourcemap: false } },
    },
    plugins: [
      tailwindcss(),
      katexWoff2OnlyPlugin(),
      vinext(),
      // `.openai/hosting.json` is gitignored; skip build-time Sites packaging on clean CI checkouts.
      ...(command !== 'build' || hasSitesHostingConfig ? [sites()] : []),
      cloudflare({
        viteEnvironment: { name: 'rsc', childEnvironments: ['ssr'] },
        configPath: './wrangler.json',
      }),
    ],
  };
});
