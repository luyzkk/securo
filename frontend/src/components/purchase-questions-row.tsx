import { useQuery } from '@tanstack/react-query'
import { MessageCircleQuestion } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { CategorySelect } from '@/components/category-select'
import { Button } from '@/components/ui/button'
import { useDateLocale } from '@/hooks/use-display-locale'
import { usePurchaseQuestionActions, usePurchaseQuestions } from '@/hooks/use-purchase-questions'
import { categories as categoriesApi, categoryGroups as categoryGroupsApi } from '@/lib/api'

/** Which category means "to identify": its new purchases become questions (ADR 9002). */
export function PurchaseQuestionsRow() {
  const { t } = useTranslation()
  const dateLocale = useDateLocale()
  const { settings } = usePurchaseQuestions()
  const { choose } = usePurchaseQuestionActions()
  const { data: categoryList = [] } = useQuery({ queryKey: ['categories'], queryFn: categoriesApi.list })
  const { data: allCategories = [] } = useQuery({
    queryKey: ['categories', 'management'],
    queryFn: categoriesApi.listIncludingHidden,
  })
  const { data: groupList = [] } = useQuery({ queryKey: ['categoryGroups'], queryFn: categoryGroupsApi.list })

  if (!settings) return null

  return (
    <div className="border-t border-border bg-muted/30 px-4 sm:px-5 py-4">
      <div className="flex items-start gap-3">
        <MessageCircleQuestion size={16} className="mt-0.5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 flex-1 space-y-3">
          <div>
            <p id="purchase-questions-setting" className="text-sm font-semibold text-foreground">
              {t('purchaseQuestions.settingTitle')}
            </p>
            <p className="text-xs text-muted-foreground mt-0.5">{t('purchaseQuestions.settingHint')}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <CategorySelect
              value={settings.category_id ?? ''}
              onChange={(value) => choose.mutate(value || null)}
              categories={categoryList}
              groups={groupList}
              currentCategory={allCategories.find((c) => c.id === settings.category_id)}
              placeholder={t('purchaseQuestions.off')}
              disabled={choose.isPending}
              labelledBy="purchase-questions-setting"
              className="h-8 w-64 max-w-full"
            />
            {settings.category_id && (
              <Button size="sm" variant="ghost" className="h-8" disabled={choose.isPending} onClick={() => choose.mutate(null)}>
                {t('purchaseQuestions.turnOff')}
              </Button>
            )}
          </div>
          {settings.since && (
            <p className="text-xs text-muted-foreground">
              {t('purchaseQuestions.since', {
                date: new Date(`${settings.since}T00:00:00`).toLocaleDateString(dateLocale),
              })}
            </p>
          )}
        </div>
      </div>
    </div>
  )
}
