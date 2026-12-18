import { Badge, type BadgeTone } from './Badge';
import type { DocumentStatus, TranslationRunStatus } from '../types/api';

type BadgeStatus = DocumentStatus | TranslationRunStatus;

const STATUS_LABELS: Readonly<Record<BadgeStatus, string>> = {
  uploaded: 'Загружен',
  pending: 'В очереди',
  processing: 'Обрабатывается',
  completed: 'Готово',
  failed: 'Ошибка',
};

/** Central status -> tone mapping (audit §5.3-2): never per-file colors. */
const STATUS_TONES: Readonly<Record<BadgeStatus, BadgeTone>> = {
  uploaded: 'neutral',
  pending: 'neutral',
  processing: 'info',
  completed: 'success',
  failed: 'danger',
};

/** Colored status pill for document processing and translation states. */
export function StatusBadge({ status }: { status: BadgeStatus }) {
  return <Badge tone={STATUS_TONES[status]}>{STATUS_LABELS[status]}</Badge>;
}