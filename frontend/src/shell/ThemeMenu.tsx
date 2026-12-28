import { useState } from 'react'
import { Menu } from '../ui'
import { Icon } from './icons'
import { applyTheme, storedTheme, type Theme } from './storage'

const THEMES: { id: Theme; label: string }[] = [{ id: 'dark', label: 'Dark' }, { id: 'light', label: 'Light' }, { id: 'system', label: 'Match the system' }]

export function ThemeMenu({ side = 'above', className = 'nav-item' }: { side?: 'above' | 'below'; className?: string }) {
  const [theme, setTheme] = useState<Theme>(storedTheme)
  return <Menu label="Appearance" side={side} className={className} choices={THEMES} value={theme}
    onChoose={id => { setTheme(id as Theme); applyTheme(id as Theme) }}><Icon name="sliders" /><span>Appearance</span></Menu>
}
