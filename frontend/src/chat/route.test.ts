import { describe, expect, it } from 'vitest'
import { choose, mentioned } from './route'

const TRACE = `Checkout dies:
Traceback (most recent call last):
  File "/home/me/shop/app/orders.py", line 12, in create_order
    total = price * count
TypeError: unsupported operand`

describe('Auto', () => {
  it.each([
    ['How is the retry limit decided?', 'ask'],
    ['Where are errors handled?', 'ask'],
    ['What does create_order do?', 'ask'],
    ['Why is checkout slow?', 'investigate'],
    ['The import fails for large files', 'investigate'],
    ['Fix the crash in the importer', 'investigate'],
    [TRACE, 'investigate'],
    ['Fix the typo in the readme', 'plan'],
    ['Please add a retry limit to payments', 'plan'],
    ['Can you rename create_order to place_order', 'plan'],
    ['What breaks if I change create_order?', 'impact'],
    ['What depends on app/orders.py?', 'impact'],
    ['Is it safe to remove the notify parameter?', 'impact'],
    ['diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b', 'impact'],
    ['Review my latest changes', 'review'],
  ])('%s', (message, mode) => expect(choose(message, true).mode).toBe(mode))

  it('reads the code instead of asking when no model is set up, and says so', () => {
    expect(choose('How is the retry limit decided?', false)).toMatchObject({ mode: 'investigate', why: expect.stringContaining('needs a model') })
  })
})

it('finds the files and names of an error message', () => {
  expect(mentioned(TRACE, '/home/me/shop')).toEqual({ locators: ['app/orders.py'], names: ['create_order', 'TypeError'] })
  expect(mentioned('Compare `charge` with OrderService in src/pay.ts')).toEqual({ locators: ['src/pay.ts'], names: ['charge', 'OrderService'] })
  expect(mentioned('How does it start?')).toEqual({ locators: [], names: [] })
})
