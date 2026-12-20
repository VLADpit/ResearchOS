# ResearchOS — PDF Reader Integration Audit (Task 07.7.4-A)

> **Scope:** audit + documentation only. No code, dependency, API, DB,
> migration or `.env` changes were made by this task. No Docker, no heavy
> models, no commit/push.
> **Verified against:** working tree on `main` (source files, not docs),
> 2026-12-19.
> **Related docs:** `docs/unified_scientific_reader_design.md` (07.7.0,
> authoritative for DPM/geometry/coordinate contract D12),
> `docs/unified_reader_implementation_plan.md` (07.7.1, defect register D6 and
> plan R0–R5), `docs/visual_assets_design.md` (V2/V3 pipeline).

---

## 1. Текущее состояние (verified)

### 1.1 PDF content endpoints

- **Оригинальный PDF не отдаётся по API вообще.** В
  `src/researchos/documents/router.py` есть только метаданные
  (`GET /documents/{id}`), extraction/structuring artifacts и `reprocess`.
  Ни `FileResponse`, ни `Content-Disposition`, ни Range-поддержки, ни
  streaming raw-bytes нет (проверено поиском по всему `src/`).
- Единственный бинарный endpoint — `GET /documents/{document_id}/visual-assets/{asset_id}/content`
  (`visuals/router.py`): отдаёт **целиком загруженные в память** байты
  (`Response(content=bytes, media_type=...)`). Это готовый прецедент, но для
  целого PDF (до 50 MiB) такой паттерн нельзя копировать — нужен
  `StreamingResponse`/`FileResponse` или рендер-эндпоинт.
- Хранилище: content-addressed `StorageAdapter`
  (`documents/storage/base.py`) — `open_read(checksum)` / `exists()` / `save()`;
  ключи `sha256/{prefix}/{checksum}.{ext}`, allowlist расширений
  (`pdf|png|jpeg`). Чтение оригинала для рендера технически тривиально.

### 1.2 Авторизация и передача в frontend/Tauri

- **Backend:** `ApiTokenAuthMiddleware` (`core/auth.py`) — опциональный
  per-run bearer в заголовке `X-ROS-Token`, защищает префикс `/api/`,
  constant-time сравнение; включается только при `ROS_API_TOKEN` (desktop).
  Любой новый `/documents/...` endpoint наследует защиту автоматически.
- **Frontend:** `client.ts` уже имеет `apiFetch`, который резолвит
  loopback-origin из supervisor runtime config и прокидывает `X-ROS-Token`.
  Значит бинарный запрос (PNG страницы или PDF) можно делать существующим
  механизмом без нового кода авторизации.
- **CSP (Tauri, `frontend/src-tauri/tauri.conf.json`):**
  `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
  img-src 'self' data: blob:; connect-src 'self' http://127.0.0.1:8765…8774`.
  - `img-src … blob:` — **уже разрешает** отображение rendered PNG через
    object-URL. Рендер-PNG вариант R3 **не требует изменения CSP**.
  - `worker-src` не задан → наследует `default-src 'self'` → **PDF.js с
    blob-воркером будет заблокирован** без правки CSP.
  - `frame-src` не задан → `blob:`/встроенный просмотрщик в `<iframe>`
    заблокирован default-src.