import { parseAmountInput } from '@/lib/format'

export const MAX_INSTALLMENTS = 360

/** The price and installments typed, as the API reads them, and whether they are a purchase. */
export function readPurchasePrice(amount: string, installments: string, locale: string) {
  const price = (parseAmountInput(amount, locale) ?? 0).toFixed(2)
  const count = Number(installments)
  return { price, count, valid: Number(price) > 0 && Number.isInteger(count) && count >= 1 && count <= MAX_INSTALLMENTS }
}
