import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from './Toast';
import { useShowToast } from '../hooks/useShowToast';

function ToastTrigger({ message, tone }: { message: string; tone?: 'success' | 'error' }) {
  const showToast = useShowToast();
  return (
    <button type="button" onClick={() => showToast(message, tone)}>
      Показать
    </button>
  );
}

describe('ToastProvider', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows a status toast after an action and dismisses it manually', async () => {
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <ToastTrigger message="Добавлено в избранное" tone="success" />
      </ToastProvider>,
    );

    await user.click(screen.getByRole('button', { name: 'Показать' }));
    expect(screen.getByRole('status')).toHaveTextContent('Добавлено в избранное');

    await user.click(screen.getByRole('button', { name: 'Закрыть уведомление' }));
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('renders error toasts in the assertive live region', async () => {
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <ToastTrigger message="Не удалось сохранить" tone="error" />
      </ToastProvider>,
    );

    await user.click(screen.getByRole('button', { name: 'Показать' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Не удалось сохранить');
  });

  it('auto-dismisses success toasts after the 5s window', () => {
    vi.useFakeTimers();
    render(
      <ToastProvider>
        <ToastTrigger message="Статус чтения обновлён" tone="success" />
      </ToastProvider>,
    );

    act(() => {
      fireEvent.click(screen.getByRole('button', { name: 'Показать' }));
    });
    expect(screen.getByRole('status')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});