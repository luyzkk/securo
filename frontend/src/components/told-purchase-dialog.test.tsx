import { screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ToldPurchaseDialog } from '@/components/told-purchase-dialog'
import { localDateString } from '@/lib/date-utils'
import { formatCurrency } from '@/lib/format'
import { renderWithProviders, t } from '@/test/utils'

const api = vi.hoisted(() => ({
  accounts: { list: vi.fn() },
  categories: { list: vi.fn(), create: vi.fn() },
  categoryGroups: { list: vi.fn() },
  toldPurchases: { list: vi.fn(), tell: vi.fn() },
  transactions: { bulkDelete: vi.fn() },
}))
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('@/lib/api', () => api)
vi.mock('sonner', () => ({ toast }))
vi.mock('@/hooks/use-display-locale', () => ({ useDisplayLocale: () => 'en-US', useDateLocale: () => 'en-US' }))
vi.mock('@/hooks/use-privacy-mode', () => ({ usePrivacyMode: () => ({ mask: (v: string) => v, privacyMode: false, MASK: '••••' }) }))

const usd = (value: number) => formatCurrency(value, 'USD', 'en-US')
const purchase = (extra: object = {}) => ({
  transaction_id: 'tx-1', account_id: 'card-1', category_id: 'cat-1', description: 'Corner shop',
  date: '2026-12-20', amount: '90.00', currency: 'USD', installments: 1, ...extra,
})

const onOpenChange = vi.fn()
const open = () => renderWithProviders(<ToldPurchaseDialog open onOpenChange={onOpenChange} currency="USD" />)
type User = ReturnType<typeof open>['user']
const save = () => screen.getByRole('button', { name: t('toldPurchases.save') })

async function fill(user: User) {
  await user.type(screen.getByLabelText(`${t('purchasePreview.amount')} (USD)`), '87.40')
  await user.type(screen.getByLabelText(t('toldPurchases.what')), 'Corner shop')
  await user.click(screen.getByRole('button', { name: new RegExp(t('transactions.category')) }))
  await user.click(await screen.findByText('Groceries'))
  const payment = screen.getByLabelText(t('toldPurchases.payment'))
  await waitFor(() => expect(payment).toBeEnabled())
  await user.selectOptions(payment, 'card-1')
}

beforeEach(() => {
  vi.clearAllMocks()
  api.accounts.list.mockResolvedValue([
    { id: 'bank-1', name: 'Everyday', display_name: null, type: 'checking', currency: 'USD', is_closed: false, connection_id: null },
    { id: 'card-1', name: 'Blue card', display_name: null, type: 'credit_card', currency: 'USD', is_closed: false, connection_id: 'bank' },
    { id: 'loan-1', name: 'Mortgage', display_name: null, type: 'loan', currency: 'USD', is_closed: false },
    { id: 'old-1', name: 'Old card', display_name: null, type: 'credit_card', currency: 'USD', is_closed: true },
  ])
  api.categories.list.mockResolvedValue([{ id: 'cat-1', name: 'Groceries', icon: 'circle', color: '#000000', group_id: null }])
  api.categoryGroups.list.mockResolvedValue([])
  api.toldPurchases.list.mockResolvedValue([])
  api.toldPurchases.tell.mockResolvedValue({ recorded: true, already_there: [] })
  api.transactions.bulkDelete.mockResolvedValue({ deleted: 1 })
})

