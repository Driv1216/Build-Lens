import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './ui/tokens.css'
import './ui/base.css'
import './legacy/shared.css'
import './ui/ui.css'
import './shell/shell.css'
import App from './App'
import { applyTheme, storedTheme } from './shell/storage'

applyTheme(storedTheme())

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
