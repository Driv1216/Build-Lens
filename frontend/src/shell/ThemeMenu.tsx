import { useState } from 'react'
import { SelectField } from '../ui'
import { applyTheme, storedTheme, type Theme } from './storage'

export function ThemeMenu() {
  const [theme, setTheme] = useState<Theme>(storedTheme)
  return <SelectField label="Theme" value={theme} onChange={event => {
    const next = event.target.value as Theme
    setTheme(next); applyTheme(next)
  }}>
    <option value="system">Follow the system</option><option value="light">Light</option><option value="dark">Dark</option>
  </SelectField>
}
