import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Skeleton } from '@/components/ui/skeleton'
import { useDateLocale, useDisplayLocale } from '@/hooks/use-display-locale'
import { usePrivacyMode } from '@/hooks/use-privacy-mode'
import { getAccountName, sortAccountsByDisplayName } from '@/lib/account-utils'
import { accounts as accountsApi, dashboard } from '@/lib/api'
import { formatCurrency, parseAmountInput } from '@/lib/format'
import { monthLabel } from '@/lib/month-utils'
import { cn } from '@/lib/utils'
import type { PurchasePreview, PurchasePreviewRequest } from '@/types'

const PAID_NOW = 'now'
const MAX_INSTALLMENTS = 360

/** What a purchase would leave in each month, before making it (ADR 9003). Nothing is saved. */
export function PurchasePreviewDialog({ open, onOpenChange, currency }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The currency the months are shown in, and so the one the price is read in. */
  currency: string
}) {
  const { t } = useTranslation()
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('purchasePreview.open')}</DialogTitle>
          <DialogDescription>{t('purchasePreview.description')}</DialogDescription>
        </DialogHeader>
        <PurchasePreviewForm currency={currency} />
      </DialogContent>
    </Dialog>
  )
}

function PurchasePreviewForm({ currency }: { currency: string }) {
  const { t } = useTranslation()
  const locale = useDisplayLocale()
  const [amount, setAmount] = useState('')
  const [installments, setInstallments] = useState('1')
  const [payment, setPayment] = useState('')
  const [asked, setAsked] = useState<PurchasePreviewRequest | null>(null)

  const accountList = useQuery({ queryKey: ['accounts'], queryFn: () => accountsApi.list() })
  const cards = sortAccountsByDisplayName((accountList.data ?? []).filter((account) => account.type === 'credit_card'))
  const answer = useQuery({
    queryKey: ['dashboard', 'purchase-preview', asked],
    queryFn: asked ? () => dashboard.purchasePreview(asked) : undefined,
    enabled: asked !== null,
  })

  const price = (parseAmountInput(amount, locale) ?? 0).toFixed(2)
  const count = Number(installments)
  const ready = Number(price) > 0 && Number.isInteger(count) && count >= 1 && count <= MAX_INSTALLMENTS && payment !== ''

  // An answer on screen is always for the purchase typed above it.
  const change = (set: (value: string) => void) => (event: { target: { value: string } }) => {
    set(event.target.value)
    setAsked(null)
  }

  function see(event: FormEvent) {
    event.preventDefault()
    if (!ready) return
    if (asked) void answer.refetch()
    else setAsked({ amount: price, installments: count, account_id: payment === PAID_NOW ? undefined : payment })
  }

  return (
    <div className="space-y-4">
      <form onSubmit={see} className="space-y-4">
        <div className="grid grid-cols-[1fr_7rem] gap-3">
          <div className="space-y-2">
            <Label htmlFor="purchase-preview-amount">{`${t('purchasePreview.amount')} (${currency})`}</Label>
            <Input
              id="purchase-preview-amount"
              inputMode="decimal"
              autoComplete="off"
              value={amount}
              onChange={change(setAmount)}
              aria-describedby="purchase-preview-amount-hint"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="purchase-preview-installments">{t('purchasePreview.installments')}</Label>
            <Input
              id="purchase-preview-installments"
              type="number"
              min={1}
              max={MAX_INSTALLMENTS}
              value={installments}
              onChange={change(setInstallments)}
            />
          </div>
          <p id="purchase-preview-amount-hint" className="col-span-2 -mt-1 text-xs text-muted-foreground">
            {t('purchasePreview.amountHint')}
          </p>
        </div>
        <div className="space-y-2">
          <Label htmlFor="purchase-preview-payment">{t('purchasePreview.payment')}</Label>
          <select
            id="purchase-preview-payment"
            className="w-full border border-border rounded-md px-3 py-2 text-sm bg-card h-9 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-ring/30 focus-visible:ring-[2px]"
            value={payment}
            onChange={change(setPayment)}
            // Without the cards, a card purchase would be answered as paid today.
            disabled={!accountList.data}
          >
            <option value="" disabled>{t('purchasePreview.choosePayment')}</option>
            {cards.map((card) => (
              <option key={card.id} value={card.id}>{getAccountName(card)}</option>
            ))}
            <option value={PAID_NOW}>{t('purchasePreview.payNow')}</option>
          </select>
          {accountList.isError && !accountList.data && (
            <div role="alert" className="flex items-center justify-between gap-2 text-sm text-muted-foreground">
              {t('purchasePreview.cardsFailed')}
              <Button type="button" variant="outline" size="sm" onClick={() => void accountList.refetch()}>{t('common.retry')}</Button>
            </div>
          )}
        </div>
        <Button type="submit" className="w-full" disabled={!ready || answer.isFetching}>{t('purchasePreview.see')}</Button>
      </form>
      {answer.isFetching ? (
        <Skeleton className="h-32 w-full" />
      ) : answer.isError ? (
        <p role="alert" className="text-sm text-rose-500">{t('purchasePreview.failed')}</p>
      ) : asked && answer.data ? (
        <Answer preview={answer.data} />
      ) : null}
    </div>
  )
}

