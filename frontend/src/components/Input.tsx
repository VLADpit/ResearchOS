import { useId, type InputHTMLAttributes } from 'react';

interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  /** Helper text rendered under the control. */
  hint?: string;
  /** Validation message; also marks the control with `aria-invalid`. */
  error?: string | null;
}

/**
 * Labeled text input with hint and error slots (audit §5.1). Hint/error are
 * linked via `aria-describedby`; the focus ring comes from global tokens.
 */
export function Input({ label, hint, error, id, className, ...rest }: InputProps) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const hintId = `${inputId}-hint`;
  const errorId = `${inputId}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null]
    .filter(Boolean)
    .join(' ');
  const controlClasses = [
    'input-field__control',
    error ? 'input-field__control--error' : '',
    className ?? '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div className="input-field">
      {label ? (
        <label className="input-field__label" htmlFor={inputId}>
          {label}
        </label>
      ) : null}
      <input
        id={inputId}
        className={controlClasses}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy === '' ? undefined : describedBy || undefined}
        {...rest}
      />
      {hint && !error ? (
        <p className="input-field__hint" id={hintId}>
          {hint}
        </p>
      ) : null}
      {error ? (
        <p className="input-field__error" id={errorId}>
          {error}
        </p>
      ) : null}
    </div>
  );
}