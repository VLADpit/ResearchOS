"""PostgreSQL integration tests for :class:`TranslationRepository`.

Exercises the repository against the dedicated migrated test database
provided by the shared ``pg_session`` fixture (PostgreSQL only, no SQLite).
Helpers build the paper → document → extraction → structured-artifact chain
each translation run needs as its foreign-key anchor, and compute segment
identity keys with the real :func:`compute_paragraph_id` so the tests run on
production-shaped 64-hex ids.
"""

import asyncio
import dataclasses

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from researchos.documents.models import Document, ExtractionResult, StructuredExtraction
from researchos.documents.translation.dto import compute_paragraph_id
from researchos.documents.translation.models import (
    SegmentKind,
    TranslationRun,
    TranslationRunStatus,
)
from researchos.documents.translation.repository import (
    TranslatedSegmentInput,
    TranslationRepository,
    TranslationRunInput,
)
from researchos.papers.models import Paper

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64


async def _create_artifact(
    pg_session: AsyncSession, external_id: str = "W1"
) -> StructuredExtraction:
    """Build a committed paper → document → extraction → artifact chain."""
    paper = Paper(source="openalex", external_id=external_id, title=f"Paper {external_id}")
    pg_session.add(paper)
    await pg_session.commit()
    document = Document(
        paper_id=paper.id,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        file_size_bytes=12345,
        sha256_checksum=_SHA_A,
        storage_key="aa/" + _SHA_A + ".pdf",
    )
    pg_session.add(document)
    await pg_session.commit()
    result = ExtractionResult(
        document_id=document.id,
        parser_name="pypdf",
        parser_version="0.0.1",
        page_count=1,
        extracted_metadata={},
        pages=[{"page_number": 1, "text": "Hello"}],
        warnings=[],
    )
    pg_session.add(result)
    await pg_session.commit()
    artifact = StructuredExtraction(
        source_extraction_id=result.id,
        structurer_name="heuristic-segmenter",
        structurer_version="0.1.0",
        input_sha256=_SHA_A,
        structured_data={"schema_version": 1, "sections": []},
        warnings=[],
    )
    pg_session.add(artifact)
    await pg_session.commit()
    return artifact


def _run_input(artifact: StructuredExtraction, **overrides: object) -> TranslationRunInput:
    """Enqueue input for the artifact with overridable dedupe-key fields."""
    kwargs: dict[str, object] = {
        "source_extraction_id": artifact.id,
        "provider_name": "openai-compatible",
        "provider_version": "0.1.0",
        "model_name": "gpt-test",
        "input_sha256": _SHA_A,
        "glossary_sha256": _SHA_B,
        "provider_params_sha256": _SHA_C,
        "segment_count": 3,
    }
    kwargs.update(overrides)
    return TranslationRunInput(**kwargs)


def _segment_input(
    artifact: StructuredExtraction,
    section_position: int,
    paragraph_index: int,
    *,
    kind: str = SegmentKind.PARAGRAPH.value,
    section_id: str | None = None,
    source_text: str = "Source text",
    translated_text: str = "Переведённый текст",
) -> TranslatedSegmentInput:
    """One segment input with a real positional identity key."""
    resolved_section_id = section_id if section_id is not None else f"sec-{section_position}"
    return TranslatedSegmentInput(
        paragraph_id=compute_paragraph_id(artifact.id, resolved_section_id, kind, paragraph_index),
        section_position=section_position,
        kind=kind,
        paragraph_index=paragraph_index,
        source_text=source_text,
        source_spans=[{"page_number": 1, "start_offset": 0, "end_offset": 11}],
        section_id=resolved_section_id,
        translated_text=translated_text,
        preservation_flags={
            "numbers_preserved": True,
            "citations_preserved": True,
            "formulas_preserved": True,
            "unicode_preserved": True,
        },
        warnings=[],
    )


async def _translated_count(pg_session: AsyncSession, run_id: int) -> int:
    """Read the fresh counter value from PostgreSQL, bypassing the identity map."""
    value = await pg_session.scalar(
        select(TranslationRun.translated_count).where(TranslationRun.id == run_id)
    )
    assert value is not None
    return value


