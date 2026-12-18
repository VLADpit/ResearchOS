import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SettingsPage } from './SettingsPage';
import { mockFetchRoutes, mockJsonResponse, renderWithProviders } from '../test/testUtils';

describe('SettingsPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.localStorage.removeItem('researchos.theme');
    delete document.documentElement.dataset.theme;
  });

  it('switches the theme and persists the choice', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        { match: /\/health$/, response: mockJsonResponse(200, { status: 'healthy' }) },
      ]),
    );
    renderWithProviders(<SettingsPage />, { route: '/settings' });

    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText('Тема интерфейса'), 'dark');

    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(window.localStorage.getItem('researchos.theme')).toBe('dark');
  });

  it('shows the backend health state from the real probe', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        { match: /\/health$/, response: mockJsonResponse(200, { status: 'healthy' }) },
      ]),
    );
    renderWithProviders(<SettingsPage />, { route: '/settings' });

    expect(await screen.findByText('Backend готов')).toBeInTheDocument();
  });

  it('offers a retry when the backend probe fails', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    renderWithProviders(<SettingsPage />, { route: '/settings' });

    expect(await screen.findByText('Backend недоступен')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Повторить' })).toBeInTheDocument();
  });
});