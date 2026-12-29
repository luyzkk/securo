import { createContext } from 'react'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { PurchaseQuestionsQueue } from '@/components/purchase-questions-queue'
import { renderWithProviders, t } from '@/test/utils'

const api = vi.hoisted(() => ({
  purchaseQuestions: { get: vi.fn(), choose: vi.fn(), answer: vi.fn() },
  categories: { list: vi.fn() },
  categoryGroups: { list: vi.fn() },
}))

vi.mock('@/lib/api', () => api)
vi.mock('@/hooks/use-display-locale', () => ({ useDisplayLocale: () => 'en-US', useDateLocale: () => 'en-US' }))
vi.mock('@/hooks/use-privacy-mode', () => ({ usePrivacyMode: () => ({ mask: (v: string) => v, privacyMode: false, MASK: '••••' }) }))
vi.mock('@/contexts/workspace-context', () => ({
  WorkspaceContext: createContext<{ canWrite: boolean } | undefined>({ canWrite: true }),
}))

const category = (id: string, name: string) => ({
  id, user_id: 'u', name, icon: 'circle-help', color: '#6b7280', group_id: null,
  is_system: false, is_hidden: false, treat_as_transfer: false, is_ignored: false,
})

const waiting = {
  category_id: 'c-asking',
  since: '2026-12-29',
  items: [
    { transaction_id: 'tx-1', description: 'Wallet*Someone', date: '2026-12-30', amount: '33.34', currency: 'USD', installments: 3 },
  ],
}

beforeEach(() => {
  vi.clearAllMocks()
  api.purchaseQuestions.get.mockResolvedValue(waiting)
  api.purchaseQuestions.answer.mockResolvedValue({ changed: 3 })
  api.categories.list.mockResolvedValue([category('c-asking', 'To identify'), category('c-food', 'Groceries')])
  api.categoryGroups.list.mockResolvedValue([])
})

describe('purchases waiting to be identified', () => {
  it('files a purchase under the category picked for it', async () => {
    const user = userEvent.setup()
    renderWithProviders(<PurchaseQuestionsQueue canWrite />)

    expect(await screen.findByText('3x $33.34')).toBeInTheDocument()
    expect(screen.getByText('12/30/2026 · Wallet*Someone')).toBeInTheDocument()
    const save = screen.getByRole('button', { name: t('common.save') })
    expect(save).toBeDisabled()

    await user.click(screen.getByRole('button', { name: /3x \$33\.34/ }))
    await user.click(await screen.findByText('Groceries'))
    // The category that asks would leave the question open.
    expect(screen.queryByText('To identify')).not.toBeInTheDocument()
    api.purchaseQuestions.get.mockResolvedValue({ ...waiting, items: [] })
    await user.click(save)

    expect(api.purchaseQuestions.answer).toHaveBeenCalledWith('tx-1', 'c-food')
    await waitFor(() => expect(screen.queryByText('3x $33.34')).not.toBeInTheDocument())
  })

  it('shows a viewer the purchases and no way to answer', async () => {
    renderWithProviders(<PurchaseQuestionsQueue canWrite={false} />)

    expect(await screen.findByText('3x $33.34')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('shows nothing when no purchase waits', async () => {
    api.purchaseQuestions.get.mockResolvedValue({ category_id: null, since: null, items: [] })
    const { container } = renderWithProviders(<PurchaseQuestionsQueue canWrite />)

    await waitFor(() => expect(api.purchaseQuestions.get).toHaveBeenCalled())
    expect(container.querySelector('section')).toBeNull()
  })
})
