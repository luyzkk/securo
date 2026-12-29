import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { PurchasePriceFields } from '@/components/purchase-price-fields'
import { renderWithProviders, t } from '@/test/utils'

describe('PurchasePriceFields', () => {
  it('names the currency, explains the price and hands over what is typed', async () => {
    const onAmount = vi.fn()
    const onInstallments = vi.fn()
    const { user } = renderWithProviders(
      <PurchasePriceFields currency="USD" amount="" installments="1" onAmount={(e) => onAmount(e.target.value)} onInstallments={(e) => onInstallments(e.target.value)} />,
    )

    const amount = screen.getByLabelText(`${t('purchasePreview.amount')} (USD)`)
    expect(amount).toHaveAccessibleDescription(t('purchasePreview.amountHint'))
    await user.type(amount, '9')
    await user.type(screen.getByLabelText(t('purchasePreview.installments')), '2')

    expect(onAmount).toHaveBeenCalledWith('9')
    expect(onInstallments).toHaveBeenCalledWith('12')
  })
})
