import { describe, expect, it } from 'vitest'

import { readPurchasePrice } from '@/lib/purchase-price'

describe('readPurchasePrice', () => {
  it('reads the price the way the person writes numbers', () => {
    expect(readPurchasePrice('1.200,50', '3', 'pt-BR')).toEqual({ price: '1200.50', count: 3, valid: true })
    expect(readPurchasePrice('1,200.50', '3', 'en-US')).toEqual({ price: '1200.50', count: 3, valid: true })
  })

  it.each([
    ['', '1'], ['0', '1'], ['abc', '1'], ['10', ''], ['10', '0'], ['10', '1.5'], ['10', '361'],
  ])('refuses %j in %j installments', (amount, installments) => {
    expect(readPurchasePrice(amount, installments, 'en-US').valid).toBe(false)
  })
})
