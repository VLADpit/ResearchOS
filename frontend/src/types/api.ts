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

// ---------------------------------------------------------------------------
// Documents
// ---------------------------------------------------------------------------

export type DocumentStatus = 'uploaded' | 'pending' | 'processing' | 'completed' | 'failed';

export interface DocumentRecord {
  id: number;
  paper_id: number;
  original_filename: string;
  mime_type: string;
  file_size_bytes: number;
  sha256_checksum: string;
  status: DocumentStatus;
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

// ---------------------------------------------------------------------------
// Generic error envelope (FastAPI `detail`)
// ---------------------------------------------------------------------------

export interface ApiErrorBody {
  detail?: string | unknown;
}