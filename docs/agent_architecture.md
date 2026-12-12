# ResearchOS Agent Architecture

> **Status:** Design document (Sprint 0). **Nothing described here is implemented.**
> **Constraint:** This document defines **planned extension boundaries only**.
> ResearchOS does **not** implement AI agents, agent orchestration, RAG,
> embeddings, LLM integrations, Qdrant, or any vector-store functionality in
> Sprint 0 (or in this document).

## 1. Purpose

This document establishes where future agent-related capabilities would plug
into the modular monolith, so that when (and if) agent work is prioritized, it
can be added behind stable interfaces without restructuring the existing code.
Until then, the `extensions/agent` package directory exists as a placeholder
with no implementation.

## 2. Current state (Sprint 0)

- No agent code exists.
- No LLM provider SDK is a dependency.
- No embedding model or vector database (Qdrant or otherwise) is configured.
- No RAG pipeline exists.
- No task worker or scheduler exists; the `tasks` module stores task records only.

## 3. Planned agent extension boundaries (not implemented)

If agent capabilities are added in a future sprint, they are expected to enter
through these boundaries:

| Boundary | Responsibility | Implementation status |
|----------|----------------|-----------------------|
| `extensions/agent/registry.py` | Agent type/capability registration | Stub only |
| `extensions/agent/orchestrator.py` | Agent workflow / task planning coordination | Stub only |
| `extensions/agent/tools.py` | Tool interface that agents can invoke | Stub only |
| `extensions/agent/message_bus.py` | In-process message passing between agent components | Stub only |
| `extensions/agent/memory.py` | Agent short-term memory / context boundary | Stub only |
| `tasks` table | Task records consumed by a future scheduler/worker | Table planned, consumer not implemented |

All agent boundaries are **in-process** within the monolith. No out-of-process
agent microservices, no event bus across services, and no remote agent
endpoints are planned.

## 4. Explicit non-goals

The following are **not** part of ResearchOS and must not be introduced
without revisiting this architecture:

- Large language model (LLM) providers or SDKs.
- Embedding generation or vector indexing.
- Retrieval-Augmented Generation (RAG) pipelines.
- Qdrant or any vector database.
- Autonomous agent loops that self-direct tool use without explicit service boundaries.
- Distributed agent microservices.

## 5. How the tasks module relates to agents (future only)

The `tasks` module provides a table of task records (`status`, `payload`,
`result_ref`). A future agent scheduler **could** read from this table, but:

- No scheduler or worker is implemented.
- The `tasks` module does not import or reference any agent code.
- No foreign-key or logical coupling exists between `tasks` and `extensions/agent`.

This keeps the task-records feature independent of any future agent work.

## 6. Interface principles for future agent work

If agents are ever implemented, they must respect the existing modular
monolith rules:

1. **Agent code lives under `extensions/agent`**, not inside `core` or feature modules.
2. **Feature modules do not depend on agent code.** Dependencies flow one way:
   `extensions/agent` may depend on `core` and on feature-module public APIs, never the reverse.
3. **No LLM/vector dependencies in `pyproject.toml` runtime deps.** Any agent-related packages would be added to an optional dependency group, not the core runtime set.
4. **Database changes for agents use Alembic migrations** and respect module table ownership (agent tables owned by `extensions/agent`).

## 7. Summary

ResearchOS is a relational, API-first modular monolith. Agent architecture is
documented solely as a set of future extension boundaries. No AI/ML/agent
infrastructure is part of the current design, and none is implemented.
