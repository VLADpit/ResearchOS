import type { DocumentStatus, TranslationRunStatus } from '../types/api';

type BadgeStatus = DocumentStatus | TranslationRunStatus;

const STATUS_LABELS: Readonly<Record<BadgeStatus, string>> = {
  uploaded: 'Загружен',
  pending: 'В очереди',
  processing: 'Обрабатывается',
  completed: 'Готово',
  failed: 'Ошибка',
};

const STATUS_CLASSES: Readonly<Record<BadgeStatus, string>> = {
  uploaded: 'badge badge--neutral',
  pending: 'badge badge--neutral',
  processing: 'badge badge--info',
  completed: 'badge badge--success',
  failed: 'badge badge--danger',
};

/** Colored status pill for document processing and translation states. */
export function StatusBadge({ status }: { status: BadgeStatus }) {
  return (
    <span className={STATUS_CLASSES[status]}>
      <span className="badge__dot" aria-hidden="true" />
      {STATUS_LABELS[status]}
    </span>
  );
}