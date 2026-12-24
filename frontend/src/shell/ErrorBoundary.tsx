import { Component, type ReactNode } from 'react'
import { Button } from '../ui'

/**
 * Contains one page. The shell stays usable when a page throws or its files fail to load. Key it by
 * the address so moving away recovers.
 */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null }
  static getDerivedStateFromError(error: Error) { return { error } }
  render() {
    const { error } = this.state
    if (!error) return this.props.children
    const missingFile = /dynamically imported module|Importing a module script failed|Failed to fetch/i.test(error.message)
    return <div className="page"><div className="notice notice-fail" role="alert">
      <h1 tabIndex={-1}>This page stopped working</h1>
      <p>{missingFile ? 'Part of the application could not be loaded. It may have been rebuilt since you opened it.' : 'The page could not display what it received. Nothing was changed on the server.'}</p>
      <div className="row">
        <Button onClick={() => window.location.reload()}>Reload the page</Button>
        {missingFile ? null : <Button onClick={() => this.setState({ error: null })}>Try again</Button>}
      </div>
      <details><summary>Technical detail</summary><pre>{error.message}</pre></details>
    </div></div>
  }
}
