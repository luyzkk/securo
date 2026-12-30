import { useId, useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { CategorySelect } from '@/components/category-select'
import { DeleteConfirmationDialog } from '@/components/delete-confirmation-dialog'
import { PurchasePriceFields } from '@/components/purchase-price-fields'
import { Button } from '@/components/ui/button'
import { DatePickerInput } from '@/components/ui/date-picker-input'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useDateLocale, useDisplayLocale } from '@/hooks/use-display-locale'
import { usePrivacyMode } from '@/hooks/use-privacy-mode'
import { getAccountName, sortAccountsByDisplayName } from '@/lib/account-utils'
import {
  accounts as accountsApi,
  categories as categoriesApi,
  categoryGroups as categoryGroupsApi,
  toldPurchases,
  transactions as transactionsApi,
} from '@/lib/api'
import { extractApiError } from '@/lib/api-errors'
import { localDateString } from '@/lib/date-utils'
import { formatCurrency } from '@/lib/format'
import { invalidateFinancialQueries } from '@/lib/invalidate-queries'
import { readPurchasePrice } from '@/lib/purchase-price'
import type { PurchaseRow, ToldPurchaseRequest, WaitingPurchase } from '@/types'

const NOT_FOR_PURCHASES: string[] = ['loan', 'investment']

/** Tells a purchase before the bank brings it (ADR 9004). */
export function ToldPurchaseDialog({ open, onOpenChange, currency }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Shown until an account is chosen; the price is in the account's own. */
  currency: string
}) {
  const { t } = useTranslation()
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('toldPurchases.open')}</DialogTitle>
          <DialogDescription>{t('toldPurchases.description')}</DialogDescription>
        </DialogHeader>
        <ToldPurchaseForm currency={currency} onSaved={() => onOpenChange(false)} />
        <WaitingForTheBank />
      </DialogContent>
    </Dialog>
  )
}

function ToldPurchaseForm({ currency, onSaved }: { currency: string; onSaved: () => void }) {
  const { t } = useTranslation()
  const locale = useDisplayLocale()
  const queryClient = useQueryClient()
  const id = useId()
  const today = localDateString()
  const [amount, setAmount] = useState('')
  const [installments, setInstallments] = useState('1')
  const [description, setDescription] = useState('')
  const [categoryId, setCategoryId] = useState('')
  const [accountId, setAccountId] = useState('')
  const [date, setDate] = useState(today)

  const accountList = useQuery({ queryKey: ['accounts'], queryFn: () => accountsApi.list() })
  const { data: categoryList = [] } = useQuery({ queryKey: ['categories'], queryFn: categoriesApi.list })
  const { data: groupList = [] } = useQuery({ queryKey: ['categoryGroups'], queryFn: categoryGroupsApi.list })
  const usable = sortAccountsByDisplayName(
    (accountList.data ?? []).filter((account) => !account.is_closed && !NOT_FOR_PURCHASES.includes(account.type)),
  )
  const payments = [
    ...usable.filter((account) => account.type === 'credit_card'),
    ...usable.filter((account) => account.type !== 'credit_card'),
  ]

  const account = payments.find((each) => each.id === accountId)

  const tell = useMutation({
    mutationFn: (purchase: ToldPurchaseRequest) => toldPurchases.tell(purchase),
    onSuccess: ({ recorded }) => {
      if (!recorded) return
      toast.success(t('toldPurchases.saved'))
      invalidateFinancialQueries(queryClient)
      onSaved()
    },
    onError: (error) => toast.error(extractApiError(error, t('common.error'))),
  })
  const alreadyThere = tell.data?.already_there ?? []

  const { price, count, valid } = readPurchasePrice(amount, installments, locale)
  const ahead = date > today
  const ready = valid && description.trim() !== '' && categoryId !== '' && accountId !== '' && date !== '' && !ahead

  // The charges on screen are always for the purchase typed above them.
  const change = (set: (value: string) => void) => (value: string) => {
    set(value)
    tell.reset()
  }
  const typed = (set: (value: string) => void) => (event: { target: { value: string } }) => change(set)(event.target.value)

  const send = (choice: Pick<ToldPurchaseRequest, 'transaction_id' | 'is_new'> = {}) =>
    tell.mutate({
      amount: price, installments: count, account_id: accountId, category_id: categoryId,
      description: description.trim(), date, ...choice,
    })

  function save(event: FormEvent) {
    event.preventDefault()
    if (ready && !tell.isPending && alreadyThere.length === 0) send()
  }

  return (
    <form onSubmit={save}>
      <fieldset disabled={tell.isPending} className="min-w-0 space-y-4">
        <PurchasePriceFields
          currency={account?.currency ?? currency}
          amount={amount}
          installments={installments}
          onAmount={typed(setAmount)}
          onInstallments={typed(setInstallments)}
        />
        <div className="space-y-2">
          <Label htmlFor={`${id}-what`}>{t('toldPurchases.what')}</Label>
          <Input id={`${id}-what`} maxLength={500} autoComplete="off" value={description} onChange={typed(setDescription)} />
        </div>
        <div className="space-y-2">
          <Label id={`${id}-category-label`} htmlFor={`${id}-category`}>{t('transactions.category')}</Label>
          <CategorySelect
            id={`${id}-category`}
            labelledBy={`${id}-category-label`}
            value={categoryId}
            onChange={change(setCategoryId)}
            categories={categoryList}
            groups={groupList}
            creatable
            className="w-full"
          />
        </div>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 sm:gap-3">
          <div className="space-y-2">
            <Label htmlFor={`${id}-payment`}>{t('toldPurchases.payment')}</Label>
            <select
              id={`${id}-payment`}
              className="w-full border border-border rounded-md px-3 py-2 text-sm bg-card h-9 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-ring/30 focus-visible:ring-[2px]"
              value={accountId}
              onChange={typed(setAccountId)}
              disabled={!accountList.data}
            >
              <option value="" disabled>{t('purchasePreview.choosePayment')}</option>
              {payments.map((account) => (
                <option key={account.id} value={account.id}>{getAccountName(account)}</option>
              ))}
            </select>
          </div>
          <div className="space-y-2">
            <Label id={`${id}-date-label`} htmlFor={`${id}-date`}>{t('transactions.date')}</Label>
            <DatePickerInput
              id={`${id}-date`}
              labelledBy={`${id}-date-label`}
              value={date}
              onChange={change(setDate)}
              className="h-9 w-full justify-start"
            />
          </div>
        </div>
        {account && !account.connection_id && (
          <p className="text-xs text-muted-foreground">{t('toldPurchases.notConnected')}</p>
        )}
        {ahead && <p role="alert" className="text-sm text-rose-500">{t('toldPurchases.notAhead')}</p>}
        {accountList.isError && !accountList.data && (
          <div role="alert" className="flex items-center justify-between gap-2 text-sm text-muted-foreground">
            {t('toldPurchases.accountsFailed')}
            <Button type="button" variant="outline" size="sm" onClick={() => void accountList.refetch()}>{t('common.retry')}</Button>
          </div>
        )}
        {alreadyThere.length > 0 ? (
          <div className="space-y-3 border-t border-border pt-4">
            <p role="status" className="text-sm font-semibold">{t('toldPurchases.alreadyThere')}</p>
            <ul className="divide-y divide-border">
              {alreadyThere.map((charge) => (
                <PurchaseLine key={charge.transaction_id} purchase={charge}>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-label={`${t('toldPurchases.thisOne')}: ${charge.description}`}
                    onClick={() => send({ transaction_id: charge.transaction_id })}
                  >
                    {t('toldPurchases.thisOne')}
                  </Button>
                </PurchaseLine>
              ))}
            </ul>
            <Button type="button" variant="outline" className="w-full" onClick={() => send({ is_new: true })}>
              {t('toldPurchases.another')}
            </Button>
          </div>
        ) : (
          <Button type="submit" className="w-full" disabled={!ready}>{t('toldPurchases.save')}</Button>
        )}
      </fieldset>
    </form>
  )
}

