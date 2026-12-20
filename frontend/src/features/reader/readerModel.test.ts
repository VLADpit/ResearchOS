import { describe, expect, it } from 'vitest';
import {
  POSITION_ANCHOR_OFFSET_PX,
  buildSegmentIndex,
  buildToc,
  buildTocTree,
  firstParagraphPage,
  positionKey,
  resolvePositionFromScroll,
  sectionTitle,
  segmentKey,
  type TocEntry,
  type TocTreeNode,
} from './readerModel';
import type {
  StructuredDocumentJson,
  StructuredSectionJson,
  TranslatedSegment,
} from '../../types/api';

function section(overrides: Partial<StructuredSectionJson> = {}): StructuredSectionJson {
  return {
    section_id: 'sec-1',
    heading: '1 Introduction',
    heading_level: 1,
    heading_span: null,
    classification: { label: 'introduction', method: 'alias-map-1', evidence: 'alias_match' },
    paragraphs: [
      {
        index: 0,
        text: 'We study things.',
        spans: [{ page_number: 3, start_offset: 0, end_offset: 16, raw_text: 'We study things.' }],
      },
    ],
    ...overrides,
  };
}

function document(): StructuredDocumentJson {
  return {
    schema_version: 1,
    structurer_name: 'heuristic-segmenter',
    structurer_version: '0.1.0',
    page_count: 5,
    sections: [
      section(),
      section({
        section_id: 'sec-2',
        heading: '2 Methods',
        classification: { label: 'methods', method: 'alias-map-1', evidence: 'alias_match' },
      }),
    ],
  };
}

