import { beforeAll, describe, expect, it } from 'vitest'

import i18next, { type TFunction } from 'i18next'

import { describeNotification, notificationTarget } from '@/lib/notification-text'
import en from '@/locales/en.json'
import ptBR from '@/locales/pt-BR.json'
import type { AppNotification } from '@/types'

it('tells an account closing with its day and sends it to the backups', () => {
  const item = {
    id: 'n',
    notified_at: '2026-11-29T10:00:00Z',
    read_at: null,
    resolved_at: null,
    kind: 'account_closing',
    data: { closing_on: '2026-12-31' },
  } as AppNotification
  const t = ((key: string, values?: Record<string, string>) => `${key}${values?.date ? ` ${values.date}` : ''}`) as TFunction
  const text = describeNotification(item, { t, date: (iso) => `day ${iso}`, money: (a) => a })
  expect(text).toEqual({ title: 'accountClosing.title day 2026-12-31', detail: 'accountClosing.detail' })
  expect(notificationTarget(item)).toBe('/backups')
})

it('sends a kind this bundle does not know to the page with all of them', () => {
  expect(notificationTarget({ kind: 'from_a_newer_server', data: {} } as unknown as AppNotification)).toBe('/notifications')
})

it("tells a routine's report in the agent's words and opens it in the agent's routines", () => {
  const item = {
    id: 'n',
    notified_at: '2026-12-04T10:00:00Z',
    read_at: null,
    resolved_at: null,
    kind: 'agent_routine',
    data: { routine_id: 'r1', run_id: 'run1', agent_id: 'a1', routine: 'Cheaper subscriptions', title: 'Found a cheaper plan' },
  } as AppNotification
  const t = ((key: string, values?: Record<string, string>) => `${key}${values?.name ? ` ${values.name}` : ''}`) as TFunction
  const text = describeNotification(item, { t, date: (iso) => iso, money: (a) => a })
  expect(text).toEqual({ title: 'Found a cheaper plan', detail: 'notifications.routine.detail Cheaper subscriptions' })
  expect(notificationTarget(item)).toBe('/agents/a1?tab=routines&run=run1')
})

describe('a month expected to end short', () => {
  const bundles = i18next.createInstance()

  beforeAll(async () => {
    await bundles.init({
      lng: 'en',
      resources: { en: { translation: en }, 'pt-BR': { translation: ptBR } },
      interpolation: { escapeValue: false },
    })
  })

  const item = {
    id: 'n',
    notified_at: '2026-12-09T10:00:00Z',
    read_at: null,
    resolved_at: null,
    kind: 'month_overspent',
    data: { month: '2027-01-01', income: '3200.00', expenses: '3475.25', short: '275.25', currency: 'BRL' },
  } as AppNotification

  it.each([
    ['en', 'January is R$275.25 short Expected spending R$3475.25, expected income R$3200.00.'],
    ['pt-BR', 'January está R$275.25 no negativo Gastos previstos R$3475.25, receitas previstas R$3200.00.'],
  ])('says by how much and why in %s', (lng, expected) => {
    const t = bundles.getFixedT(lng) as unknown as TFunction
    const { title, detail } = describeNotification(item, {
      t,
      date: (iso) => iso,
      money: (amount) => `R$${amount}`,
      month: () => 'January',
    })
    expect(`${title} ${detail}`).toBe(expected)
  })

  it('opens the dashboard on that month', () => {
    expect(notificationTarget(item)).toBe('/?month=2027-01')
  })
})

describe('a purchase to identify (ADR 9002)', () => {
  const bundles = i18next.createInstance()

  beforeAll(async () => {
    await bundles.init({
      lng: 'en',
      resources: { en: { translation: en }, 'pt-BR': { translation: ptBR } },
      interpolation: { escapeValue: false },
    })
  })

  const item = (installments: number) =>
    ({
      id: 'n',
      notified_at: '2026-12-30T10:00:00Z',
      read_at: null,
      resolved_at: null,
      kind: 'purchase_unidentified',
      data: {
        transaction_id: 'tx', name: 'Wallet*Someone', date: '2026-12-30', amount: '33.34', currency: 'BRL', installments,
      },
    }) as AppNotification

  it.each([
    ['en', 1, 'What was this R$33.34 purchase? 2026-12-30 · Wallet*Someone'],
    ['pt-BR', 3, 'O que foi esta compra de 3x R$33.34? 2026-12-30 · Wallet*Someone'],
  ])('asks with the amount and the day in %s', (lng, installments, expected) => {
    const t = bundles.getFixedT(lng) as unknown as TFunction
    const { title, detail } = describeNotification(item(installments), {
      t,
      date: (iso) => iso,
      money: (amount) => `R$${amount}`,
    })
    expect(`${title} ${detail}`).toBe(expected)
  })

  it('opens the waiting list', () => {
    expect(notificationTarget(item(1))).toBe('/rules?tab=queue')
  })
})

describe('detected recurring records (ADR 0077)', () => {
  const bundles = i18next.createInstance()

  beforeAll(async () => {
    await bundles.init({
      lng: 'en',
      resources: { en: { translation: en }, 'pt-BR': { translation: ptBR } },
      interpolation: { escapeValue: false },
    })
  })

  function detected(count: number, assistant: boolean): AppNotification {
    return {
      id: 'n',
      notified_at: '2026-12-07T10:00:00Z',
      read_at: null,
      resolved_at: null,
      kind: 'recurring_detected',
      data: { count, recurring_ids: Array.from({ length: count }, (_, i) => `r${i}`), trigger: 'first_sync', assistant },
    }
  }

  function sentence(lng: string, count: number, assistant: boolean): string {
    const t = bundles.getFixedT(lng) as unknown as TFunction
    const { title, detail } = describeNotification(detected(count, assistant), { t, date: (iso) => iso, money: (a) => a })
    return `${title} ${detail}`
  }

  it.each([
    ['en', 3, true, "Your assistant found patterns in your transactions and created 3 recurring items. If any of them isn't really recurring, you can delete it."],
    ['en', 1, true, "Your assistant found patterns in your transactions and created 1 recurring item. If any of them isn't really recurring, you can delete it."],
    ['en', 3, false, "We found patterns in your transactions and created 3 recurring items. If any of them isn't really recurring, you can delete it."],
    ['en', 1, false, "We found patterns in your transactions and created 1 recurring item. If any of them isn't really recurring, you can delete it."],
    ['pt-BR', 3, true, 'Seu assistente encontrou padrões nas suas transações e criou 3 recorrências. Se alguma delas não for recorrente de verdade, é só excluir.'],
    ['pt-BR', 1, true, 'Seu assistente encontrou padrões nas suas transações e criou 1 recorrência. Se alguma delas não for recorrente de verdade, é só excluir.'],
    ['pt-BR', 3, false, 'Encontramos padrões nas suas transações e criamos 3 recorrências. Se alguma delas não for recorrente de verdade, é só excluir.'],
  ])('says it in %s for %i records (assistant: %s)', (lng, count, assistant, expected) => {
    expect(sentence(lng, count, assistant)).toBe(expected)
  })

  it('opens the recurring page on the detected records', () => {
    expect(notificationTarget(detected(2, true))).toBe('/recurring?source=detected')
  })
})