class TestTranslationRunRepository:
    async def test_create_and_read(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        glossary = (
            {
                "source_term": "embedding",
                "target_term": "эмбеддинг",
                "description": None,
                "case_sensitive": True,
            },
        )
        run_input = _run_input(
            artifact,
            glossary=glossary,
            provider_params={"temperature": 0.2, "prompt_template_version": "v1"},
        )
        run = await repo.create(run_input)
        await pg_session.commit()
        assert run.id is not None
        assert run.status == TranslationRunStatus.PENDING
        assert run.source_language == "en" and run.target_language == "ru"
        assert run.attempts == 0 and run.translated_count == 0
        assert run.segment_count == 3
        assert run.processing_token is None and run.lease_expires_at is None
        assert run.error_code is None and run.error_message is None
        assert run.created_at is not None and run.created_at.tzinfo is not None

        fetched = await repo.get_by_id(run.id)
        assert fetched is not None
        assert fetched.glossary == [dict(entry) for entry in glossary]
        assert fetched.provider_params == {"temperature": 0.2, "prompt_template_version": "v1"}
        assert fetched.glossary_sha256 == _SHA_B

    async def test_get_by_id_missing_returns_none(self, pg_session: AsyncSession) -> None:
        repo = TranslationRepository(pg_session)
        assert await repo.get_by_id(999999) is None

    async def test_get_active_by_dedupe_key(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await repo.create(_run_input(artifact))
        await pg_session.commit()

        found = await repo.get_active_by_dedupe_key(_run_input(artifact))
        assert found is not None and found.id == run.id

        # A different model_name is a different dedupe key (§8.2).
        other = dataclasses.replace(_run_input(artifact), model_name="other-model")
        assert await repo.get_active_by_dedupe_key(other) is None

        # Terminal runs are not active (§8.2.2): the lookup must not see them.
        await pg_session.execute(
            update(TranslationRun)
            .where(TranslationRun.id == run.id)
            .values(status=TranslationRunStatus.COMPLETED.value)
        )
        await pg_session.commit()
        assert await repo.get_active_by_dedupe_key(_run_input(artifact)) is None
        assert (await repo.get_by_id(run.id)) is not None

    async def test_create_or_reuse_active_same_key(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        first, inserted = await repo.create_or_reuse_active(_run_input(artifact))
        await pg_session.commit()
        assert inserted is True

        second, inserted_again = await repo.create_or_reuse_active(_run_input(artifact))
        await pg_session.commit()
        assert inserted_again is False
        assert second.id == first.id

        runs = await repo.list_for_extraction(artifact.id)
        assert len(runs) == 1 and runs[0].id == first.id

    async def test_create_or_reuse_active_after_terminal(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        first, _ = await repo.create_or_reuse_active(_run_input(artifact))
        await pg_session.commit()
        await pg_session.execute(
            update(TranslationRun)
            .where(TranslationRun.id == first.id)
            .values(status=TranslationRunStatus.FAILED.value)
        )
        await pg_session.commit()

        # A terminal predecessor is only continued by a new run (§8.2.2).
        second, inserted = await repo.create_or_reuse_active(_run_input(artifact))
        await pg_session.commit()
        assert inserted is True
        assert second.id != first.id

        runs = await repo.list_for_extraction(artifact.id)
        assert [run.id for run in runs] == [first.id, second.id]

    async def test_concurrent_identical_creates_dedupe(
        self, pg_session: AsyncSession, test_database_url: str
    ) -> None:
        artifact = await _create_artifact(pg_session)
        # Two independent engines/sessions race the same active dedupe key;
        # the partial unique index must leave exactly one run.
        factory = async_sessionmaker(
            create_async_engine(test_database_url, poolclass=NullPool),
            expire_on_commit=False,
            class_=AsyncSession,
        )

        async def insert_once() -> bool:
            async with factory() as session:
                repo = TranslationRepository(session)
                async with session.begin():
                    _, inserted = await repo.create_or_reuse_active(_run_input(artifact))
                return inserted

        inserted_flags = await asyncio.gather(insert_once(), insert_once())
        assert sorted(inserted_flags) == [False, True]

        repo = TranslationRepository(pg_session)
        runs = await repo.list_for_extraction(artifact.id)
        assert len(runs) == 1

    async def test_get_for_extraction_ownership(self, pg_session: AsyncSession) -> None:
        artifact_a = await _create_artifact(pg_session, "W1")
        artifact_b = await _create_artifact(pg_session, "W2")
        repo = TranslationRepository(pg_session)
        run = await repo.create(_run_input(artifact_a))
        await pg_session.commit()
        assert run.id is not None

        assert (await repo.get_for_extraction(run.id, artifact_a.id)) is not None
        # Another artifact's run is invisible: no cross-artifact leak.
        assert await repo.get_for_extraction(run.id, artifact_b.id) is None
        assert await repo.get_for_extraction(999999, artifact_a.id) is None

    async def test_list_for_extraction_orders_by_id(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        ids = []
        for index in range(3):
            run = await repo.create(
                _run_input(
                    artifact, model_name=f"model-{index}", input_sha256=format(index, "064x")
                )
            )
            ids.append(run.id)
        await pg_session.commit()

        runs = await repo.list_for_extraction(artifact.id)
        assert [run.id for run in runs] == sorted(ids)
        assert await repo.list_for_extraction(999999) == []

    async def test_create_invalid_source_extraction_fk_not_hidden(
        self, pg_session: AsyncSession
    ) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        with pytest.raises(IntegrityError):
            await repo.create(_run_input(artifact, source_extraction_id=999999))
        await pg_session.rollback()


async def _committed_run(
    pg_session: AsyncSession, artifact: StructuredExtraction, **overrides: object
) -> TranslationRun:
    """Create and commit one run for the artifact."""
    repo = TranslationRepository(pg_session)
    run = await repo.create(_run_input(artifact, **overrides))
    await pg_session.commit()
    return run


class TestTranslatedSegmentRepository:
    async def test_insert_and_read_segment(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact)
        assert run.id is not None
        segment_input = _segment_input(artifact, 0, 0, translated_text="Первый абзац")

        segment, inserted = await repo.insert_segment(run.id, segment_input)
        await pg_session.commit()
        assert inserted is True

        fetched = await repo.get_segment(run.id, segment_input.paragraph_id)
        assert fetched is not None
        assert fetched.id == segment.id
        assert fetched.translated_text == "Первый абзац"
        assert fetched.source_text == segment_input.source_text
        assert fetched.source_spans == [dict(span) for span in segment_input.source_spans]
        assert fetched.preservation_flags == dict(segment_input.preservation_flags)
        assert fetched.warnings == []
        assert fetched.created_at is not None and fetched.created_at.tzinfo is not None

        # A segment of another run is never visible under this run.
        assert await repo.get_segment(run.id + 1000, segment_input.paragraph_id) is None
        assert await repo.count_segments(run.id) == 1
        assert await _translated_count(pg_session, run.id) == 1

    async def test_segments_ordered_deterministically(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact, segment_count=5)
        assert run.id is not None

        # Inserted deliberately out of order; reads must return the total
        # order of §4.3: section_position then paragraph_index (heading -1).
        inputs = [
            _segment_input(artifact, 1, 1, section_id="sec-1"),
            _segment_input(artifact, 0, -1, kind=SegmentKind.HEADING.value, section_id="sec-0"),
            _segment_input(artifact, 1, 0, section_id="sec-1"),
            _segment_input(artifact, 0, 1, section_id="sec-0"),
            _segment_input(artifact, 0, 0, section_id="sec-0"),
        ]
        for segment_input in inputs:
            await repo.insert_segment(run.id, segment_input)
        await pg_session.commit()

        ordered = await repo.list_segments(run.id)
        assert [(s.section_position, s.paragraph_index) for s in ordered] == [
            (0, -1),
            (0, 0),
            (0, 1),
            (1, 0),
            (1, 1),
        ]

    async def test_pagination_and_total(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact, segment_count=5)
        assert run.id is not None
        inputs = [_segment_input(artifact, 0, index, section_id="sec-0") for index in range(5)]
        await repo.insert_segments(run.id, inputs)
        await pg_session.commit()

        page_one, total = await repo.list_segments_page(run.id, page=1, per_page=2)
        page_two, _ = await repo.list_segments_page(run.id, page=2, per_page=2)
        page_three, _ = await repo.list_segments_page(run.id, page=3, per_page=2)
        assert total == 5
        assert [s.paragraph_index for s in page_one] == [0, 1]
        assert [s.paragraph_index for s in page_two] == [2, 3]
        assert [s.paragraph_index for s in page_three] == [4]
        assert await repo.list_segments_page(999999) == ([], 0)

    @pytest.mark.parametrize(("page", "per_page"), [(0, 20), (-1, 20), (1, 0), (1, 101)])
    async def test_invalid_pagination_rejected(
        self, pg_session: AsyncSession, page: int, per_page: int
    ) -> None:
        repo = TranslationRepository(pg_session)
        with pytest.raises(ValueError):
            await repo.list_segments_page(1, page=page, per_page=per_page)

    async def test_duplicate_paragraph_id_is_explicit_no_overwrite(
        self, pg_session: AsyncSession
    ) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact)
        assert run.id is not None
        first_input = _segment_input(artifact, 0, 0, translated_text="Первый")
        first, inserted = await repo.insert_segment(run.id, first_input)
        await pg_session.commit()
        assert inserted is True

        # Same identity key, different translation: never an overwrite (§8.3),
        # never a counter increment, and the original text stays untouched.
        duplicate = dataclasses.replace(first_input, translated_text="Другой текст")
        returned, inserted_again = await repo.insert_segment(run.id, duplicate)
        await pg_session.commit()
        assert inserted_again is False
        assert returned.id == first.id
        assert returned.translated_text == "Первый"
        assert returned.source_text == first_input.source_text
        assert await repo.count_segments(run.id) == 1
        assert await _translated_count(pg_session, run.id) == 1

    async def test_duplicate_position_key_is_explicit(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact)
        assert run.id is not None
        first_input = _segment_input(artifact, 0, 0, section_id="sec-0")
        first, inserted = await repo.insert_segment(run.id, first_input)
        await pg_session.commit()
        assert inserted is True

        # Same (run_id, section_position, paragraph_index) but a different
        # identity key (a different section_id feeds the hash): the positional
        # unique constraint rejects it and the surviving row is returned.
        positional = _segment_input(artifact, 0, 0, section_id="sec-OTHER")
        assert positional.paragraph_id != first_input.paragraph_id
        returned, inserted_again = await repo.insert_segment(run.id, positional)
        await pg_session.commit()
        assert inserted_again is False
        assert returned.id == first.id
        assert returned.paragraph_id == first_input.paragraph_id
        assert await repo.count_segments(run.id) == 1
        assert await _translated_count(pg_session, run.id) == 1

    async def test_translated_count_consistency(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact, segment_count=3)
        assert run.id is not None

        segment_a = _segment_input(artifact, 0, 0, section_id="sec-0")
        segment_b = _segment_input(artifact, 0, 1, section_id="sec-0")
        await repo.insert_segment(run.id, segment_a)
        await repo.insert_segment(run.id, segment_b)
        await pg_session.commit()
        assert await _translated_count(pg_session, run.id) == 2

        # A duplicate never inflates the counter (§8.4).
        await repo.insert_segment(run.id, dataclasses.replace(segment_a, translated_text="X"))
        await pg_session.commit()
        assert await _translated_count(pg_session, run.id) == 2
        assert await repo.count_segments(run.id) == 2

    async def test_counter_capped_at_segment_count(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact, segment_count=1)
        assert run.id is not None
        run_id = run.id  # captured before the rollback expires ORM instances

        await repo.insert_segment(run_id, _segment_input(artifact, 0, 0, section_id="sec-0"))
        await pg_session.commit()
        assert await _translated_count(pg_session, run_id) == 1

        # A further segment would push the counter past segment_count: the
        # SQL guard rejects it and the caller rolls the whole unit of work
        # back, so neither the segment nor the counter moves.
        with pytest.raises(RuntimeError, match="segment_count"):
            await repo.insert_segment(run_id, _segment_input(artifact, 0, 1, section_id="sec-0"))
        await pg_session.rollback()
        assert await repo.count_segments(run_id) == 1
        assert await _translated_count(pg_session, run_id) == 1

    async def test_batch_insert_with_duplicates(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact, segment_count=5)
        assert run.id is not None

        # One segment already persisted before the batch.
        existing_input = _segment_input(artifact, 0, 0, section_id="sec-0")
        existing, _ = await repo.insert_segment(run.id, existing_input)
        await pg_session.commit()

        segment_b = _segment_input(artifact, 0, 1, section_id="sec-0")
        segment_c = _segment_input(
            artifact, 1, -1, kind=SegmentKind.HEADING.value, section_id="sec-1"
        )
        batch = [
            segment_b,
            existing_input,  # conflicts with the persisted row
            segment_c,
            dataclasses.replace(segment_b, translated_text="Дубль"),  # in-batch duplicate
        ]
        segments, inserted_count = await repo.insert_segments(run.id, batch)
        await pg_session.commit()

        # Exactly two new rows inserted; duplicates explicit, never inflated.
        assert inserted_count == 2
        assert [s.paragraph_id for s in segments] == [
            segment_b.paragraph_id,
            existing_input.paragraph_id,
            segment_c.paragraph_id,
        ]
        assert segments[0].translated_text == segment_b.translated_text
        assert segments[1].id == existing.id
        assert await repo.count_segments(run.id) == 3
        assert await _translated_count(pg_session, run.id) == 3

        # An empty batch is a no-op.
        empty_segments, empty_count = await repo.insert_segments(run.id, [])
        assert empty_segments == [] and empty_count == 0

    async def test_insert_segment_unknown_run_propagates(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        with pytest.raises(IntegrityError):
            await repo.insert_segment(999999, _segment_input(artifact, 0, 0))
        await pg_session.rollback()

    def test_repository_exposes_no_segment_mutation_operations(self) -> None:
        # Segments are immutable by contract (§8.3): the repository must not
        # expose any update/delete-like operation that could bypass the rule.
        public_names = {name for name in vars(TranslationRepository) if not name.startswith("_")}
        forbidden_prefixes = ("update", "delete", "remove", "modify", "purge", "upsert", "revive")
        assert not [name for name in public_names if name.startswith(forbidden_prefixes)]


class TestTransactionBehavior:
    async def test_caller_rollback_removes_segment_and_counter(
        self, pg_session: AsyncSession
    ) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact)
        assert run.id is not None
        run_id = run.id  # captured before the rollback expires ORM instances

        # The repository never commits: a caller-side failure inside one unit
        # of work rolls back the segment and its counter increment together.
        with pytest.raises(RuntimeError, match="simulated"):
            async with pg_session.begin():
                await repo.insert_segment(run_id, _segment_input(artifact, 0, 0))
                raise RuntimeError("simulated caller failure")

        assert await repo.count_segments(run_id) == 0
        assert await _translated_count(pg_session, run_id) == 0

    async def test_caller_commit_persists_segment_and_counter(
        self, pg_session: AsyncSession
    ) -> None:
        artifact = await _create_artifact(pg_session)
        repo = TranslationRepository(pg_session)
        run = await _committed_run(pg_session, artifact)
        assert run.id is not None

        async with pg_session.begin():
            await repo.insert_segment(run.id, _segment_input(artifact, 0, 0))

        assert await repo.count_segments(run.id) == 1
        assert await _translated_count(pg_session, run.id) == 1

    async def test_caller_rollback_removes_run(self, pg_session: AsyncSession) -> None:
        artifact = await _create_artifact(pg_session)
        artifact_id = artifact.id  # captured before the rollback expires ORM instances
        repo = TranslationRepository(pg_session)
        with pytest.raises(RuntimeError, match="simulated"):
            async with pg_session.begin():
                await repo.create_or_reuse_active(_run_input(artifact))
                raise RuntimeError("simulated caller failure")

        assert await repo.list_for_extraction(artifact_id) == []