describe('ToldPurchaseDialog', () => {
  it('saves the purchase as told and closes', async () => {
    const { user } = open()
    expect(save()).toBeDisabled()
    await fill(user)
    await user.click(save())

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(api.toldPurchases.tell).toHaveBeenCalledWith({
      amount: '87.40', installments: 1, account_id: 'card-1', category_id: 'cat-1', description: 'Corner shop',
      date: localDateString(),
    })
    expect(toast.success).toHaveBeenCalledWith(t('toldPurchases.saved'))
  })

  it('offers the accounts a purchase can be paid from, cards first', async () => {
    open()
    const payment = await screen.findByLabelText(t('toldPurchases.payment'))
    await within(payment).findByRole('option', { name: 'Blue card' })

    expect(within(payment).getAllByRole('option').map((option) => option.textContent)).toEqual([
      t('purchasePreview.choosePayment'), 'Blue card', 'Everyday',
    ])
  })

  it('asks which one it is when the bank already brought a charge like it', async () => {
    api.toldPurchases.tell.mockResolvedValueOnce({
      recorded: false, already_there: [purchase({ transaction_id: 'tx-9', description: 'Wallet*Someone' })],
    })
    const { user } = open()
    await fill(user)
    await user.click(save())

    expect(await screen.findByText(t('toldPurchases.alreadyThere'))).toBeInTheDocument()
    expect(onOpenChange).not.toHaveBeenCalled()
    const charge = screen.getByRole('listitem')
    expect(within(charge).getByText('Wallet*Someone')).toBeInTheDocument()
    expect(within(charge).getByText(usd(90))).toBeInTheDocument()
    await user.click(within(charge).getByRole('button', { name: new RegExp(t('toldPurchases.thisOne')) }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(api.toldPurchases.tell).toHaveBeenLastCalledWith(expect.objectContaining({ transaction_id: 'tx-9' }))
  })

  it('saves another purchase when it is none of them', async () => {
    api.toldPurchases.tell.mockResolvedValueOnce({ recorded: false, already_there: [purchase()] })
    const { user } = open()
    await fill(user)
    await user.click(save())
    await user.click(await screen.findByRole('button', { name: t('toldPurchases.another') }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(api.toldPurchases.tell).toHaveBeenLastCalledWith(expect.objectContaining({ is_new: true }))
  })

  it('drops the charges it showed once the purchase changes', async () => {
    api.toldPurchases.tell.mockResolvedValueOnce({ recorded: false, already_there: [purchase()] })
    const { user } = open()
    await fill(user)
    await user.click(save())
    await screen.findByText(t('toldPurchases.alreadyThere'))
    await user.type(screen.getByLabelText(t('toldPurchases.what')), '!')

    expect(screen.queryByText(t('toldPurchases.alreadyThere'))).not.toBeInTheDocument()
    expect(save()).toBeEnabled()
  })

  it('holds the fields while it saves, so nothing is sent twice', async () => {
    api.toldPurchases.tell.mockReturnValue(new Promise(() => {}))
    const { user } = open()
    await fill(user)
    await user.click(save())

    await waitFor(() => expect(screen.getByLabelText(t('toldPurchases.what'))).toBeDisabled())
    expect(save()).toBeDisabled()
  })

  it('says no charge will join it on an account without a bank connection', async () => {
    const { user } = open()
    await fill(user)
    expect(screen.queryByText(t('toldPurchases.notConnected'))).not.toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText(t('toldPurchases.payment')), 'bank-1')

    expect(screen.getByText(t('toldPurchases.notConnected'))).toBeInTheDocument()
  })

  it('keeps what was typed when saving fails', async () => {
    api.toldPurchases.tell.mockRejectedValue(new Error('500'))
    const { user } = open()
    await fill(user)
    await user.click(save())

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(screen.getByLabelText(t('toldPurchases.what'))).toHaveValue('Corner shop')
    expect(onOpenChange).not.toHaveBeenCalled()
  })

  it('lists the ones waiting for the bank and deletes only the installments still waiting', async () => {
    api.toldPurchases.list.mockResolvedValue([{ ...purchase({ installments: 3 }), transaction_ids: ['tx-1', 'tx-2', 'tx-3'] }])
    const { user } = open()

    const waiting = await screen.findByRole('list', { name: t('toldPurchases.waiting') })
    expect(within(waiting).getByText(`${usd(90)} · 3x`)).toBeInTheDocument()
    await user.click(within(waiting).getByRole('button', { name: t('toldPurchases.remove', { description: 'Corner shop' }) }))
    await user.click(await screen.findByRole('button', { name: t('common.delete') }))

    await waitFor(() => expect(api.transactions.bulkDelete).toHaveBeenCalledWith(['tx-1', 'tx-2', 'tx-3']))
  })

  it('says the accounts failed to load instead of offering none', async () => {
    api.accounts.list.mockRejectedValue(new Error('500'))
    open()

    expect(await screen.findByText(t('toldPurchases.accountsFailed'))).toBeInTheDocument()
  })
})
