import { expect, it, vi } from 'vitest'
import { screen } from '@testing-library/react'

import { useNotificationText } from '@/hooks/use-notifications'
import { renderWithProviders } from '@/test/utils'

vi.mock('@/lib/api', () => ({ notifications: {} }))
vi.mock('@/hooks/use-display-locale', () => ({ useDisplayLocale: () => 'en-US', useDateLocale: () => 'en-US' }))
vi.mock('@/hooks/use-privacy-mode', () => ({ usePrivacyMode: () => ({ mask: (v: string) => v, privacyMode: false, MASK: '••••' }) }))

function Probe() {
  const text = useNotificationText()
  return <p>{text.month?.('2027-01-01')}</p>
}

it('names a month from any day in it, in the date language', () => {
  renderWithProviders(<Probe />)
  expect(screen.getByText('January 2027')).toBeInTheDocument()
})
