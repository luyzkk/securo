import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { purchaseQuestions } from '@/lib/api'
import { extractApiError } from '@/lib/api-errors'
import { invalidateFinancialQueries } from '@/lib/invalidate-queries'

const KEY = ['purchase-questions'] as const

/** The category whose new purchases are asked about, and those waiting (ADR 9002). */
export function usePurchaseQuestions() {
  // Read again on every visit: a notice raised in the background opens this list.
  const { data } = useQuery({ queryKey: KEY, queryFn: () => purchaseQuestions.get(), staleTime: 0 })
  return { settings: data, questions: data?.items ?? [] }
}

export function usePurchaseQuestionActions() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const onError = (err: unknown) => toast.error(extractApiError(err, t('common.error')))

  const choose = useMutation({
    mutationFn: (categoryId: string | null) => purchaseQuestions.choose(categoryId),
    onSuccess: (next) => {
      queryClient.setQueryData(KEY, next)
      queryClient.invalidateQueries({ queryKey: ['notifications'] })
    },
    onError,
  })

  const answer = useMutation({
    mutationFn: ({ transactionId, categoryId }: { transactionId: string; categoryId: string }) =>
      purchaseQuestions.answer(transactionId, categoryId),
    onSuccess: () => {
      toast.success(t('purchaseQuestions.answered'))
      invalidateFinancialQueries(queryClient)
    },
    onError,
    // One answered elsewhere is refused: the list catches up either way.
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: KEY })
      queryClient.invalidateQueries({ queryKey: ['notifications'] })
    },
  })

  return { choose, answer }
}
