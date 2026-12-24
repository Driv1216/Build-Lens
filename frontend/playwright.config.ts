import { defineConfig, type PlaywrightTestProject } from '@playwright/test'

const port = 4173
const projects: PlaywrightTestProject[] = [320, 1280].flatMap(width => (['light', 'dark'] as const).map(colorScheme => ({
  name: `${width}-${colorScheme}`, use: { browserName: 'chromium' as const, colorScheme, viewport: { width, height: 800 } },
})))

/** The built application in Chromium with a stubbed API. No backend, no network, no pixel snapshots. */
export default defineConfig({
  testDir: 'e2e',
  outputDir: 'node_modules/.cache/playwright',
  reporter: 'list',
  forbidOnly: Boolean(process.env.CI),
  fullyParallel: true,
  workers: 2,
  use: { baseURL: `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  projects,
  webServer: { command: `npm run build && npm run preview -- --port ${port}`, url: `http://127.0.0.1:${port}`, timeout: 120_000 },
})
