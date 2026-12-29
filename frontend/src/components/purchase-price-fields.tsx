import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { MAX_INSTALLMENTS } from '@/lib/purchase-price'

type Change = (event: { target: { value: string } }) => void

/** The whole price of a purchase and in how many installments. */
export function PurchasePriceFields({ currency, amount, installments, onAmount, onInstallments }: {
  currency: string
  amount: string
  installments: string
  onAmount: Change
  onInstallments: Change
}) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <div className="grid grid-cols-[1fr_7rem] gap-3">
      <div className="space-y-2">
        <Label htmlFor={`${id}-amount`}>{`${t('purchasePreview.amount')} (${currency})`}</Label>
        <Input
          id={`${id}-amount`}
          inputMode="decimal"
          autoComplete="off"
          value={amount}
          onChange={onAmount}
          aria-describedby={`${id}-hint`}
        />
      </div>
      <div className="space-y-2">
        <Label htmlFor={`${id}-installments`}>{t('purchasePreview.installments')}</Label>
        <Input
          id={`${id}-installments`}
          type="number"
          min={1}
          max={MAX_INSTALLMENTS}
          value={installments}
          onChange={onInstallments}
        />
      </div>
      <p id={`${id}-hint`} className="col-span-2 -mt-1 text-xs text-muted-foreground">
        {t('purchasePreview.amountHint')}
      </p>
    </div>
  )
}
