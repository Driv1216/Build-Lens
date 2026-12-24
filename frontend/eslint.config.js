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
    // Pages that still load data in effects. Remove a file from this list when it uses TanStack Query.
    files: [
      'src/components/AskPanel.tsx',
      'src/components/SemanticSearchPanel.tsx',
      'src/components/architecture/{ArchitecturePage,HierarchyTree,Inspector}.tsx',
      'src/components/architecture/useRequest.ts',
      'src/components/explore/{ExplorePage,GenerationTabs}.tsx',
      'src/components/flows/FlowsPage.tsx',
      'src/components/investigate/InvestigatePage.tsx',
      'src/components/lab/{ExperimentBuilder,IndexInspector,ProbeWorkbench}.tsx',
      'src/components/operator/hooks.ts',
      'src/components/runtime/WorkflowPanel.tsx',
    ],
    rules: { 'react-hooks/set-state-in-effect': 'off' },
  },
  {
    // The React Compiler is not used, so TanStack Table's functions are never memoised.
    rules: { 'react-hooks/incompatible-library': 'off' },
    files: ['src/components/lab/RunsBrowser.tsx'],
  },
  {
    files: ['src/api/http.ts', 'src/**/*.test.{ts,tsx}', 'src/test/**', 'e2e/**'],
    rules: { 'no-restricted-globals': 'off', 'react-refresh/only-export-components': 'off' },
  },
)
