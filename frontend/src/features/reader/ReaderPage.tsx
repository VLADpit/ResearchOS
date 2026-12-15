import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { Link, useParams } from 'react-router-dom';
import { EmptyState } from '../../components/EmptyState';
import { ErrorMessage } from '../../components/ErrorMessage';
import { Spinner } from '../../components/Spinner';
import {
  useAllTranslationSegments,
  useEnqueueTranslation,
  useReaderDocument,
  useReaderStructured,
  useReaderTranslationRuns,
} from '../../hooks/useReader';
import type {
  StructuredDocumentJson,
  StructuredSectionJson,
  TranslationRun,
  TranslatedSegment,
} from '../../types/api';
import {
  READER_MODE_LABELS,
  buildSegmentIndex,
  buildToc,
  firstParagraphPage,
  readerPositionKey,
  sectionTitle,
  segmentKey,
  type ReaderMode,
  type TocEntry,
} from './readerModel';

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

  const doc = document.data;
  const parsed = useMemo(
    () => (artifact ? parseStructuredDocument(artifact.structured_data) : null),
    [artifact],
  );
  const segmentIndex = useMemo(() => buildSegmentIndex(segments.data ?? []), [segments.data]);
  const toc = useMemo(() => (parsed ? buildToc(parsed) : []), [parsed]);

  // Restore the reading position once the content is first rendered.
  const hasContent = parsed !== null;
  useLayoutEffect(() => {
    if (documentId === null || !hasContent) return;
    const stored = sessionStorage.getItem(readerPositionKey(documentId));
    const position = stored ? Number(stored) : 0;
    if (Number.isFinite(position) && position > 0 && scrollRef.current) {
      scrollRef.current.scrollTop = position;
    }
    // Runs once when the content appears; later renders must not fight the user.
  }, [hasContent, documentId]);

  // Keep the reading position stable across mode switches.
  useLayoutEffect(() => {
    if (scrollRef.current && savedPosition.current > 0) {
      scrollRef.current.scrollTop = savedPosition.current;
    }
  }, [mode]);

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
      <nav className="breadcrumb" aria-label="Навигация">
        <Link to="/">Библиотека</Link>
        <span aria-hidden="true"> / </span>
        <Link to={backHref}>Статья #{paperId}</Link>
        <span aria-hidden="true"> / </span>
        <span>Читалка</span>
      </nav>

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
          origin={doc.origin}
          mode={mode}
          onModeChange={setMode}
          scrollRef={scrollRef}
          savedPosition={savedPosition}
          toc={toc}
          segmentIndex={segmentIndex}
          segmentsPending={completedRunId !== null && segments.isPending}
          segmentsError={segments.isError ? segments.error : null}
          onSegmentsRetry={() => void segments.refetch()}
          activeRun={runActive ? newestRun : null}
          newestRun={newestRun}
          enqueue={enqueue}
        />
      ) : null}
    </div>
  );
}
interface ReaderContentProps {
  parsed: StructuredDocumentJson;
  artifactId: number;
  documentId: number;
  origin: string;
  mode: ReaderMode;
  onModeChange: (mode: ReaderMode) => void;
  scrollRef: RefObject<HTMLDivElement | null>;
  savedPosition: RefObject<number>;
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
}

/** Article body: TOC sidebar, mode switcher, warnings and section content. */
function ReaderContent({
  parsed,
  documentId,
  origin,
  mode,
  onModeChange,
  scrollRef,
  savedPosition,
  toc,
  segmentIndex,
  segmentsPending,
  segmentsError,
  onSegmentsRetry,
  activeRun,
  newestRun,
  enqueue,
}: ReaderContentProps) {
  const hasTranslation = newestRun?.status === 'completed';
  const translationActive = activeRun !== null;
  const translationFailed = newestRun?.status === 'failed';

  const capturePosition = () => {
    if (scrollRef.current) savedPosition.current = scrollRef.current.scrollTop;
    sessionStorage.setItem(readerPositionKey(documentId), String(savedPosition.current));
  };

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
        </header>

        {segmentsPending ? <p className="reader-note">Загрузка переведённых сегментов…</p> : null}
        {segmentsError ? (
          <ErrorMessage error={segmentsError} onRetry={onSegmentsRetry} />
        ) : null}

        <div
          className="reader-scroll"
          ref={scrollRef}
          onScroll={capturePosition}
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
    <section className="reader-section" id={`reader-section-${position}`}>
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
            <div key={paragraph.index} className="reader-paragraph">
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