import { useEffect, useState } from 'react';
import { ErrorMessage } from '../../components/ErrorMessage';
import { Pagination } from '../../components/Pagination';
import { Spinner } from '../../components/Spinner';
import type { VisualRunKind } from '../../api/visuals';
import {
  useEnqueueVisualRun,
  useVisualAssetUrl,
  useVisualRunAssets,
  useVisualRuns,
} from '../../hooks/useVisuals';
import type { VisualAsset, VisualRun, VisualRunListResponse } from '../../types/api';
import {
  VISUAL_EXTRACT_LABELS,
  VISUAL_KIND_LABELS,
  VISUAL_RUN_KINDS,
  VISUAL_RUN_STATUS_LABELS,
  assetTypeLabel,
  selectVisualKindState,
} from './visualModel';

/** Assets per gallery page (the backend accepts per_page 1..100). */
const VISUAL_GALLERY_PAGE_SIZE = 20;

interface VisualAssetsPanelProps {
  documentId: number;
  /** Source text-layer extraction the visual runs are bound to (§4.1). */
  sourceExtractionId: number | null;
}

/**
 * Reader visual integration (Task 07.4-V7): extraction status and separate
 * V2/V3 launch buttons, per-method galleries of the newest completed run,
 * honest provenance (page/type/warnings/bbox) and a zoom modal.
 * Independent of the reading mode: switching original/translation/parallel
 * never refetches or hides the assets.
 */
export function VisualAssetsPanel({ documentId, sourceExtractionId }: VisualAssetsPanelProps) {
  const runs = useVisualRuns(documentId);
  const [zoomAsset, setZoomAsset] = useState<VisualAsset | null>(null);

  if (runs.isPending) {
    return (
      <section className="visual-panel" aria-label="Визуальные материалы">
        <Spinner label="Загрузка статуса визуального извлечения…" />
      </section>
    );
  }
  if (runs.isError) {
    return (
      <section className="visual-panel" aria-label="Визуальные материалы">
        <h4 className="visual-panel__title">Визуальные материалы</h4>
        <ErrorMessage error={runs.error} onRetry={() => void runs.refetch()} />
      </section>
    );
  }

  const runList: VisualRunListResponse = runs.data ?? { items: [], total: 0 };

  return (
    <section className="visual-panel" aria-label="Визуальные материалы">
      <h4 className="visual-panel__title">Визуальные материалы</h4>
      {sourceExtractionId === null ? (
        <p className="reader-note">
          Извлечение визуальных материалов будет доступно, когда структурированный текст готов.
        </p>
      ) : null}
      <div className="visual-panel__kinds">
        {sourceExtractionId !== null ? (
          VISUAL_RUN_KINDS.map((kind) => (
            <VisualKindGallery
              key={kind}
              documentId={documentId}
              kind={kind}
              runs={runList.items}
              sourceExtractionId={sourceExtractionId}
              onSelectAsset={setZoomAsset}
            />
          ))
        ) : null}
      </div>
      {zoomAsset ? (
        <VisualAssetZoomModal
          documentId={documentId}
          asset={zoomAsset}
          onClose={() => setZoomAsset(null)}
        />
      ) : null}
    </section>
  );
}

interface VisualKindGalleryProps {
  documentId: number;
  kind: VisualRunKind;
  runs: VisualRun[];
  sourceExtractionId: number;
  onSelectAsset: (asset: VisualAsset) => void;
}

