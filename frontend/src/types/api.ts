/**
 * TypeScript mirrors of the public ResearchOS API contracts.
 *
 * Every type here corresponds 1:1 to a Pydantic response schema on the
 * backend (`researchos.papers.schemas`, `researchos.documents.schemas`,
 * `researchos.documents.translation.schemas`). Field names must stay in sync
 * with the backend contract; no backend field is invented here.
 */

// ---------------------------------------------------------------------------
// Papers (Paper Discovery API)
// ---------------------------------------------------------------------------

export interface Author {
  name: string | null;
  author_id: string | null;
}

export interface Paper {
  id: number;
  source: string;
  external_id: string;
  title: string;
  doi: string | null;
  publication_year: number | null;
  publication_date: string | null;
  abstract: string | null;
  authors: Author[];
  created_at: string;
  updated_at: string;
}

/** Pagination envelope for paper search and library listings. */
export interface PaperSearchResponse {
  items: Paper[];
  total: number;
  page: number;
  per_page: number;
}

export interface PaperSearchRequest {
  query: string;
  page?: number;
  per_page?: number;
}

/** Deterministic sort orders of the library listing (backend `PaperListSort`). */
export type PaperSort = 'newest' | 'oldest' | 'title' | 'year_desc' | 'year_asc';

export const PAPER_SORT_LABELS: Readonly<Record<PaperSort, string>> = {
  newest: 'Сначала новые',
  oldest: 'Сначала старые',
  title: 'По названию (А→Я)',
  year_desc: 'По году (сначала новые)',
  year_asc: 'По году (сначала старые)',
};

/**
 * Server-side query of `GET /api/v1/papers`: filters, search and sorting are
 * applied in PostgreSQL before pagination, so `total` in the response
 * describes the filtered result set.
 */
export interface PaperListQuery {
  page?: number;
  per_page?: number;
  /** Case-insensitive substring search over title and DOI. */
  q?: string;
  is_favorite?: boolean;
  read_status?: ReadStatus;
  sort?: PaperSort;
}

// ---------------------------------------------------------------------------
// Workspace / personal library state (Task 07.3-T1)
// ---------------------------------------------------------------------------

export type ReadStatus = 'unread' | 'in_progress' | 'read';

export const READ_STATUS_LABELS: Readonly<Record<ReadStatus, string>> = {
  unread: 'Не прочитано',
  in_progress: 'Читаю',
  read: 'Прочитано',
};

export const READ_STATUS_SHORT_LABELS: Readonly<Record<ReadStatus, string>> = {
  unread: 'Не читал',
  in_progress: 'Читаю',
  read: 'Прочитано',
};

export interface PaperLibraryState {
  paper_id: number;
  is_favorite: boolean;
  read_status: ReadStatus;
}

/** Batch response of `GET /api/v1/papers/library-states` (Task 07.6.3). */
export interface PaperLibraryStateBatchResponse {
  items: PaperLibraryState[];
}

/** Partial update of library state; at least one field is required. */
export interface PatchLibraryStateRequest {
  is_favorite?: boolean;
  read_status?: ReadStatus;
}

// ---------------------------------------------------------------------------
// Reading position (Task 07.3-T2)
// ---------------------------------------------------------------------------

/** Saved reading position of one paper, pinned to one structuring artifact. */
export interface ReadingPosition {
  paper_id: number;
  document_id: number;
  structured_extraction_id: number;
  section_id: string;
  paragraph_index: number;
  updated_at: string;
}

/** Full replacement body of the reading position (PUT). */
export interface ReadingPositionUpdateRequest {
  document_id: number;
  structured_extraction_id: number;
  section_id: string;
  paragraph_index: number;
}

// ---------------------------------------------------------------------------
// Documents
// ---------------------------------------------------------------------------

export type DocumentStatus = 'uploaded' | 'pending' | 'processing' | 'completed' | 'failed';

/** Pipeline stage reported by the backend worker (complements `status`). */
export type DocumentProcessingStage =
  | 'queued'
  | 'downloading'
  | 'extracting'
  | 'structuring'
  | 'completed'
  | 'failed';

/** How the document file was attached to the paper. */
export type DocumentOrigin = 'manual_upload' | 'open_access';

export interface DocumentRecord {
  id: number;
  paper_id: number;
  original_filename: string;
  mime_type: string;
  file_size_bytes: number;
  sha256_checksum: string;
  status: DocumentStatus;
  /** Current pipeline stage; null only for rows predating stage tracking. */
  processing_stage: DocumentProcessingStage | null;
  /** Start of the current stage (safe elapsed display, no fake ETAs). */
  stage_started_at: string | null;
  origin: DocumentOrigin;
  /** Public OA source URL (query stripped); null for manual uploads. */
  source_url: string | null;
  attempts: number;
  error_code: string | null;
  created_at: string;
  updated_at: string;
}

