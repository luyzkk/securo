import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Check } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { CategorySelect } from '@/components/category-select'
import { Button } from '@/components/ui/button'
import { useDateLocale, useDisplayLocale } from '@/hooks/use-display-locale'
import { usePrivacyMode } from '@/hooks/use-privacy-mode'
import { usePurchaseQuestionActions, usePurchaseQuestions } from '@/hooks/use-purchase-questions'
import { categories as categoriesApi, categoryGroups as categoryGroupsApi } from '@/lib/api'
import { formatCurrency } from '@/lib/format'
import { inInstallments } from '@/lib/notification-text'

/** Purchases the bank does not name, each waiting for someone to say what it was (ADR 9002). */
export function PurchaseQuestionsQueue({ canWrite }: { canWrite: boolean }) {
  const { t } = useTranslation()
  const locale = useDisplayLocale()
  const dateLocale = useDateLocale()
  const { mask } = usePrivacyMode()
  const { settings, questions } = usePurchaseQuestions()
  const { answer } = usePurchaseQuestionActions()
  const [choices, setChoices] = useState<Record<string, string>>({})
  const editable = canWrite && questions.length > 0
  const { data: categoryList = [] } = useQuery({
    queryKey: ['categories'],
    queryFn: categoriesApi.list,
    enabled: editable,
  })
  const { data: groupList = [] } = useQuery({
    queryKey: ['categoryGroups'],
    queryFn: categoryGroupsApi.list,
    enabled: editable,
  })

  if (questions.length === 0) return null

  // The category that asks is not an answer.
  const answers = categoryList.filter((c) => c.id !== settings?.category_id)
  const groups = groupList.map((group) => ({
    ...group,
    categories: group.categories.filter((c) => c.id !== settings?.category_id),
  }))

  return (
    <section
      aria-labelledby="purchase-questions-title"
      className="bg-card rounded-xl border border-border shadow-sm overflow-hidden mb-6"
    >
      <div className="px-4 sm:px-5 py-4 border-b border-border">
        <h2 id="purchase-questions-title" className="text-sm font-semibold text-foreground">
          {t('purchaseQuestions.title')}
        </h2>
        <p className="text-xs text-muted-foreground mt-0.5">{t('purchaseQuestions.hint')}</p>
      </div>
      <ul className="divide-y divide-border">
        {questions.map((item) => {
          const id = item.transaction_id
          const amount = inInstallments(
            mask(formatCurrency(Number(item.amount), item.currency, locale)),
            item.installments,
          )
          const day = new Date(`${item.date}T00:00:00`).toLocaleDateString(dateLocale)
          return (
            <li key={id} className="px-4 sm:px-5 py-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
              <div className="flex-1 min-w-[12rem]">
                <p className="text-sm font-bold tabular-nums text-foreground">{amount}</p>
                <p className="text-xs text-muted-foreground mt-0.5 break-words">{`${day} · ${item.description}`}</p>
              </div>
              {canWrite && (
                <div className="flex items-center gap-2 ms-auto">
                  <span id={`purchase-${id}`} className="sr-only">
                    {t('purchaseQuestions.categoryFor', { amount, date: day })}
                  </span>
                  <CategorySelect
                    value={choices[id] ?? ''}
                    onChange={(value) => setChoices((current) => ({ ...current, [id]: value }))}
                    categories={answers}
                    groups={groups}
                    placeholder={t('purchaseQuestions.pick')}
                    disabled={answer.isPending}
                    labelledBy={`purchase-${id}`}
                    creatable
                    className="h-8 w-48 text-xs"
                  />
                  <Button
                    size="sm"
                    className="h-8 gap-1"
                    disabled={!choices[id] || answer.isPending}
                    onClick={() => answer.mutate({ transactionId: id, categoryId: choices[id] })}
                  >
                    <Check size={13} aria-hidden />
                    {t('common.save')}
                  </Button>
                </div>
              )}
            </li>
          )
        })}
      </ul>
    </section>
  )
}