function segment(overrides: Partial<TranslatedSegment> = {}): TranslatedSegment {
  return {
    id: 1,
    paragraph_id: 'a'.repeat(64),
    section_position: 0,
    paragraph_index: 0,
    kind: 'paragraph',
    section_id: 'sec-1',
    source_text: 'We study things.',
    source_spans: [],
    translated_text: 'Мы изучаем вещи.',
    preservation_flags: {
      numbers_preserved: true,
      citations_preserved: true,
      formulas_preserved: true,
      unicode_preserved: true,
    },
    warnings: [],
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

describe('readerModel', () => {
  it('builds a table of contents from real section identifiers', () => {
    const toc = buildToc(document());
    expect(toc).toHaveLength(2);
    expect(toc[0]).toMatchObject({
      sectionId: 'sec-1',
      position: 0,
      title: '1 Introduction',
      label: 'Введение',
    });
    expect(toc[1].title).toBe('2 Methods');
  });

  it('falls back to the classified label when a heading is absent', () => {
    const preamble = section({ heading: null, heading_level: null });
    expect(sectionTitle(preamble)).toBe('Введение');
  });

  it('matches segments by artifact coordinates, never by text', () => {
    // The stored translation text intentionally differs from the source text:
    // matching must still succeed because it uses coordinates only.
    const index = buildSegmentIndex([segment({ translated_text: 'completely different text' })]);
    const key = segmentKey('sec-1', 'paragraph', 0);
    expect(index.get(key)?.translated_text).toBe('completely different text');
    // Unknown coordinates never match.
    expect(index.has(segmentKey('sec-1', 'paragraph', 5))).toBe(false);
    expect(index.has(segmentKey('sec-9', 'paragraph', 0))).toBe(false);
  });

  it('maps headings to paragraph_index -1', () => {
    const headingSegment = segment({ kind: 'heading', paragraph_index: -1 });
    const index = buildSegmentIndex([headingSegment]);
    expect(index.get(segmentKey('sec-1', 'heading', -1))).toBeDefined();
  });

  it('reports the first provenance page of a paragraph', () => {
    expect(firstParagraphPage(section(), 0)).toBe(3);
    expect(firstParagraphPage(section(), 9)).toBeNull();
  });

  it('scopes the reading position key by document, artifact and coordinates', () => {
    expect(positionKey(11, 21, 'sec-1', 3)).toBe('11:21:sec-1:3');
    // Different artifact -> different key (stale positions never collide).
    expect(positionKey(11, 22, 'sec-1', 3)).not.toBe(positionKey(11, 21, 'sec-1', 3));
  });

  it('resolves the reading target from stable data attributes, never text', () => {
    const container = globalThis.document.createElement('div');
    const sectionA = globalThis.document.createElement('section');
    sectionA.dataset.sectionId = 'sec-a';
    const sectionB = globalThis.document.createElement('section');
    sectionB.dataset.sectionId = 'sec-b';
    const paragraph = (index: number, top: number) => {
      const element = globalThis.document.createElement('div');
      element.dataset.paragraphIndex = String(index);
      Object.defineProperty(element, 'offsetTop', { value: top });
      return element;
    };
    Object.defineProperty(sectionA, 'offsetTop', { value: 0 });
    Object.defineProperty(sectionB, 'offsetTop', { value: 1000 });
    sectionA.append(paragraph(0, 10), paragraph(1, 500));
    sectionB.append(paragraph(0, 1010), paragraph(1, 1500));
    container.append(sectionA, sectionB);
    // jsdom has no layout: only the explicit offsetTop values are visible.
    container.scrollTop = 480;

    expect(resolvePositionFromScroll(container)).toEqual({
      sectionId: 'sec-a',
      paragraphIndex: 1,
    });
    container.scrollTop = 1490;
    expect(resolvePositionFromScroll(container)).toEqual({
      sectionId: 'sec-b',
      paragraphIndex: 1,
    });
    // Scrolled above everything: the first positionable paragraph wins.
    container.scrollTop = 0;
    expect(resolvePositionFromScroll(container)).toEqual({
      sectionId: 'sec-a',
      paragraphIndex: 0,
    });
  });

  it('returns null when the container has no positionable paragraph', () => {
    const container = globalThis.document.createElement('div');
    expect(resolvePositionFromScroll(container)).toBeNull();

    const emptySection = globalThis.document.createElement('section');
    emptySection.dataset.sectionId = 'sec-empty';
    container.append(emptySection);
    expect(resolvePositionFromScroll(container)).toBeNull();
  });

  it('uses the anchor offset when resolving the active paragraph', () => {
    const container = globalThis.document.createElement('div');
    const section = globalThis.document.createElement('section');
    section.dataset.sectionId = 'sec-a';
    const paragraph = globalThis.document.createElement('div');
    paragraph.dataset.paragraphIndex = '0';
    Object.defineProperty(paragraph, 'offsetTop', { value: POSITION_ANCHOR_OFFSET_PX });
    section.append(paragraph);
    container.append(section);
    container.scrollTop = 0;

    // The paragraph starts exactly at the anchor: it is the active one.
    expect(resolvePositionFromScroll(container)).toEqual({
      sectionId: 'sec-a',
      paragraphIndex: 0,
    });
  });
});

describe('buildTocTree (Task 07.7.3)', () => {
  /** Flat entry factory: the hierarchy must derive from the level alone. */
  function entry(sectionId: string, headingLevel: number | null, position: number): TocEntry {
    return {
      sectionId,
      position,
      title: sectionId,
      headingLevel,
      label: 'Раздел',
      paragraphCount: 1,
    };
  }

  /** Pre-order traversal: for the TOC this is exactly the document order. */
  function flatten(nodes: TocTreeNode[]): TocTreeNode[] {
    return nodes.flatMap((node) => [node, ...flatten(node.children)]);
  }

  it('nests subsections strictly by headingLevel', () => {
    const tree = buildTocTree([
      entry('a', 1, 0),
      entry('b', 2, 1),
      entry('c', 2, 2),
      entry('d', 1, 3),
    ]);
    expect(tree).toHaveLength(2);
    expect(tree[0].entry.sectionId).toBe('a');
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b', 'c']);
    expect(tree[1].entry.sectionId).toBe('d');
    expect(tree[1].children).toHaveLength(0);
    expect(tree[0].children[0].depth).toBe(1);
  });

  it('preserves the original order and never loses a heading', () => {
    const entries = [1, 2, 1, 3, null, 2].map((level, index) =>
      entry(`s-${index}`, level, index),
    );
    const flat = flatten(buildTocTree(entries));
    expect(flat.map((node) => node.entry.sectionId)).toEqual(entries.map((item) => item.sectionId));
    expect(flat).toHaveLength(entries.length);
  });

  it('collapses skipped heading levels instead of inventing phantom ancestors', () => {
    const tree = buildTocTree([
      entry('a', 1, 0),
      entry('b', 3, 1), // level 2 is missing: b nests directly under a
      entry('c', 4, 2),
      entry('d', 1, 3),
    ]);
    expect(tree).toHaveLength(2);
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b']);
    expect(tree[0].children[0].depth).toBe(1);
    expect(tree[0].children[0].children[0].entry.sectionId).toBe('c');
    expect(tree[0].children[0].children[0].depth).toBe(2);
    expect(tree[1].entry.sectionId).toBe('d');
  });

  it('treats a missing level as "one level below the current parent"', () => {
    const tree = buildTocTree([
      entry('a', 1, 0),
      entry('b', null, 1), // no explicit level: nests under a
      entry('c', 1, 2),
    ]);
    expect(tree).toHaveLength(2);
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b']);
    expect(tree[0].children[0].depth).toBe(1);
    expect(tree[1].children).toHaveLength(0);
  });

  it('starts at a root when the first heading lacks a level', () => {
    const tree = buildTocTree([entry('a', null, 0), entry('b', 2, 1)]);
    expect(tree).toHaveLength(1);
    expect(tree[0].depth).toBe(0);
    // "b" at level 2 is deeper than the fallback root level (1): it nests.
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b']);
  });

  it('degrades invalid level values (0, negative, non-integer) to the fallback', () => {
    const tree = buildTocTree([
      entry('a', 1, 0),
      entry('b', 0, 1), // invalid: nests under a
      entry('c', -2, 2), // invalid: nests deeper under the current parent
      entry('d', 1.5, 3), // invalid: nests deeper as well
      entry('e', 1, 4),
    ]);
    expect(tree).toHaveLength(2);
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b']);
    expect(tree[0].children[0].children[0].entry.sectionId).toBe('c');
    expect(tree[0].children[0].children[0].children[0].entry.sectionId).toBe('d');
    expect(tree[1].entry.sectionId).toBe('e');
  });

  it('roots a document that starts at a deeper explicit level', () => {
    const tree = buildTocTree([entry('a', 2, 0), entry('b', 3, 1), entry('c', 1, 2)]);
    expect(tree).toHaveLength(2);
    expect(tree[0].depth).toBe(0);
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b']);
    expect(tree[1].entry.sectionId).toBe('c');
  });

  it('keeps consecutive unlevelled headings nested without crashing', () => {
    const tree = buildTocTree([entry('a', 1, 0), entry('b', null, 1), entry('c', null, 2)]);
    expect(tree).toHaveLength(1);
    expect(tree[0].children.map((child) => child.entry.sectionId)).toEqual(['b']);
    expect(tree[0].children[0].children.map((child) => child.entry.sectionId)).toEqual(['c']);
    expect(tree[0].children[0].children[0].depth).toBe(2);
  });

  it('returns an empty tree for an empty section list', () => {
    expect(buildTocTree([])).toEqual([]);
  });
});