import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'
import { setCsrf } from '../api/http'

// jsdom has no modal dialogs and no layout.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.open = true }
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) { this.open = false }
window.scrollTo = () => undefined

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  setCsrf(null)
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  window.history.replaceState(null, '', '/')
})