function Answer({ preview }: { preview: PurchasePreview }) {
  const { t } = useTranslation()
  const locale = useDisplayLocale()
  const dateLocale = useDateLocale()
  const { mask } = usePrivacyMode()
  const money = (value: number | string) => mask(formatCurrency(Number(value), preview.currency, locale))
  const nameOf = (month: string) => monthLabel(month.slice(0, 7), dateLocale)

  const [tightest] = preview.months
    .filter((row) => row.has_income)
    .sort((a, b) => Number(a.after) - Number(b.after))
  const short = tightest !== undefined && Number(tightest.after) < 0

  return (
    <div className="space-y-3 border-t border-border pt-4">
      <p role="status" className={cn('text-sm font-semibold first-letter:uppercase', short ? 'text-rose-500' : 'text-foreground')}>
        {tightest === undefined
          ? t('purchasePreview.noIncome')
          : t(short ? 'purchasePreview.short' : 'purchasePreview.fits', {
              month: nameOf(tightest.month),
              amount: money(Math.abs(Number(tightest.after))),
            })}
      </p>
      {Number(preview.later_cost) > 0 && (
        <p className="text-xs text-muted-foreground">
          {t('purchasePreview.later', { month: nameOf(preview.last_month), amount: money(preview.later_cost) })}
        </p>
      )}
      <table className="w-full text-sm">
        <thead className="text-xs text-muted-foreground">
          <tr>
            <th scope="col" className="pb-2 text-start font-normal">{t('purchasePreview.month')}</th>
            <th scope="col" className="pb-2 text-end font-normal">{t('purchasePreview.before')}</th>
            <th scope="col" className="pb-2 text-end font-normal">{t('purchasePreview.after')}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border border-t border-border">
          {preview.months.map((row) => (
            <tr key={row.month}>
              <th scope="row" className="py-2 pe-2 text-start font-normal">
                <span className="block first-letter:uppercase">{nameOf(row.month)}</span>
                <span className="block text-xs text-muted-foreground"><span dir="ltr">-{money(row.cost)}</span></span>
                {!row.has_income && <span className="block text-xs text-muted-foreground">{t('purchasePreview.noIncome')}</span>}
              </th>
              <td className="py-2 text-end tabular-nums text-muted-foreground"><span dir="ltr">{money(row.before)}</span></td>
              <td className={cn('py-2 ps-2 text-end font-semibold tabular-nums', Number(row.after) < 0 ? 'text-rose-500' : 'text-foreground')}>
                <span dir="ltr">{money(row.after)}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs text-muted-foreground">{t('purchasePreview.basis')}</p>
    </div>
  )
}
