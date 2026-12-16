import type {
  StructuredDocumentJson,
  StructuredSectionJson,
  TranslatedSegment,
} from '../../types/api';

/** Reader display mode: original text, translation, or parallel EN/RU. */
export type ReaderMode = 'original' | 'translation' | 'parallel';

export const READER_MODE_LABELS: Readonly<Record<ReaderMode, string>> = {
  original: 'Оригинал',
  translation: 'Перевод',
  parallel: 'Параллельно',
};

/** Human-facing label of a structured section for the table of contents. */
export const SECTION_LABELS: Readonly<Record<string, string>> = {
  abstract: 'Аннотация',
  introduction: 'Введение',
  background: 'Предыстория',
  related_work: 'Связанные работы',
  methods: 'Методы',
  materials: 'Материалы',
  experiments: 'Эксперименты',
  results: 'Результаты',
  discussion: 'Обсуждение',
  limitations: 'Ограничения',
  conclusion: 'Заключение',
  acknowledgements: 'Благодарности',
  references: 'Литература',
  unclassified: 'Раздел',
};

/** One table-of-contents entry derived from a structured section. */
export interface TocEntry {
  sectionId: string;
  /** Position of the section within the artifact (stable order). */
  position: number;
  title: string;
  headingLevel: number | null;
  label: string;
  paragraphCount: number;
}

/** Build the table of contents from the structured payload (real IDs only). */
export function buildToc(document: StructuredDocumentJson): TocEntry[] {
  return document.sections.map((section, position) => ({
    sectionId: section.section_id,
    position,
    title: sectionTitle(section),
    headingLevel: section.heading_level,
    label: SECTION_LABELS[section.classification.label] ?? 'Раздел',
    paragraphCount: section.paragraphs.length,
  }));
}

/** Display title of one section: heading text, else the classified label. */
export function sectionTitle(section: StructuredSectionJson): string {
  if (section.heading) return section.heading;
  return SECTION_LABELS[section.classification.label] ?? 'Без заголовка';
}

/**
 * Stable identity key of a translation segment against the artifact:
 * ``(section_id, kind, paragraph_index)`` — the real coordinates persisted
 * with every segment. Headings carry paragraph_index -1 by contract.
 * Matching never compares texts and never fuzzy-matches.
 */
export function segmentKey(sectionId: string, kind: string, paragraphIndex: number): string {
  return `${sectionId}|${kind}|${paragraphIndex}`;
}

/** Index all segments of a run by their artifact coordinates. */
export function buildSegmentIndex(
  segments: TranslatedSegment[],
): Map<string, TranslatedSegment> {
  const index = new Map<string, TranslatedSegment>();
  for (const segment of segments) {
    index.set(segmentKey(segment.section_id, segment.kind, segment.paragraph_index), segment);
  }
  return index;
}

/** First source page of a paragraph (provenance display "с. N"). */
export function firstParagraphPage(section: StructuredSectionJson, index: number): number | null {
  const paragraph = section.paragraphs.find((candidate) => candidate.index === index);
  const span = paragraph?.spans[0];
  return span ? span.page_number : null;
}

/** Pixels above the scroll top that still count as "inside" an element. */
export const POSITION_ANCHOR_OFFSET_PX = 24;

/**
 * Stable identity of a reading position inside one structuring artifact.
 * Headings are never positions; only paragraph coordinates are used.
 */
export function positionKey(
  documentId: number,
  artifactId: number,
  sectionId: string,
  paragraphIndex: number,
): string {
  return `${documentId}:${artifactId}:${sectionId}:${paragraphIndex}`;
}

/** Resolved reading target: stable coordinates, never paragraph text. */
export interface ReadingPositionTarget {
  sectionId: string;
  paragraphIndex: number;
}

/**
 * Resolve the paragraph currently under the reading anchor of a scroll
 * container from stable `data-section-id` / `data-paragraph-index`
 * attributes. Text is never inspected: the answer is always a coordinate
 * pair that survives Original / Translation / Parallel mode switches.
 *
 * Returns `null` when the container holds no positionable paragraph (for
 * example only empty sections), so callers skip the save instead of
 * inventing a position.
 */
export function resolvePositionFromScroll(
  container: HTMLElement,
  anchorOffsetPx: number = POSITION_ANCHOR_OFFSET_PX,
): ReadingPositionTarget | null {
  const sections = Array.from(container.querySelectorAll<HTMLElement>('[data-section-id]'));
  if (sections.length === 0) return null;

  const anchor = container.scrollTop + anchorOffsetPx;
  let activeSection = sections[0];
  for (const section of sections) {
    // Sections render in document order; the last one that starts above the
    // anchor is the section being read.
    if (section.offsetTop <= anchor) activeSection = section;
    else break;
  }

  const sectionId = activeSection.dataset.sectionId;
  const paragraphs = Array.from(
    activeSection.querySelectorAll<HTMLElement>('[data-paragraph-index]'),
  );
  if (!sectionId || paragraphs.length === 0) return null;

  let activeParagraph = paragraphs[0];
  for (const paragraph of paragraphs) {
    if (paragraph.offsetTop <= anchor) activeParagraph = paragraph;
    else break;
  }

  const paragraphIndex = Number(activeParagraph.dataset.paragraphIndex);
  if (!Number.isInteger(paragraphIndex) || paragraphIndex < 0) return null;
  return { sectionId, paragraphIndex };
}