export interface DocumentListResponse {
  items: DocumentRecord[];
  total: number;
  page: number;
  per_page: number;
}

export interface ExtractionPage {
  page_number: number;
  text: string;
}

export interface ExtractionWarning {
  code: string;
  message: string;
  page_number: number | null;
}

export interface ExtractionResult {
  id: number;
  document_id: number;
  parser_name: string;
  parser_version: string;
  run_at: string;
  page_count: number;
  extracted_metadata: Record<string, string | null>;
  pages: ExtractionPage[];
  warnings: ExtractionWarning[];
}

/** Latest-extraction envelope: `available=false` means `extraction=null`. */
export interface LatestExtractionResponse {
  available: boolean;
  extraction: ExtractionResult | null;
}

export interface StructuredWarning {
  code: string;
  message: string;
  page_number: number | null;
}

export interface StructuredExtraction {
  id: number;
  source_extraction_id: number;
  structurer_name: string;
  structurer_version: string;
  input_sha256: string;
  created_at: string;
  structured_data: Record<string, unknown>;
  warnings: StructuredWarning[];
}

export interface LatestStructuredExtractionResponse {
  available: boolean;
  extraction: StructuredExtraction | null;
}

// ---------------------------------------------------------------------------
// Open Access acquisition
// ---------------------------------------------------------------------------

export interface OACandidate {
  url: string;
  source_type: 'best_oa_location' | 'location' | string;
  landing_page_url: string | null;
  is_oa: boolean | null;
}

export interface OADiscoveryResponse {
  available: boolean;
  candidates: OACandidate[];
  closed_only: boolean;
  reason: 'no_locations' | 'locations_without_pdf' | null;
}

// ---------------------------------------------------------------------------
// Reader / structuring payload (typed view of `structured_data` JSON)
// ---------------------------------------------------------------------------

export interface SourceSpanJson {
  page_number: number;
  start_offset: number;
  end_offset: number;
  raw_text: string;
}

export interface StructuredParagraphJson {
  index: number;
  text: string;
  spans: SourceSpanJson[];
}

export interface StructuredSectionJson {
  section_id: string;
  heading: string | null;
  heading_level: number | null;
  heading_span: SourceSpanJson | null;
  classification: { label: string; method: string; evidence: string };
  paragraphs: StructuredParagraphJson[];
}

export interface StructuredDocumentJson {
  schema_version: number;
  structurer_name: string;
  structurer_version: string;
  page_count: number;
  sections: StructuredSectionJson[];
}

// ---------------------------------------------------------------------------
// Translation
// ---------------------------------------------------------------------------

export type TranslationRunStatus = 'pending' | 'processing' | 'completed' | 'failed';

export interface TranslationRun {
  id: number;
  source_extraction_id: number;
  provider_name: string;
  provider_version: string;
  model_name: string;
  source_language: string;
  target_language: string;
  status: TranslationRunStatus;
  attempts: number;
  segment_count: number;
  translated_count: number;
  error_code: string | null;
  created_at: string;
  updated_at: string;
}

export interface TranslationRunListResponse {
  items: TranslationRun[];
  total: number;
}

/** Response envelope of POST .../translate (202 created / 200 reused). */
export interface TranslateResponse {
  run: TranslationRun;
  created: boolean;
}

export type SegmentKind = 'heading' | 'paragraph';

export interface SegmentSourceSpan {
  page_number: number;
  start_offset: number;
  end_offset: number;
  raw_text: string;
}

export interface TranslationWarning {
  code: string;
  message: string;
  paragraph_id: string | null;
}

export interface PreservationFlags {
  numbers_preserved: boolean;
  citations_preserved: boolean;
  formulas_preserved: boolean;
  unicode_preserved: boolean;
}

/** One immutable translated segment; identity = (section_id, kind, index). */
export interface TranslatedSegment {
  id: number;
  paragraph_id: string;
  section_position: number;
  paragraph_index: number;
  kind: SegmentKind;
  section_id: string;
  source_text: string;
  source_spans: SegmentSourceSpan[];
  translated_text: string;
  preservation_flags: PreservationFlags;
  warnings: TranslationWarning[];
  created_at: string;
}

export interface TranslatedSegmentListResponse {
  items: TranslatedSegment[];
  total: number;
  page: number;
  per_page: number;
}

// ---------------------------------------------------------------------------
// Visual Assets (Task 07.4-V7; mirrors `researchos.documents.visuals.schemas`)
// ---------------------------------------------------------------------------

export type VisualExtractionRunStatus = 'pending' | 'processing' | 'completed' | 'failed';

/** Extraction method of one stored asset; V2 = embedded raster, V3 = rendered region. */
export type VisualAssetMethod = 'embedded_raster' | 'rendered_region';

