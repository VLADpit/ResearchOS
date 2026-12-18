import { useEffect, useRef, type ReactNode } from 'react';

/** Focusable elements considered by the modal focus trap. */
const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

interface ModalProps {
  /** Visible heading; the dialog is labelled by `ariaLabel`. */
  title?: string;
  /** Accessible name of the dialog (also its aria-label). */
  ariaLabel: string;
  size?: 'md' | 'lg';
  onClose: () => void;
  children: ReactNode;
}

/**
 * Reusable modal (audit §5.1): `role="dialog"` + `aria-modal`, Escape and
 * backdrop-click close, focus moved into the dialog on open, Tab cycling is
 * trapped inside the content, and focus returns to the opener on unmount.
 */
export function Modal({ title, ariaLabel, size = 'md', onClose, children }: ModalProps) {
  const contentRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const previouslyFocused = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    closeButtonRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const focusables = contentRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR);
      if (!focusables || focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.removeEventListener('keydown', handleKeyDown, true);
      previouslyFocused?.focus();
    };
  }, [onClose]);

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className={`modal__content modal__content--${size}`}
        ref={contentRef}
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal__header">
          {title ? <p className="modal__title">{title}</p> : <span />}
          <button
            type="button"
            className="btn btn--secondary btn--small"
            onClick={onClose}
            ref={closeButtonRef}
          >
            Закрыть
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}