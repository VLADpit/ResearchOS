import type { ButtonHTMLAttributes } from 'react';

interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** Accessible name is mandatory for icon-only controls. */
  label: string;
}

/** Square icon-only button with a required accessible name (audit §5.1). */
export function IconButton({ label, className, type = 'button', ...rest }: IconButtonProps) {
  const classes = ['icon-button', className ?? ''].filter(Boolean).join(' ');
  return <button type={type} className={classes} aria-label={label} {...rest} />;
}