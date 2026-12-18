interface SkeletonProps {
  /** `line` for text placeholders, `card` for list-item placeholders. */
  variant?: 'line' | 'card';
  /** How many placeholder blocks to render. */
  count?: number;
}

/**
 * Loading placeholder for initial list loads (audit §7.1): lists skeleton in
 * instead of a bare spinner dot. Purely decorative — hidden from AT.
 */
export function Skeleton({ variant = 'line', count = 1 }: SkeletonProps) {
  const blocks = Array.from({ length: count }, (_, index) => (
    <div key={index} className={`skeleton skeleton--${variant}`} />
  ));
  return (
    <div aria-hidden="true" className="skeleton-group">
      {blocks}
    </div>
  );
}