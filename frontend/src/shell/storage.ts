/** The only two values kept in browser storage: the theme and the last project ID. */
const KEYS = { theme: 'buildlens.theme', project: 'buildlens.project' } as const

function read(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}
function write(key: string, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, value)
  } catch { /* Storage can be blocked. The app works without it. */ }
}

export const lastProject = () => read(KEYS.project)
export const rememberProject = (id: string | null) => write(KEYS.project, id)

export type Theme = 'system' | 'light' | 'dark'
export function storedTheme(): Theme {
  const value = read(KEYS.theme)
  return value === 'light' || value === 'dark' ? value : 'system'
}
export function applyTheme(theme: Theme): void {
  if (theme === 'system') delete document.documentElement.dataset.theme
  else document.documentElement.dataset.theme = theme
  write(KEYS.theme, theme === 'system' ? null : theme)
}
