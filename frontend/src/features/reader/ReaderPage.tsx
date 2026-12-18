import { useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { Link, useParams } from 'react-router-dom';
import { Breadcrumbs } from '../../components/Breadcrumbs';
import { EmptyState } from '../../components/EmptyState';
import { ErrorMessage } from '../../components/ErrorMessage';
import { Spinner } from '../../components/Spinner';
import { usePaper } from '../../hooks/usePapers';
import {
  useReadingPosition,
  useSaveReadingPosition,
} from '../../hooks/useReadingPosition';
import {
  useAllTranslationSegments,
  useEnqueueTranslation,
  useReaderDocument,
  useReaderStructured,
  useReaderTranslationRuns,
} from '../../hooks/useReader';
import type {
  ReadingPositionUpdateRequest,
  StructuredDocumentJson,
  StructuredSectionJson,
  TranslationRun,
  TranslatedSegment,
} from '../../types/api';
import {
  POSITION_ANCHOR_OFFSET_PX,
  READER_MODE_LABELS,
  buildSegmentIndex,
  buildToc,
  firstParagraphPage,
  positionKey,
  resolvePositionFromScroll,
  sectionTitle,
  segmentKey,
  type ReaderMode,
  type ReadingPositionTarget,
  type TocEntry,
} from './readerModel';
import { VisualAssetsPanel } from './VisualAssetsPanel';

/** Debounce window for reading-position saves (milliseconds). */
const READER_POSITION_SAVE_DEBOUNCE_MS = 800;

/** UI state of the position save indicator derived from the mutation. */
export type PositionSaveStatus = 'idle' | 'saving' | 'saved' | 'error';

/** Runtime validation of the stored `structured_data` payload. */
function parseStructuredDocument(value: unknown): StructuredDocumentJson | null {
  if (typeof value !== 'object' || value === null) return null;
  const candidate = value as Partial<StructuredDocumentJson>;
  if (candidate.schema_version !== 1 || !Array.isArray(candidate.sections)) return null;
  if (typeof candidate.structurer_name !== 'string') return null;
  return value as StructuredDocumentJson;
}

function parseIds(raw: string | undefined): number | null {
  if (!raw || !/^\d+$/.test(raw)) return null;
  const value = Number(raw);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

/** Research Reader: structured text with TOC, modes and optional translation. */
export function ReaderPage() {
  const { paperId: rawPaperId, documentId: rawDocumentId } = useParams<{
    paperId: string;
    documentId: string;
  }>();
  const paperId = parseIds(rawPaperId);
  const documentId = parseIds(rawDocumentId);

  const document = useReaderDocument(documentId ?? -1);
  // Cached paper detail powers the human-readable breadcrumb (audit §2.3).
  const paper = usePaper(paperId ?? -1);
  const structured = useReaderStructured(documentId ?? -1);
  const artifact = structured.data?.available ? structured.data.extraction : null;
  const artifactId = artifact?.id ?? null;
  const runs = useReaderTranslationRuns(documentId ?? -1, artifactId);
  const newestRun = runs.data?.items[0] ?? null;
  const runActive =
    newestRun !== null && (newestRun.status === 'pending' || newestRun.status === 'processing');
  const completedRunId = newestRun?.status === 'completed' ? newestRun.id : null;
  const segments = useAllTranslationSegments(documentId ?? -1, completedRunId);
  const enqueue = useEnqueueTranslation(documentId ?? -1, artifactId ?? -1);

  const [mode, setMode] = useState<ReaderMode>('original');
  const scrollRef = useRef<HTMLDivElement>(null);
  const savedPosition = useRef<number>(0);

  // Persistent reading position (Task 07.3-T2): restored from the backend on
  // open and saved (debounced) whenever the reading spot changes.
  const positionQuery = useReadingPosition(paperId);
  const savePosition = useSaveReadingPosition(paperId);
  const restoreDoneRef = useRef(false);
  const lastSavedKeyRef = useRef<string | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const pendingTargetRef = useRef<ReadingPositionTarget | null>(null);
  const contextRef = useRef<{ documentId: number; artifactId: number } | null>(null);
  const [staleNotice, setStaleNotice] = useState(false);

  const doc = document.data;
  const parsed = useMemo(
    () => (artifact ? parseStructuredDocument(artifact.structured_data) : null),
    [artifact],
  );
  const segmentIndex = useMemo(() => buildSegmentIndex(segments.data ?? []), [segments.data]);
  const toc = useMemo(() => (parsed ? buildToc(parsed) : []), [parsed]);

  // The save context follows the loaded document/artifact data.
  contextRef.current =
    documentId !== null && artifactId !== null ? { documentId, artifactId } : null;

  // Reset all position state when the user opens a different paper/document:
  // the previous article's position must never leak into the new Reader.
  useEffect(() => {
    restoreDoneRef.current = false;
    lastSavedKeyRef.current = null;
    pendingTargetRef.current = null;
    setStaleNotice(false);
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
  }, [paperId, documentId]);

  /** Persist the pending target now (called by the debounce timer). */
  const flushSave = () => {
    const target = pendingTargetRef.current;
    const context = contextRef.current;
    pendingTargetRef.current = null;
    if (!target || !context) return;
    const key = positionKey(
      context.documentId,
      context.artifactId,
      target.sectionId,
      target.paragraphIndex,
    );
    // Never PUT a position that was already confirmed saved: this also
    // breaks any restore -> scroll -> save loop.
    if (lastSavedKeyRef.current === key) return;
    const previousKey = lastSavedKeyRef.current;
    lastSavedKeyRef.current = key;
    const request: ReadingPositionUpdateRequest = {
      document_id: context.documentId,
      structured_extraction_id: context.artifactId,
      section_id: target.sectionId,
      paragraph_index: target.paragraphIndex,
    };
    savePosition.mutate(request, {
      onError: () => {
        // A transient failure must not strand the dedup state: allow the
        // same position to be retried on the next change. The local scroll
        // position is never touched by a failed save.
        lastSavedKeyRef.current = previousKey;
      },
    });
  };

  // The unmount cleanup reads the latest closures through a ref.
  const flushRef = useRef(flushSave);
  flushRef.current = flushSave;

  // Closing the Reader during the debounce window must not lose the last
  // reading spot: flush the pending save immediately on unmount.
  useEffect(() => {
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      flushRef.current();
    };
  }, []);

  /** Schedule a debounced save for a newly resolved reading target. */
  const scheduleSave = (target: ReadingPositionTarget) => {
    pendingTargetRef.current = target;
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
    }
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null;
      flushSave();
    }, READER_POSITION_SAVE_DEBOUNCE_MS);
  };

  /** Scroll handler: capture the pixel offset and schedule a position save. */
  const handleReadingScroll = () => {
    if (scrollRef.current) savedPosition.current = scrollRef.current.scrollTop;
    if (!scrollRef.current) return;
    const target = resolvePositionFromScroll(scrollRef.current);
    if (target) scheduleSave(target);
  };

  // Restore the saved position once the content is first rendered.
  const hasContent = parsed !== null;
  useEffect(() => {
    if (restoreDoneRef.current) return;
    if (!hasContent || artifactId === null || documentId === null) return;
    // Wait for the position request to settle: an error means "unknown" and
    // the reader starts from the top without touching the stored position.
    if (positionQuery.isPending) return;
    restoreDoneRef.current = true;
    const saved = positionQuery.data;
    if (!saved || !parsed) return;
    // A position pinned to another document or an older structuring artifact
    // is stale: never jump to an approximate spot and never overwrite it
    // automatically — only an explicit user action (scroll / TOC) saves a
    // new position afterwards.
    if (saved.document_id !== documentId || saved.structured_extraction_id !== artifactId) {
      setStaleNotice(true);
      return;
    }
    const section = parsed.sections.find((candidate) => candidate.section_id === saved.section_id);
    const paragraph = section?.paragraphs.find(
      (candidate) => candidate.index === saved.paragraph_index,
    );
    if (!section || !paragraph) {
      setStaleNotice(true);
      return;
    }
    // Seed the dedup key so the restoration scroll does not re-save.
    lastSavedKeyRef.current = positionKey(
      documentId,
      artifactId,
      saved.section_id,
      saved.paragraph_index,
    );
    window.requestAnimationFrame(() => {
      const container = scrollRef.current;
      if (!container) return;
      const element = container.querySelector<HTMLElement>(
        `[data-section-id="${CSS.escape(saved.section_id)}"] [data-paragraph-index="${saved.paragraph_index}"]`,
      );
      if (!element) return;
      const top =
        element.getBoundingClientRect().top -
        container.getBoundingClientRect().top +
        container.scrollTop;
      container.scrollTop = Math.max(0, top - POSITION_ANCHOR_OFFSET_PX);
    });
    // Runs once when the content appears; later renders must not fight the user.
  }, [hasContent, parsed, artifactId, documentId, positionQuery.isPending, positionQuery.data]);

  // Keep the reading position stable across mode switches.
  useLayoutEffect(() => {
    if (scrollRef.current && savedPosition.current > 0) {
      scrollRef.current.scrollTop = savedPosition.current;
    }
  }, [mode]);

  const saveStatus: PositionSaveStatus = savePosition.isPending
    ? 'saving'
    : savePosition.isError
      ? 'error'
      : savePosition.isSuccess
        ? 'saved'
        : 'idle';

  if (paperId === null || documentId === null) {
    return (
      <div className="page">
        <EmptyState
          title="Некорректный идентификатор"
          action={
            <Link to="/" className="btn btn--primary">
              В библиотеку
            </Link>
          }
        />
      </div>
    );
  }

  const backHref = `/papers/${paperId}`;
  return (
    <div className="page reader-page">
      <Breadcrumbs
        items={[
          { label: 'Библиотека', to: '/' },
          { label: paper.data?.title ?? `Статья #${paperId}`, to: backHref },
          { label: 'Читалка' },
        ]}
      />

      {document.isPending ? <Spinner label="Загрузка документа…" /> : null}
      {document.isError ? (
        <>
          <ErrorMessage error={document.error} onRetry={() => void document.refetch()} />
          <Link to={backHref} className="btn btn--secondary">
            ← К статье
          </Link>
        </>
      ) : null}

      {doc && doc.status === 'failed' ? (
        <EmptyState
          title="Обработка завершилась с ошибкой"
          description={
            doc.error_code
              ? `Код ошибки: ${doc.error_code}. Запустите повторную обработку на странице статьи.`
              : 'Запустите повторную обработку на странице статьи.'
          }
          action={
            <Link to={backHref} className="btn btn--primary">
              ← К статье
            </Link>
          }
        />
      ) : null}

      {doc &&
      (doc.status === 'uploaded' || doc.status === 'pending' || doc.status === 'processing') ? (
        <EmptyState
          title="Обработка ещё не завершена"
          description="Читалка откроется, как только структурированный текст будет готов. Статус обновляется автоматически."
          action={
            <Link to={backHref} className="btn btn--secondary">
              ← К статусу обработки
            </Link>
          }
        />
      ) : null}

      {structured.isPending ? <Spinner label="Загрузка структурированного текста…" /> : null}
      {structured.isError ? (
        <ErrorMessage error={structured.error} onRetry={() => void structured.refetch()} />
      ) : null}

      {doc && doc.status === 'completed' && structured.data && !structured.data.available ? (
        <EmptyState
          title="Структурированный текст пока недоступен"
          description="Документ обработан, но артефакт структурирования ещё не сохранён. Попробуйте обновить страницу."
          action={
            <Link to={backHref} className="btn btn--secondary">
              ← К статье
            </Link>
          }
        />
      ) : null}

      {parsed && parsed.sections.length === 0 ? (
        <EmptyState title="В документе нет структурированного текста" />
      ) : null}

      {parsed && doc && parsed.sections.length > 0 ? (
        <ReaderContent
          parsed={parsed}
          artifactId={artifactId as number}
          documentId={documentId}
          sourceExtractionId={artifact?.source_extraction_id ?? null}
          origin={doc.origin}
          mode={mode}
          onModeChange={setMode}
          scrollRef={scrollRef}
          toc={toc}
          segmentIndex={segmentIndex}
          segmentsPending={completedRunId !== null && segments.isPending}
          segmentsError={segments.isError ? segments.error : null}
          onSegmentsRetry={() => void segments.refetch()}
          activeRun={runActive ? newestRun : null}
          newestRun={newestRun}
          enqueue={enqueue}
          onReadingScroll={handleReadingScroll}
          saveStatus={saveStatus}
          staleNotice={staleNotice}
        />
      ) : null}
    </div>
  );
}
interface ReaderContentProps {
  parsed: StructuredDocumentJson;
  artifactId: number;
  /** Reader document id (visual assets are scoped to it). */
  documentId: number;
  /** Source text-layer extraction the visual runs are bound to. */
  sourceExtractionId: number | null;
  origin: string;
  mode: ReaderMode;
  onModeChange: (mode: ReaderMode) => void;
  scrollRef: RefObject<HTMLDivElement | null>;
  toc: TocEntry[];
  segmentIndex: Map<string, TranslatedSegment>;
  segmentsPending: boolean;
  segmentsError: Error | null;
  onSegmentsRetry: () => void;
  activeRun: TranslationRun | null;
  newestRun: TranslationRun | null;
  enqueue: {
    mutate: () => void;
    isPending: boolean;
    isError: boolean;
    error: Error | null;
    isSuccess: boolean;
    reset: () => void;
  };
  /** Called on every scroll event; the parent debounces the persistence. */
  onReadingScroll: () => void;
  saveStatus: PositionSaveStatus;
  staleNotice: boolean;
}

