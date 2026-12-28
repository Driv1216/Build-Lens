import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { PROJECT, askResponse, contextResponse, embeddings, generationStatus } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse } from '../../test/server'

const ask = `/p/${PROJECT}/ask`
const S = '/projects/:project/snapshots/:snapshot'

async function put(question: string) {
  await userEvent.type(await screen.findByLabelText('Question'), question)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
  await userEvent.click(screen.getByRole('button', { name: 'Ask' }))
}

describe('Ask', () => {
  it('uses only what is installed, numbers citations by appearance, and opens them beside the answer', async () => {
    const { server } = renderApp(ask, { [`POST ${S}/ask`]: askResponse })
    await put('Where are orders stored?')
    const text = await screen.findByText(/Orders are stored in the orders table/)
    expect(text.closest('.model-text')).toHaveTextContent('Model interpretation')
    expect(server.called('POST', /\/ask$/)[0].body).toEqual({ question: 'Where are orders stored?', retrieval_mode: 'lexical', ranking_policy: 'retrieval_order', filters: {} })
    const citation = within(text).getByRole('button', { name: 'E1, exhibit from app/orders/models.py lines 12–13' })
    await userEvent.click(citation)
    const rail = (await screen.findByRole('heading', { name: 'Exhibit 1' })).closest('.rail-body') as HTMLElement
    expect(rail).toHaveTextContent('class Order(Base):')
    expect(address()).toContain('evidence=ask%3AE2')
    expect(screen.getByText(/Orders are stored in the orders table/, { selector: 'li p' })).toBeInTheDocument()
  })

  it('marks an inference and keeps the question with the answer while the next one is typed', async () => {
    renderApp(ask, { [`POST ${S}/ask`]: askResponse })
    await put('Where?')
    await screen.findByText('The model marks this as its own inference')
    await userEvent.type(screen.getByLabelText('Question'), ' And who commits?')
    expect(screen.getByText('Where?')).toBeInTheDocument()
    expect(screen.getByText('The question is longer than the local ranking model accepts, so the evidence stayed in retrieval order.')).toBeInTheDocument()
    expect(screen.getByText(/output not measured/)).toBeInTheDocument()
  })

  it('says when the evidence was rebuilt after the answer', async () => {
    let run = 'run-processing'
    const { client } = renderApp(ask, { [`POST ${S}/ask`]: askResponse, [`GET ${S}/embeddings`]: () => ({ ...embeddings, active_processing_run_id: run }) })
    await put('Where?')
    await screen.findByText(/Orders are stored/)
    expect(screen.queryByText('The evidence has changed since this answer.')).toBeNull()
    run = 'run-later'
    await client.invalidateQueries()
    expect(await screen.findByText('The evidence has changed since this answer.')).toBeInTheDocument()
  })

  it('says plainly that nothing was sent when a credential is found', async () => {
    renderApp(ask, { [`POST ${S}/ask`]: refuse(422, 'ASK_SENSITIVE_CONTENT') })
    await put('What is this token?')
    expect(await screen.findByRole('alert')).toHaveTextContent('Nothing was sent.')
  })

  it('shows the server guidance and cannot ask when no provider is set up', async () => {
    renderApp(ask, { 'GET /generation': { ...generationStatus, configured: false, guidance: 'Set BUILDLENS_GENERATION_ENABLED.' } })
    expect(await screen.findByText('Set BUILDLENS_GENERATION_ENABLED.')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Question'), 'Anything')
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
  })
})

describe('Search', () => {
  const search = `/p/${PROJECT}/search`
  it('puts the search in the address and opens a result as an exhibit', async () => {
    const { server } = renderApp(search)
    expect(await screen.findByText(/needs the embedding model, which is not installed/)).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Search for'), 'create order')
    await userEvent.click(within(screen.getByRole('main')).getByRole('button', { name: 'Search' }))
    await userEvent.click(await screen.findByRole('button', { name: 'E1, exhibit from app/orders/service.py lines 41–44' }))
    expect(address()).toContain('q=create+order&mode=lexical')
    const rail = (await screen.findByRole('heading', { name: 'Exhibit 1' })).closest('.rail-body')
    expect(rail).toHaveTextContent('A match does not mean it answers your question.')
    expect(rail).toHaveTextContent('Meaning')
    expect(rail).toHaveTextContent('not searched')
    expect(server.called('POST', /\/search$/)[0].body).toEqual({ mode: 'lexical', query: 'create order', top_k: 10, filters: {} })
  })

  it('assembles the evidence only on request', async () => {
    const { server } = renderApp(`${search}?q=create+order&mode=lexical`, { [`POST ${S}/context`]: contextResponse })
    await userEvent.click(await screen.findByRole('button', { name: 'Assemble the evidence' }))
    expect(await screen.findByText(/2 parts, 520 of 8,000 bytes\./)).toBeInTheDocument()
    expect(screen.getByText('no space was left', { exact: false })).toBeInTheDocument()
    expect(server.called('POST', /\/ask$/)).toHaveLength(0)
  })

  it('explains an exact search that finds nothing, and a missing index', async () => {
    const first = renderApp(`${search}?q=nothing&mode=exact`, { [`POST ${S}/search`]: { requested_mode: 'exact', executed_mode: 'exact', components: {}, returned_count: 0, hits: [] } })
    expect(await screen.findByText('No declared name or path matches exactly.')).toBeInTheDocument()
    first.unmount()
    renderApp(`${search}?q=nothing&mode=exact`, { [`POST ${S}/search`]: refuse(409, 'PROCESSING_REQUIRED', { message: 'Process content first.' }) })
    expect(await screen.findByRole('link', { name: 'Build it in Setup' })).toBeInTheDocument()
  })
})
