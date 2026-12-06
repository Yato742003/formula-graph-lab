import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('.', import.meta.url)),
      'next/dynamic': fileURLToPath(new URL('./node_modules/vinext/dist/shims/dynamic.js', import.meta.url)),
      'next/link': fileURLToPath(new URL('./node_modules/vinext/dist/shims/link.js', import.meta.url)),
      'next/navigation': fileURLToPath(new URL('./node_modules/vinext/dist/shims/navigation.js', import.meta.url)),
      'next/server': fileURLToPath(new URL('./node_modules/vinext/dist/shims/server.js', import.meta.url)),
    },
  },
  test: {
    environment: 'node',
    // Bound jsdom concurrency on developer machines; keep product deadlines unchanged.
    maxWorkers: 4,
    include: ['tests/**/*.test.{ts,tsx}'],
    passWithNoTests: false,
  },
});
