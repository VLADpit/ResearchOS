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

/** sessionStorage key of the reading position for one document. */
export function readerPositionKey(documentId: number): string {
  return `researchos:reader:position:${documentId}`;
}