export type VisualAssetType =
  | 'figure'
  | 'plot'
  | 'chart'
  | 'diagram'
  | 'photograph'
  | 'table'
  | 'equation_image'
  | 'unknown';

export type VisualAssetTypeSource = 'default' | 'caption_label' | 'heuristic' | 'manual';

/** Stable warning entry (codes only); informational entries may carry extra counters. */
export interface VisualWarningJson {
  code: string;
  page_number: number | null;
  count: number | null;
  [key: string]: unknown;
}

export interface VisualRun {
  id: number;
  document_id: number;
  source_extraction_id: number;
  extractor_name: string;
  extractor_version: string;
  status: VisualExtractionRunStatus;
  attempts: number;
  page_count: number;
  asset_count: number;
  error_code: string | null;
  warnings: VisualWarningJson[];
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

/** Response envelope of the two enqueue endpoints (202 created / 200 reused). */
export interface VisualEnqueueResponse {
  run: VisualRun;
  created: boolean;
}

export interface VisualRunListResponse {
  items: VisualRun[];
  total: number;
}

export interface VisualAsset {
  id: number;
  run_id: number;
  page_number: number;
  ordinal: number;
  method: VisualAssetMethod;
  asset_type: VisualAssetType;
  type_source: VisualAssetTypeSource;
  type_confidence: number | null;
  /**
   * [x0, y0, x1, y1] in PDF points (top-left origin, visible orientation,
   * MediaBox-absolute); always null for embedded_raster assets — placement
   * is never fabricated (design §16.3.1).
   */
  bbox: number[] | null;
  page_rotation: number | null;
  pixel_width: number | null;
  pixel_height: number | null;
  mime_type: string;
  file_size_bytes: number;
  content_sha256: string;
  source_xref: number | null;
  caption_text: string | null;
  caption_number: number | null;
  caption_kind: string | null;
  caption_confidence: number | null;
  caption_position: string | null;
  caption_provenance: Record<string, unknown> | null;
  group_key: string | null;
  ambiguity_flags: string[];
  warnings: VisualWarningJson[];
  created_at: string;
}

export interface VisualAssetListResponse {
  items: VisualAsset[];
  total: number;
  page: number;
  per_page: number;
}

// ---------------------------------------------------------------------------
// Translation provider settings
// (mirrors `researchos.documents.translation.settings_schemas`)
// ---------------------------------------------------------------------------

/** Fixed registry vocabulary of translation providers (backend `KNOWN_PROVIDER_NAMES`). */
export type TranslationProviderName = 'openai_compatible' | 'local_llama';

/** Pinned checkpoint of the local Llama.cpp provider (backend `LOCAL_MODEL_NAME`). */
export const LOCAL_LLAMA_MODEL_NAME = 'qwen3-1.7b-q8_0';

/**
 * One provider's settings as returned by the API: non-secret runtime
 * material only, plus the `api_key_set` flag. The stored key is never
 * returned — an empty key field in the UI must never be pre-filled.
 */
export interface ProviderSettingsView {
  provider_name: string;
  provider_version: string;
  configured: boolean;
  is_active: boolean;
  base_url: string | null;
  default_model_name: string | null;
  timeout_seconds: number | null;
  api_key_set: boolean;
  created_at: string | null;
  updated_at: string | null;
}

/** Response envelope of `GET /documents/translation/providers`. */
export interface ProviderSettingsListResponse {
  active_provider: string | null;
  providers: ProviderSettingsView[];
}

/**
 * PUT body creating or fully replacing one provider's settings. An omitted
 * or empty `api_key` preserves the previously stored key; `timeout_seconds`
 * is bounded to `(0, 3600]`. `local_llama` rejects `base_url`/`api_key` and
 * pins its model, so neither field is ever sent for it.
 */
export interface ProviderSettingsUpsertRequest {
  base_url?: string;
  default_model_name?: string;
  timeout_seconds?: number;
  api_key?: string;
}

/** Stable outcome codes of `POST .../test-connection` (backend `TestConnectionResult`). */
export type TestConnectionResult =
  | 'success'
  | 'unauthorized'
  | 'unreachable'
  | 'timeout'
  | 'unexpected_status'
  | 'disabled';

/**
 * Optional body of the test-connection probe: a candidate configuration
 * probed **without saving**; an omitted `api_key` falls back to the stored
 * key server-side.
 */
export interface TestConnectionRequest {
  base_url?: string;
  timeout_seconds?: number;
  api_key?: string;
}

/** Outcome of one connectivity probe; never carries raw provider bodies. */
export interface TestConnectionResponse {
  provider_name: string;
  ok: boolean;
  result: TestConnectionResult;
  message: string;
}

// ---------------------------------------------------------------------------
// Generic error envelope (FastAPI `detail`)
// ---------------------------------------------------------------------------

export interface ApiErrorBody {
  detail?: string | unknown;
}