import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'

import { isKnownApiMessage } from '@/lib/api-error-translations'
import { usePurchaseQuestionActions, usePurchaseQuestions } from '@/hooks/use-purchase-questions'
import { renderWithProviders } from '@/test/utils'

const api = vi.hoisted(() => ({ purchaseQuestions: { get: vi.fn(), choose: vi.fn(), answer: vi.fn() } }))
vi.mock('@/lib/api', () => api)

function Probe() {
  const { questions } = usePurchaseQuestions()
  const { answer } = usePurchaseQuestionActions()
  return (
    <button onClick={() => answer.mutate({ transactionId: 'tx-1', categoryId: 'c-1' })}>{questions.length} waiting</button>
  )
}

it('reads the list again when someone else already answered', async () => {
  api.purchaseQuestions.get.mockResolvedValueOnce({ category_id: 'c', since: '2026-12-29', items: [{}] })
  api.purchaseQuestions.get.mockResolvedValue({ category_id: 'c', since: '2026-12-29', items: [] })
  const detail = 'This purchase is not waiting for an answer'
  api.purchaseQuestions.answer.mockRejectedValue({ response: { status: 404, data: { detail } } })
  renderWithProviders(<Probe />)

  await userEvent.click(await screen.findByText('1 waiting'))

  await waitFor(() => expect(screen.getByText('0 waiting')).toBeInTheDocument())
  expect(isKnownApiMessage(detail)).toBe(true)
})
