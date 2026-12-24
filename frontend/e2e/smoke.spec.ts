import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import { CHECKS } from '../src/test/checks'
import { StubServer } from '../src/test/server'

for (const { name, path, routes, heading, shows } of CHECKS) {
  test(name, async ({ page }) => {
    const server = new StubServer(routes)
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    // Chromium also logs refused requests here. The page's handling of those is what is tested.
    page.on('console', message => { if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) errors.push(message.text()) })
    await page.route('**/api/v1/**', async route => {
      const request = route.request()
      const answer = await server.answer(request.method(), request.url(), request.postData(), request.headers())
      await route.fulfill({ status: answer.status, headers: answer.headers, contentType: 'application/json', body: JSON.stringify(answer.body) })
    })

    await page.goto(path)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(heading)
    await expect(page.getByText(shows, { exact: true }).first()).toBeAttached()

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(overflow, 'the page must not scroll sideways').toBeLessThanOrEqual(0)
    const { violations } = await new AxeBuilder({ page }).analyze()
    expect(violations.map(item => `${item.id}: ${item.nodes.map(node => node.target.join(' ')).join(', ')}`)).toEqual([])
    expect(server.unknown, 'requests no stub describes').toEqual([])
    expect(errors).toEqual([])
  })
}
