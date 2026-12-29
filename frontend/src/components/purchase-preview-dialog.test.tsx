import { screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { PurchasePreviewDialog } from '@/components/purchase-preview-dialog'
import { formatCurrency } from '@/lib/format'
import { renderWithProviders, t } from '@/test/utils'

const api = vi.hoisted(() => ({
  accounts: { list: vi.fn() },
  dashboard: { purchasePreview: vi.fn() },
}))
vi.mock('@/lib/api', () => api)
vi.mock('@/hooks/use-display-locale', () => ({ useDisplayLocale: () => 'en-US', useDateLocale: () => 'en-US' }))
vi.mock('@/hooks/use-privacy-mode', () => ({ usePrivacyMode: () => ({ mask: (v: string) => v, privacyMode: false, MASK: '••••' }) }))

const usd = (value: number) => formatCurrency(value, 'USD', 'en-US')
const month = (on: string, before: string, cost: string, after: string, has_income = true) => ({ month: on, before, cost, after, has_income })
const preview = (months: ReturnType<typeof month>[], later: { later_cost: string; last_month: string } = { later_cost: '0', last_month: '2027-02-01' }) => ({
  currency: 'USD', months, ...later,
})

const open = () => renderWithProviders(<PurchasePreviewDialog open onOpenChange={() => {}} currency="USD" />)
const amount = () => screen.getByLabelText(`${t('purchasePreview.amount')} (USD)`)
const installments = () => screen.getByLabelText(t('purchasePreview.installments'))
const payment = () => screen.getByLabelText(t('purchasePreview.payment'))
const pay = async (user: ReturnType<typeof open>['user'], value: string) => {
  await waitFor(() => expect(payment()).toBeEnabled())
  await user.selectOptions(payment(), value)
}
const see = () => screen.getByRole('button', { name: t('purchasePreview.see') })

beforeEach(() => {
  vi.clearAllMocks()
  api.accounts.list.mockResolvedValue([
    { id: 'card-1', name: 'Blue card', display_name: null, type: 'credit_card' },
    { id: 'bank-1', name: 'Everyday', display_name: null, type: 'checking' },
  ])
  api.dashboard.purchasePreview.mockResolvedValue(preview([
    month('2027-01-01', '500.00', '100.00', '400.00'),
    month('2027-02-01', '150.00', '100.00', '50.00'),
  ]))
})

describe('PurchasePreviewDialog', () => {
  it('shows each month without and with the purchase, and names the tightest one', async () => {
    const { user } = open()
    await user.type(amount(), '1,200.50')
    await user.clear(installments())
    await user.type(installments(), '3')
    await screen.findByRole('option', { name: 'Blue card' })
    await pay(user, 'card-1')
    await user.click(see())

    expect(await screen.findByText(t('purchasePreview.fits', { month: 'February 2027', amount: usd(50) }))).toBeInTheDocument()
    expect(api.dashboard.purchasePreview).toHaveBeenCalledWith({ amount: '1200.50', installments: 3, account_id: 'card-1' })
    const january = screen.getByRole('row', { name: /January 2027/ })
    expect(within(january).getByText(usd(500))).toBeInTheDocument()
    expect(within(january).getByText(usd(400))).toBeInTheDocument()
  })

  it('says which month ends short, and by how much', async () => {
    api.dashboard.purchasePreview.mockResolvedValue(preview([
      month('2027-01-01', '500.00', '600.00', '-100.00'),
      month('2027-02-01', '300.00', '600.00', '-300.00'),
    ]))
    const { user } = open()
    await user.type(amount(), '1200')
    await pay(user, 'now')
    await user.click(see())

    expect(await screen.findByText(t('purchasePreview.short', { month: 'February 2027', amount: usd(300) }))).toBeInTheDocument()
    expect(api.dashboard.purchasePreview).toHaveBeenCalledWith({ amount: '1200.00', installments: 1, account_id: undefined })
  })

  it('does not call a month without expected income short', async () => {
    api.dashboard.purchasePreview.mockResolvedValue(preview([
      month('2027-01-01', '500.00', '100.00', '400.00'),
      month('2027-02-01', '-80.00', '100.00', '-180.00', false),
    ]))
    const { user } = open()
    await user.type(amount(), '200')
    await pay(user, 'now')
    await user.click(see())

    expect(await screen.findByText(t('purchasePreview.fits', { month: 'January 2027', amount: usd(400) }))).toBeInTheDocument()
    expect(screen.getByText(t('purchasePreview.noIncome'))).toBeInTheDocument()
  })

  it('judges nothing when no month listed has expected income', async () => {
    api.dashboard.purchasePreview.mockResolvedValue(preview([month('2027-02-01', '-80.00', '100.00', '-180.00', false)]))
    const { user } = open()
    await user.type(amount(), '100')
    await pay(user, 'now')
    await user.click(see())

    expect(await screen.findByRole('status')).toHaveTextContent(t('purchasePreview.noIncome'))
  })

  it('does not pass for having no cards when they fail to load', async () => {
    api.accounts.list.mockRejectedValueOnce(new Error('500'))
    const { user } = open()
    expect(await screen.findByRole('alert')).toHaveTextContent(t('purchasePreview.cardsFailed'))
    expect(payment()).toBeDisabled()

    await user.click(screen.getByRole('button', { name: t('common.retry') }))
    expect(await screen.findByRole('option', { name: 'Blue card' })).toBeInTheDocument()
    expect(payment()).toBeEnabled()
  })

  it('says what is still to pay after the months listed', async () => {
    api.dashboard.purchasePreview.mockResolvedValue(
      preview([month('2027-01-01', '500.00', '100.00', '400.00')], { later_cost: '200.00', last_month: '2028-02-01' }),
    )
    const { user } = open()
    await user.type(amount(), '1400')
    await pay(user, 'now')
    await user.click(see())

    expect(await screen.findByText(t('purchasePreview.later', { month: 'February 2028', amount: usd(200) }))).toBeInTheDocument()
  })

  it('asks for the price and the payment before answering', async () => {
    const { user } = open()
    expect(see()).toBeDisabled()
    await user.type(amount(), '10')
    expect(see()).toBeDisabled()
    await pay(user, 'now')
    expect(see()).toBeEnabled()
    await user.clear(installments())
    expect(see()).toBeDisabled()
  })

  it('takes the answer away when the purchase changes, so it never answers another one', async () => {
    const { user } = open()
    await user.type(amount(), '200')
    await pay(user, 'now')
    await user.click(see())
    await screen.findByRole('table')
    await user.type(amount(), '0')

    await waitFor(() => expect(screen.queryByRole('table')).not.toBeInTheDocument())
    expect(api.dashboard.purchasePreview).toHaveBeenCalledTimes(1)
  })

  it('says so when the answer fails to load, and tries again', async () => {
    api.dashboard.purchasePreview.mockRejectedValueOnce(new Error('500'))
    const { user } = open()
    await user.type(amount(), '200')
    await pay(user, 'now')
    await user.click(see())
    expect(await screen.findByRole('alert')).toHaveTextContent(t('purchasePreview.failed'))

    await user.click(see())
    expect(await screen.findByRole('table')).toBeInTheDocument()
  })
})
