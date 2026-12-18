import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Modal } from './Modal';

describe('Modal', () => {
  it('is exposed as a modal dialog and closes on Escape', async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(
      <Modal ariaLabel="Тестовый диалог" title="Заголовок" onClose={onClose}>
        <p>Содержимое</p>
      </Modal>,
    );

    const dialog = screen.getByRole('dialog', { name: 'Тестовый диалог' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByText('Содержимое')).toBeInTheDocument();

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('closes on a backdrop click but not on clicks inside the content', async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(
      <Modal ariaLabel="Тестовый диалог" onClose={onClose}>
        <p>Содержимое</p>
      </Modal>,
    );

    await user.click(screen.getByText('Содержимое'));
    expect(onClose).not.toHaveBeenCalled();

    await user.click(document.querySelector('.modal-overlay') as HTMLElement);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('moves focus to the close button and returns it on unmount', async () => {
    const opener = document.createElement('button');
    opener.textContent = 'Открыть';
    document.body.append(opener);
    opener.focus();

    const { unmount } = render(
      <Modal ariaLabel="Тестовый диалог" onClose={() => undefined}>
        <button type="button">Внутри</button>
      </Modal>,
    );

    expect(screen.getByRole('button', { name: 'Закрыть' })).toHaveFocus();
    unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });
});