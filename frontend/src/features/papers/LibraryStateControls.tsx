import { useState } from 'react';
import { useShowToast } from '../../hooks/useShowToast';
import {
  cycleReadStatus,
  usePatchLibraryState,
} from '../../hooks/useLibraryState';
import type { PaperLibraryState, PatchLibraryStateRequest, ReadStatus } from '../../types/api';
import { READ_STATUS_LABELS, READ_STATUS_SHORT_LABELS } from '../../types/api';

const FAVORITE_LABELS: Readonly<Record<'true' | 'false', string>> = {
  true: 'Убрать из избранного',
  false: 'Добавить в избранное',
};

/** Toast text for a confirmed save (audit §7.4: short success toasts). */
function describePatch(patch: PatchLibraryStateRequest): string {
  if (patch.is_favorite !== undefined) {
    return patch.is_favorite ? 'Добавлено в избранное' : 'Убрано из избранного';
  }
  return 'Статус чтения обновлён';
}

interface LibraryStateControlsProps {
  paperId: number;
  /** `null` while the state request is in flight or failed. */
  state: PaperLibraryState | null;
  variant?: 'compact' | 'default';
}

/**
 * Favorite toggle + read-status control for one paper.
 * Uses an optimistic update with rollback on error; save errors are shown
 * inline next to the controls (never `alert`).
 */
export function LibraryStateControls({
  paperId,
  state,
  variant = 'compact',
}: LibraryStateControlsProps) {
  const patchLibrary = usePatchLibraryState();
  const showToast = useShowToast();
  const [saveError, setSaveError] = useState<unknown>(null);
  const [lastPatch, setLastPatch] = useState<PatchLibraryStateRequest | null>(
    null,
  );

  const isFavorite = state?.is_favorite ?? false;
  const readStatus = state?.read_status ?? 'unread';
  const busy = patchLibrary.isPending || state === null;

  const save = (patch: PatchLibraryStateRequest) => {
    setSaveError(null);
    setLastPatch(patch);
    void patchLibrary
      .mutateAsync({ paperId, patch })
      .then(() => {
        // The toast only appears after the backend confirmed the save.
        showToast(describePatch(patch), 'success');
      })
      .catch((error) => {
        // onError in the hook already rolled back the optimistic update;
        // surface a stable error next to the controls instead.
        setSaveError(error);
      });
  };

  const retry = () => {
    if (lastPatch) {
      void save(lastPatch);
    }
  };

  return (
    <div className="library-state-controls" aria-label="Состояние статьи в библиотеке">
      <button
        type="button"
        className={`btn btn--icon ${saveError ? 'btn--danger' : ''}`}
        aria-pressed={isFavorite}
        aria-label={FAVORITE_LABELS[isFavorite ? 'true' : 'false']}
        disabled={busy}
        onClick={() => save({ is_favorite: !isFavorite })}
      >
        {isFavorite ? '★' : '☆'}
      </button>
      {variant === 'default' ? (
        <>
          <label className="library-state-controls__label">Статус чтения</label>
          <select
            className="input input--select"
            value={readStatus}
            disabled={busy}
            onChange={(event) => {
              const value = event.target.value as ReadStatus;
              save({ read_status: value });
            }}
          >
            {Object.entries(READ_STATUS_LABELS).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </>
      ) : (
        <button
          type="button"
          className="badge badge--neutral"
          aria-label={`Статус чтения: ${READ_STATUS_LABELS[readStatus]}, переключить`}
          disabled={busy}
          onClick={() => save({ read_status: cycleReadStatus(readStatus) })}
        >
          {state === null ? '…' : READ_STATUS_SHORT_LABELS[readStatus]}
        </button>
      )}
      {saveError !== null ? (
        <p className="library-state-controls__error">
          Не удалось сохранить состояние статьи. Попробуйте ещё раз.
          {lastPatch ? (
            <button
              type="button"
              className="btn btn--secondary btn--small"
              onClick={retry}
            >
              Повторить
            </button>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}