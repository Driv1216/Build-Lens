import js from '@eslint/js'
import { defineConfig, globalIgnores } from 'eslint/config'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'

export default defineConfig(
  globalIgnores(['dist', 'coverage']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [js.configs.recommended, tseslint.configs.recommended, reactHooks.configs.flat.recommended],
    plugins: { 'react-refresh': reactRefresh },
    languageOptions: { globals: globals.browser },
    rules: {
      'react-refresh/only-export-components': ['error', { allowConstantExport: true }],
      'no-restricted-globals': ['error', { name: 'fetch', message: 'Call the API through src/api/http.ts.' }],
    },
  },
  {
    files: ['src/api/http.ts', 'src/**/*.test.{ts,tsx}', 'src/test/**', 'e2e/**'],
    rules: { 'no-restricted-globals': 'off', 'react-refresh/only-export-components': 'off' },
  },
)