/** Article body: TOC sidebar, mode switcher, warnings and section content. */
function ReaderContent({
  parsed,
  documentId,
  sourceExtractionId,
  origin,
  mode,
  onModeChange,
  scrollRef,
  toc,
  segmentIndex,
  segmentsPending,
  segmentsError,
  onSegmentsRetry,
  activeRun,
  newestRun,
  enqueue,
  onReadingScroll,
  saveStatus,
  staleNotice,
}: ReaderContentProps) {
  const hasTranslation = newestRun?.status === 'completed';
  const translationActive = activeRun !== null;
  const translationFailed = newestRun?.status === 'failed';

  const scrollToSection = (position: number) => {
    const target = document.getElementById(`reader-section-${position}`);
    if (target && scrollRef.current) {
      scrollRef.current.scrollTo({
        top: target.offsetTop - (scrollRef.current.getBoundingClientRect().top - 8),
        behavior: 'smooth',
      });
    }
  };

  return (
    <div className="reader-layout">
      <aside className="reader-toc" aria-label="Содержание">
        <h3 className="reader-toc__title">Содержание</h3>
        <ol className="reader-toc__list">
          {toc.map((entry) => (
            <li key={entry.sectionId}>
              <button
                type="button"
                className="reader-toc__link"
                onClick={() => scrollToSection(entry.position)}
                title={entry.label}
              >
                {entry.title}
              </button>
            </li>
          ))}
        </ol>
        <p className="reader-toc__meta">
          {parsed.page_count} стр. · {parsed.structurer_name} v{parsed.structurer_version}
          {origin === 'open_access' ? ' · Open Access PDF' : ''}
        </p>
      </aside>

      <div className="reader-main">
        <header className="reader-toolbar">
          <div className="reader-modes" role="group" aria-label="Режим чтения">
            {(Object.keys(READER_MODE_LABELS) as ReaderMode[]).map((candidate) => (
              <button
                key={candidate}
                type="button"
                className={`btn btn--secondary reader-modes__btn${mode === candidate ? ' reader-modes__btn--active' : ''}`}
                onClick={() => onModeChange(candidate)}
                aria-pressed={mode === candidate}
              >
                {READER_MODE_LABELS[candidate]}
              </button>
            ))}
          </div>
          <TranslationControls
            hasTranslation={hasTranslation}
            translationActive={translationActive}
            translationFailed={translationFailed}
            activeRun={activeRun}
            newestRun={newestRun}
            enqueue={enqueue}
          />
          <PositionSaveIndicator status={saveStatus} />
        </header>

        {staleNotice ? (
          <p className="reader-note" role="status">
            Сохранённое место больше недоступно: документ был переработан.
          </p>
        ) : null}

        {segmentsPending ? <p className="reader-note">Загрузка переведённых сегментов…</p> : null}
        {segmentsError ? (
          <ErrorMessage error={segmentsError} onRetry={onSegmentsRetry} />
        ) : null}

        {/* Task 07.4-V7: visual assets are independent of the reading mode. */}
        <VisualAssetsPanel documentId={documentId} sourceExtractionId={sourceExtractionId} />

        <div
          className="reader-scroll"
          ref={scrollRef}
          onScroll={onReadingScroll}
          role="region"
          aria-label="Текст статьи"
        >
          {parsed.sections.map((section, position) => (
            <ReaderSection
              key={section.section_id}
              section={section}
              position={position}
              mode={mode}
              segmentIndex={segmentIndex}
              hasTranslation={hasTranslation}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * Unobtrusive reading-position save indicator. The success state is derived
 * from the mutation result, so it only appears after the backend confirmed
 * the save; failures never reset the local reading position.
 */
function PositionSaveIndicator({ status }: { status: PositionSaveStatus }) {
  if (status === 'idle') return null;
  if (status === 'saving') {
    return (
      <span className="reader-note" role="status">
        Сохранение…
      </span>
    );
  }
  if (status === 'saved') {
    return (
      <span className="reader-note" role="status">
        Позиция сохранена
      </span>
    );
  }
  return (
    <span className="reader-note reader-note--error" role="status">
      Не удалось сохранить позицию
    </span>
  );
}

/** Translate button + progress/error states of the optional translation. */
function TranslationControls({
  hasTranslation,
  translationActive,
  translationFailed,
  activeRun,
  newestRun,
  enqueue,
}: {
  hasTranslation: boolean;
  translationActive: boolean;
  translationFailed: boolean;
  activeRun: TranslationRun | null;
  newestRun: TranslationRun | null;
  enqueue: ReaderContentProps['enqueue'];
}) {
  if (translationActive && activeRun) {
    return (
      <p className="reader-note" role="status">
        Перевод выполняется: сегменты {activeRun.translated_count}/{activeRun.segment_count} ·{' '}
        {activeRun.model_name}
      </p>
    );
  }
  if (hasTranslation) {
    return (
      <p className="reader-note">
        Перевод готов ({newestRun?.translated_count}/{newestRun?.segment_count} сегментов,{' '}
        {newestRun?.model_name})
      </p>
    );
  }
  return (
    <div className="reader-translate">
      {translationFailed ? (
        <span className="reader-note reader-note--error">
          Предыдущий запуск перевода завершился с ошибкой
          {newestRun?.error_code ? ` (код: ${newestRun.error_code})` : ''}.
        </span>
      ) : (
        <span className="reader-note">Перевод ещё не выполнялся.</span>
      )}
      <button
        type="button"
        className="btn btn--primary"
        disabled={enqueue.isPending}
        onClick={() => {
          enqueue.reset();
          enqueue.mutate();
        }}
      >
        {enqueue.isPending ? 'Запуск…' : translationFailed ? 'Повторить перевод' : 'Перевести'}
      </button>
      {enqueue.isError ? <ErrorMessage error={enqueue.error} /> : null}
    </div>
  );
}

/** One rendered section: heading, provenance-aware paragraphs, EN/RU modes. */
function ReaderSection({
  section,
  position,
  mode,
  segmentIndex,
  hasTranslation,
}: {
  section: StructuredSectionJson;
  position: number;
  mode: ReaderMode;
  segmentIndex: Map<string, TranslatedSegment>;
  hasTranslation: boolean;
}) {
  const HeadingTag = section.heading_level && section.heading_level <= 2 ? 'h2' : 'h3';
  return (
    <section
      className="reader-section"
      id={`reader-section-${position}`}
      data-section-id={section.section_id}
    >
      <HeadingTag className="reader-section__heading">
        {sectionTitle(section)}
        {section.classification.label !== 'unclassified' ? (
          <span className="reader-section__label">{section.classification.label}</span>
        ) : null}
      </HeadingTag>
      {section.paragraphs.length === 0 ? (
        <p className="reader-paragraph reader-paragraph--empty">—</p>
      ) : (
        section.paragraphs.map((paragraph) => {
          const key = segmentKey(section.section_id, 'paragraph', paragraph.index);
          const segment = hasTranslation ? segmentIndex.get(key) : undefined;
          const page = firstParagraphPage(section, paragraph.index);
          return (
            <div
              key={paragraph.index}
              className="reader-paragraph"
              data-paragraph-index={paragraph.index}
            >
              <p className="reader-paragraph__text">{paragraph.text}</p>
              {mode !== 'original' ? (
                <p
                  className={`reader-paragraph__translation${
                    mode === 'parallel' ? ' reader-paragraph__translation--parallel' : ''
                  }`}
                >
                  {segment ? (
                    segment.translated_text
                  ) : (
                    <span className="reader-paragraph__missing">Перевод отсутствует</span>
                  )}
                </p>
              ) : null}
              {page !== null ? (
                <span className="reader-paragraph__provenance" title={`страница ${page}`}>
                  с. {page}
                </span>
              ) : null}
            </div>
          );
        })
      )}
    </section>
  );
}