/** One method section: status line, launch/retry action and its asset gallery. */
function VisualKindGallery({
  documentId,
  kind,
  runs,
  sourceExtractionId,
  onSelectAsset,
}: VisualKindGalleryProps) {
  const state = selectVisualKindState(runs, kind);
  const enqueue = useEnqueueVisualRun(documentId, sourceExtractionId, kind);
  const [page, setPage] = useState(1);

  // A newer completed run replaces the gallery source: restart from page 1.
  const galleryRunId = state.latestCompleted?.id ?? null;
  useEffect(() => {
    setPage(1);
  }, [galleryRunId]);

  const assets = useVisualRunAssets(documentId, galleryRunId, page, VISUAL_GALLERY_PAGE_SIZE);

  return (
    <div className="visual-kind" data-visual-kind={kind}>
      <h5 className="visual-kind__title">{VISUAL_KIND_LABELS[kind]}</h5>
      <VisualRunStatusLine state={state} />
      {state.activeRun === null ? (
        <div className="visual-kind__actions">
          <button
            type="button"
            className="btn btn--secondary"
            disabled={enqueue.isPending}
            onClick={() => {
              enqueue.reset();
              enqueue.mutate();
            }}
          >
            {enqueue.isPending
              ? 'Запуск…'
              : state.latestFailed !== null && state.latestCompleted === null
                ? 'Повторить'
                : VISUAL_EXTRACT_LABELS[kind]}
          </button>
          {enqueue.isError ? <ErrorMessage error={enqueue.error} /> : null}
        </div>
      ) : null}
      {state.latestCompleted ? (
        <div className="visual-kind__gallery">
          {assets.isPending ? <p className="reader-note">Загрузка галереи…</p> : null}
          {assets.isError ? (
            <ErrorMessage error={assets.error} onRetry={() => void assets.refetch()} />
          ) : null}
          {assets.data && assets.data.items.length === 0 ? (
            <p className="reader-note">
              В этом запуске визуальных материалов не найдено — так бывает у статей без
              иллюстраций.
            </p>
          ) : null}
          {assets.data && assets.data.items.length > 0 ? (
            <>
              <ul className="visual-gallery">
                {assets.data.items.map((asset) => (
                  <VisualAssetThumb
                    key={asset.id}
                    documentId={documentId}
                    asset={asset}
                    onSelect={() => onSelectAsset(asset)}
                  />
                ))}
              </ul>
              <Pagination
                page={assets.data.page}
                perPage={assets.data.per_page}
                total={assets.data.total}
                onPageChange={setPage}
              />
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** Honest status line of one method built only from persisted run fields. */
function VisualRunStatusLine({ state }: { state: ReturnType<typeof selectVisualKindState> }) {
  if (state.activeRun) {
    const run = state.activeRun;
    return (
      <p className="reader-note" role="status">
        Извлечение {VISUAL_RUN_STATUS_LABELS[run.status]} · попытка {run.attempts} · страниц{' '}
        {run.page_count} · {run.extractor_name} v{run.extractor_version}
      </p>
    );
  }
  if (state.latestCompleted) {
    const run = state.latestCompleted;
    return (
      <p className="reader-note">
        Последний запуск завершено: материалов {run.asset_count} · {run.extractor_name} v
        {run.extractor_version}
      </p>
    );
  }
  if (state.latestFailed) {
    return (
      <p className="reader-note reader-note--error" role="status">
        Предыдущий запуск завершился с ошибкой
        {state.latestFailed.error_code ? ` (код: ${state.latestFailed.error_code})` : ''}.
      </p>
    );
  }
  return <p className="reader-note">Визуальные материалы ещё не извлекались.</p>;
}

/** One gallery thumbnail: image blob, page/type/warning summary, click-to-zoom. */
function VisualAssetThumb({
  documentId,
  asset,
  onSelect,
}: {
  documentId: number;
  asset: VisualAsset;
  onSelect: () => void;
}) {
  const image = useVisualAssetUrl(documentId, asset.id);
  const label = `с. ${asset.page_number} · ${assetTypeLabel(asset)}`;
  return (
    <li className="visual-gallery__item">
      <button
        type="button"
        className="visual-thumb"
        onClick={onSelect}
        aria-label={`Увеличить: ${label}`}
        title={label}
      >
        {image.url ? (
          <img
            className="visual-thumb__img"
            src={image.url}
            alt={`Страница ${asset.page_number}, изображение ${asset.ordinal + 1}`}
            loading="lazy"
          />
        ) : image.error ? (
          <span className="visual-thumb__failed">Изображение недоступно</span>
        ) : (
          <span className="visual-thumb__loading" role="status">
            Загрузка…
          </span>
        )}
        <span className="visual-thumb__meta">{label}</span>
        {asset.warnings.length > 0 ? (
          <span
            className="visual-thumb__warn"
            title={asset.warnings.map((warning) => warning.code).join(', ')}
          >
            ⚠ {asset.warnings.length}
          </span>
        ) : null}
      </button>
    </li>
  );
}

/** Full-size zoom modal with the asset's honest provenance details. */
function VisualAssetZoomModal({
  documentId,
  asset,
  onClose,
}: {
  documentId: number;
  asset: VisualAsset;
  onClose: () => void;
}) {
  const image = useVisualAssetUrl(documentId, asset.id);

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [onClose]);

  const bboxLabel = asset.bbox
    ? `[${asset.bbox.map((value) => value.toFixed(2)).join(', ')}] pt`
    : 'не определены (метод не хранит размещение)';

  return (
    <div
      className="visual-modal"
      role="dialog"
      aria-modal="true"
      aria-label="Просмотр изображения"
      onClick={onClose}
    >
      <div className="visual-modal__content" onClick={(event) => event.stopPropagation()}>
        <div className="visual-modal__header">
          <p className="visual-modal__title">
            с. {asset.page_number} · {assetTypeLabel(asset)} ·{' '}
            {asset.method === 'embedded_raster'
              ? 'встроенное изображение'
              : 'изображённая область'}
          </p>
          <button type="button" className="btn btn--secondary" onClick={onClose}>
            Закрыть
          </button>
        </div>
        {image.url ? (
          <img
            className="visual-modal__img"
            src={image.url}
            alt={`Страница ${asset.page_number}, изображение ${asset.ordinal + 1}`}
          />
        ) : image.error ? (
          <ErrorMessage error={image.error} onRetry={image.retry} />
        ) : (
          <Spinner label="Загрузка изображения…" />
        )}
        <dl className="visual-modal__meta">
          <div>
            <dt>Страница</dt>
            <dd>{asset.page_number}</dd>
          </div>
          <div>
            <dt>Порядковый номер</dt>
            <dd>{asset.ordinal + 1}</dd>
          </div>
          <div>
            <dt>Тип</dt>
            <dd>
              {assetTypeLabel(asset)} (
              {asset.type_source === 'default' ? 'по умолчанию' : asset.type_source})
            </dd>
          </div>
          <div>
            <dt>Размер в пикселях</dt>
            <dd>
              {asset.pixel_width !== null && asset.pixel_height !== null
                ? `${asset.pixel_width} × ${asset.pixel_height}`
                : 'неизвестен'}
            </dd>
          </div>
          <div>
            <dt>Файл</dt>
            <dd>
              {asset.mime_type} · {(asset.file_size_bytes / 1024).toFixed(1)} КиБ
            </dd>
          </div>
          <div>
            <dt>Координаты (bbox)</dt>
            <dd>{bboxLabel}</dd>
          </div>
          <div>
            <dt>Происхождение</dt>
            <dd>
              {asset.source_xref !== null ? `PDF xref ${asset.source_xref}` : 'xref неизвестен'} ·
              sha256 {asset.content_sha256.slice(0, 12)}…
            </dd>
          </div>
          {asset.warnings.length > 0 ? (
            <div>
              <dt>Предупреждения</dt>
              <dd>{asset.warnings.map((warning) => warning.code).join(', ')}</dd>
            </div>
          ) : null}
        </dl>
      </div>
    </div>
  );
}