import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e', fullyParallel: false,
  use: { screenshot: 'only-on-failure', trace: 'retain-on-failure' },
  projects: [
    { name: 'local', testIgnore: '**/*-auth.spec.ts', use: { baseURL: 'http://127.0.0.1:4175' } },
    { name: 'authenticated', testMatch: '**/*-auth.spec.ts', use: { baseURL: 'http://127.0.0.1:4176' } },
  ],
  // Two dev servers run from this project at once, with different settings.
  // Vite 8.4 stops a second dev server of the same project unless
  // --bypass-lock is given. It also lets the tests run while a developer's
  // own "npm run dev" is open.
  webServer: [
    {
      command: 'VITE_AUTH_ENABLED=false VITE_INLUMEN_API_URL=http://127.0.0.1:4175 npm run dev -- --host 127.0.0.1 --port 4175 --strictPort --bypass-lock',
      url: 'http://127.0.0.1:4175', reuseExistingServer: false,
    },
    {
      command: 'VITE_AUTH_ENABLED=true VITE_TOOLBOX_ORIGIN=http://127.0.0.1:4176 VITE_INLUMEN_API_URL=http://127.0.0.1:4176 npm run dev -- --host 127.0.0.1 --port 4176 --strictPort --bypass-lock',
      url: 'http://127.0.0.1:4176', reuseExistingServer: false,
    },
  ],
});
