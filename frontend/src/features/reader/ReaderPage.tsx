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
  buildTocTree,
  firstParagraphPage,
  positionKey,
  resolvePositionFromScroll,
  sectionTitle,
  segmentKey,
  type ReaderMode,
  type ReadingPositionTarget,
  type TocTreeNode,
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
  // Task 07.7.2: the segment source is the newest run that can actually
  // supply segments. Segments stream in while the run is still pending or
  // processing, and a fresh failed run never hides segments of an earlier
  // completed run. A failed run without any usable run means "no translation".
  const segmentRun = runs.data?.items.find((run) => run.status !== 'failed') ?? null;
  const segments = useAllTranslationSegments(documentId ?? -1, segmentRun);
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
  // Task 07.7.3: the sidebar renders the tree nested strictly by headingLevel.
  const tocTree = useMemo(() => buildTocTree(toc), [toc]);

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
          tocTree={tocTree}
          segmentIndex={segmentIndex}
          segmentRun={segmentRun}
          segmentsPending={segmentRun !== null && segments.isPending}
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
  tocTree: TocTreeNode[];
  segmentIndex: Map<string, TranslatedSegment>;
  /** Newest run that can supply segments (active, completed or null). */
  segmentRun: TranslationRun | null;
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
  tocTree,
  segmentIndex,
  segmentRun,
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
        <ol className="reader-toc__list" role="list">
          <TocItems nodes={tocTree} onSelect={scrollToSection} />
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
            segmentRun={segmentRun}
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

        {/* Task 07.7.2: translation/parallel modes without any usable run
            must say so honestly instead of rendering empty placeholders. */}
        {mode !== 'original' && segmentRun === null ? (
          <p className="reader-note" role="status">
            {translationFailed
              ? 'Перевод недоступен: запуск перевода завершился с ошибкой.'
              : 'Перевод ещё не выполнялся — запустите его кнопкой «Перевести».'}
          </p>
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
              segmentRun={segmentRun}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * Recursive table-of-contents items (Task 07.7.3): nested `<ol>` levels mirror
 * the `headingLevel` hierarchy, keyboard navigation works natively (buttons are
 * focusable, Enter/Space activate) and the scroll target is unchanged.
 * Depth classes are capped so deep artifacts cannot overflow the sidebar.
 */
function TocItems({
  nodes,
  onSelect,
}: {
  nodes: TocTreeNode[];
  onSelect: (position: number) => void;
}) {
  return (
    <>
      {nodes.map((node) => (
        <li
          key={node.entry.sectionId}
          className={`reader-toc__item reader-toc__item--depth-${Math.min(node.depth, 3)}`}
        >
          <button
            type="button"
            className="reader-toc__link"
            onClick={() => onSelect(node.entry.position)}
            title={node.entry.label}
          >
            {node.entry.title}
          </button>
          {node.children.length > 0 ? (
            <ol className="reader-toc__list reader-toc__list--nested" role="list">
              <TocItems nodes={node.children} onSelect={onSelect} />
            </ol>
          ) : null}
        </li>
      ))}
    </>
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

/**
 * Translate button + honest state reporting of the optional translation
 * (Task 07.7.2). A queued run never shows a fake "0/N" progress counter:
 * the fraction renders only for a confirmed `processing` status.
 */
function TranslationControls({
  segmentRun,
  activeRun,
  newestRun,
  enqueue,
}: {
  segmentRun: TranslationRun | null;
  activeRun: TranslationRun | null;
  newestRun: TranslationRun | null;
  enqueue: ReaderContentProps['enqueue'];
}) {
  if (activeRun) {
    return (
      <p className="reader-note" role="status">
        {activeRun.status === 'processing'
          ? `Перевод выполняется: сегменты ${activeRun.translated_count}/${activeRun.segment_count} · ${activeRun.model_name}`
          : 'Перевод в очереди: обработка ещё не началась.'}
      </p>
    );
  }
  if (segmentRun?.status === 'completed') {
    const newerRunFailed =
      newestRun !== null && newestRun.status === 'failed' && newestRun.id !== segmentRun.id;
    return (
      <p className="reader-note">
        Перевод готов ({segmentRun.translated_count}/{segmentRun.segment_count} сегментов,{' '}
        {segmentRun.model_name})
        {newerRunFailed ? (
          <span className="reader-note reader-note--error">
            {' '}
            · Последний запуск завершился с ошибкой
            {newestRun.error_code ? ` (код: ${newestRun.error_code})` : ''}: показаны сегменты
            предыдущего успешного запуска.
          </span>
        ) : null}
      </p>
    );
  }
  const translationFailed = newestRun?.status === 'failed';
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

/**
 * Honest placeholder of one untranslated paragraph (Task 07.7.2): while the
 * run is still active the segment is "waiting for translation"; once the run
 * is terminal the missing segment is reported as absent.
 */
function TranslationPlaceholder({ active }: { active: boolean }) {
  return active ? (
    <span className="reader-paragraph__pending" role="status">
      Ожидает перевода…
    </span>
  ) : (
    <span className="reader-paragraph__missing">Перевод сегмента отсутствует</span>
  );
}

/**
 * One rendered section: heading, provenance-aware paragraphs and strict mode
 * semantics (Task 07.7.2):
 * - `original`: only the source text;
 * - `translation`: only the translation, the original never duplicates it;
 * - `parallel`: source and translation paired in one block, order preserved.
 * Segments match strictly by (section_id, kind, paragraph_index) coordinates.
 */
function ReaderSection({
  section,
  position,
  mode,
  segmentIndex,
  segmentRun,
}: {
  section: StructuredSectionJson;
  position: number;
  mode: ReaderMode;
  segmentIndex: Map<string, TranslatedSegment>;
  segmentRun: TranslationRun | null;
}) {
  const HeadingTag = section.heading_level && section.heading_level <= 2 ? 'h2' : 'h3';
  // A pending placeholder is honest only while a run is actually active.
  const translationActive = segmentRun !== null && segmentRun.status !== 'completed';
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
          const segment = segmentIndex.get(key);
          const translation = segment ? segment.translated_text : null;
          const page = firstParagraphPage(section, paragraph.index);
          return (
            <div
              key={paragraph.index}
              className="reader-paragraph"
              data-paragraph-index={paragraph.index}
            >
              {mode === 'parallel' ? (
                <div className="reader-paragraph__pair reader-paragraph__pair--parallel">
                  <p className="reader-paragraph__text">{paragraph.text}</p>
                  {translation !== null ? (
                    <p className="reader-paragraph__translation">{translation}</p>
                  ) : (
                    <TranslationPlaceholder active={translationActive} />
                  )}
                </div>
              ) : mode === 'translation' ? (
                translation !== null ? (
                  <p className="reader-paragraph__text">{translation}</p>
                ) : (
                  <TranslationPlaceholder active={translationActive} />
                )
              ) : (
                <p className="reader-paragraph__text">{paragraph.text}</p>
              )}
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