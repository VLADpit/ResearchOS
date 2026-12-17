import { describe, expect, it } from 'vitest';
import type { VisualRun } from '../../types/api';
import {
  VISUAL_ASSET_TYPE_LABELS,
  assetTypeLabel,
  selectVisualKindState,
  visualRunKind,
} from './visualModel';
import type { VisualAsset } from '../../types/api';

function run(overrides: Partial<VisualRun> = {}): VisualRun {
  return {
    id: 1,
    document_id: 11,
    source_extraction_id: 31,
    extractor_name: 'pypdf-embedded',
    extractor_version: '0.2.0',
    status: 'completed',
    attempts: 1,
    page_count: 3,
    asset_count: 2,
    error_code: null,
    warnings: [],
    completed_at: '2026-01-05T00:00:00Z',
    created_at: '2026-01-05T00:00:00Z',
    updated_at: '2026-01-05T00:01:00Z',
    ...overrides,
  };
}

describe('visualRunKind', () => {
  it('classifies runs strictly by the frozen extractor identity', () => {
    expect(visualRunKind(run({ extractor_name: 'pypdf-embedded' }))).toBe('embedded_raster');
    expect(visualRunKind(run({ extractor_name: 'pdfplumber-regions' }))).toBe('rendered_region');
  });

  it('never attributes an unknown extractor to V2 or V3', () => {
    expect(visualRunKind(run({ extractor_name: 'some-future-engine' }))).toBeNull();
  });
});

describe('selectVisualKindState', () => {
  it('picks the newest active/completed/failed run per method (newest-first input)', () => {
    const runs: VisualRun[] = [
      run({ id: 9, extractor_name: 'pdfplumber-regions', status: 'processing' }),
      run({ id: 8, extractor_name: 'pypdf-embedded', status: 'completed', asset_count: 4 }),
      run({ id: 7, extractor_name: 'pdfplumber-regions', status: 'failed', error_code: 'pdf_read_failed' }),
      run({ id: 6, extractor_name: 'pypdf-embedded', status: 'completed', asset_count: 1 }),
    ];
    const v2 = selectVisualKindState(runs, 'embedded_raster');
    expect(v2.hasAnyRun).toBe(true);
    expect(v2.activeRun).toBeNull();
    expect(v2.latestCompleted?.id).toBe(8);
    expect(v2.latestFailed).toBeNull();

    const v3 = selectVisualKindState(runs, 'rendered_region');
    expect(v3.activeRun?.id).toBe(9);
    expect(v3.latestCompleted).toBeNull();
    expect(v3.latestFailed?.id).toBe(7);
  });

  it('reports an empty state when a method has no runs', () => {
    const state = selectVisualKindState([run()], 'rendered_region');
    expect(state.hasAnyRun).toBe(false);
    expect(state.activeRun).toBeNull();
    expect(state.latestCompleted).toBeNull();
    expect(state.latestFailed).toBeNull();
  });
});

describe('assetTypeLabel', () => {
  it('maps known types and keeps unknown honest', () => {
    const asset = { asset_type: 'unknown' } as VisualAsset;
    expect(assetTypeLabel(asset)).toBe('Тип не определён');
    expect(assetTypeLabel({ asset_type: 'table' } as VisualAsset)).toBe(
      VISUAL_ASSET_TYPE_LABELS.table,
    );
  });
});