function WaitingForTheBank() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [removing, setRemoving] = useState<WaitingPurchase | null>(null)
  const { data: waiting = [] } = useQuery({ queryKey: ['told-purchases'], queryFn: toldPurchases.list, staleTime: 0 })
  const remove = useMutation({
    mutationFn: (purchase: WaitingPurchase) => transactionsApi.bulkDelete(purchase.transaction_ids),
    onSuccess: () => setRemoving(null),
    onError: (error) => toast.error(extractApiError(error, t('common.error'))),
    onSettled: () => invalidateFinancialQueries(queryClient),
  })

  if (waiting.length === 0) return null
  return (
    <section className="space-y-2 border-t border-border pt-4">
      <h3 className="text-sm font-semibold">{t('toldPurchases.waiting')}</h3>
      <p className="text-xs text-muted-foreground">{t('toldPurchases.waitingHint')}</p>
      <ul className="divide-y divide-border" aria-label={t('toldPurchases.waiting')}>
        {waiting.map((purchase) => (
          <PurchaseLine key={purchase.transaction_id} purchase={purchase}>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label={t('toldPurchases.remove', { description: purchase.description })}
              onClick={() => setRemoving(purchase)}
            >
              <Trash2 size={16} aria-hidden />
            </Button>
          </PurchaseLine>
        ))}
      </ul>
      <DeleteConfirmationDialog
        open={removing !== null}
        title={t('toldPurchases.removeTitle')}
        description={t('toldPurchases.removeHint')}
        isPending={remove.isPending}
        onClose={() => setRemoving(null)}
        onConfirm={() => removing && remove.mutate(removing)}
      />
    </section>
  )
}

function PurchaseLine({ purchase, children }: { purchase: PurchaseRow; children: ReactNode }) {
  const locale = useDisplayLocale()
  const dateLocale = useDateLocale()
  const { mask } = usePrivacyMode()
  const price = mask(formatCurrency(Number(purchase.amount), purchase.currency, locale))
  return (
    <li className="flex items-center justify-between gap-3 py-2">
      <div className="min-w-0">
        <p className="truncate text-sm">{purchase.description}</p>
        <p className="text-xs text-muted-foreground">
          <span dir="ltr" className="tabular-nums">{purchase.installments > 1 ? `${price} · ${purchase.installments}x` : price}</span>
          {' · '}
          <span>{new Date(`${purchase.date}T00:00:00`).toLocaleDateString(dateLocale)}</span>
        </p>
      </div>
      {children}
    </li>
  )
}
