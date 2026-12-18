import type { ReactNode } from 'react';

export type BadgeTone = 'neutral' | 'info' | 'success' | 'danger' | 'warning';

interface BadgeProps {
  tone?: BadgeTone;
  children: ReactNode;
}

/**
 * Status pill: always text + dot, never color alone (audit §8.1-4).
 * Backend pipeline statuses must go through `StatusBadge`, which maps
 * statuses to tones centrally.
 */
export function Badge({ tone = 'neutral', children }: BadgeProps) {
  return (
    <span className={`badge badge--${tone}`}>
      <span className="badge__dot" aria-hidden="true" />
      {children}
    </span>
  );
}