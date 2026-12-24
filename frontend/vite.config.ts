import { configDefaults, defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// The API accepts browser mutations only from this origin, so both servers use the same port.
const local = {
  host: '127.0.0.1',
  port: 5173,
  strictPort: true,
  proxy: { '/api': { target: 'http://127.0.0.1:8000' } },
}

export default defineConfig({
  plugins: [react()],
  server: local,
  preview: local,
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts',
    exclude: [...configDefaults.exclude, 'e2e/**'],
    // tokens.test.ts reads the stylesheets as text. All other CSS imports stay empty.
    css: { include: [/\.css\?raw/] },
    restoreMocks: true,
    unstubGlobals: true,
  },
})
