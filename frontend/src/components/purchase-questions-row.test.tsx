import { createContext } from 'react'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'

import { PurchaseQuestionsRow } from '@/components/purchase-questions-row'
import { renderWithProviders, t } from '@/test/utils'

const api = vi.hoisted(() => ({
  purchaseQuestions: { get: vi.fn(), choose: vi.fn(), answer: vi.fn() },
  categories: { list: vi.fn(), listIncludingHidden: vi.fn() },
  categoryGroups: { list: vi.fn() },
}))

vi.mock('@/lib/api', () => api)
vi.mock('@/hooks/use-display-locale', () => ({ useDateLocale: () => 'en-US' }))
vi.mock('@/contexts/workspace-context', () => ({
  WorkspaceContext: createContext<{ canWrite: boolean } | undefined>({ canWrite: true }),
}))

const asking = {
  id: 'c-asking', user_id: 'u', name: 'To identify', icon: 'circle-help', color: '#6b7280', group_id: null,
  is_system: false, is_hidden: false, treat_as_transfer: false, is_ignored: false,
}

beforeEach(() => {
  api.categoryGroups.list.mockResolvedValue([])
  api.categories.list.mockResolvedValue([asking])
  api.categories.listIncludingHidden.mockResolvedValue([asking])
})

it('names the category that asks even when it is hidden', async () => {
  api.purchaseQuestions.get.mockResolvedValue({ category_id: 'c-asking', since: '2026-12-29', items: [] })
  api.categories.list.mockResolvedValue([])
  api.categories.listIncludingHidden.mockResolvedValue([{ ...asking, is_hidden: true }])
  renderWithProviders(<PurchaseQuestionsRow />)

  expect(await screen.findByRole('button', { name: /To identify/ })).toBeInTheDocument()
})

it('starts off, asks about the category picked, and turns off again', async () => {
  const user = userEvent.setup()
  const off = { category_id: null, since: null, items: [] }
  api.purchaseQuestions.get.mockResolvedValue(off)
  api.purchaseQuestions.choose.mockImplementation(async (id: string | null) =>
    id ? { category_id: id, since: '2026-12-29', items: [] } : off,
  )
  renderWithProviders(<PurchaseQuestionsRow />)

  await user.click(await screen.findByRole('button', { name: new RegExp(t('purchaseQuestions.off')) }))
  await user.click(await screen.findByText('To identify'))
  expect(api.purchaseQuestions.choose).toHaveBeenLastCalledWith('c-asking')
  expect(await screen.findByText(t('purchaseQuestions.since', { date: '12/29/2026' }))).toBeInTheDocument()

  await user.click(screen.getByRole('button', { name: t('purchaseQuestions.turnOff') }))
  expect(api.purchaseQuestions.choose).toHaveBeenLastCalledWith(null)
  await waitFor(() =>
    expect(screen.queryByRole('button', { name: t('purchaseQuestions.turnOff') })).not.toBeInTheDocument(),
  )
})
