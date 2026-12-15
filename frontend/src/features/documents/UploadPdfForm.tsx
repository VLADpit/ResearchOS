import { useRef, useState, type FormEvent } from 'react';
import { ErrorMessage } from '../../components/ErrorMessage';
import { useUploadDocument } from '../../hooks/useDocuments';

const MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024; // Mirrors the backend 50 MiB limit.

/** PDF upload form for one paper; reports backend errors verbatim. */
export function UploadPdfForm({ paperId }: { paperId: number }) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const upload = useUploadDocument(paperId);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLocalError(null);
    const file = inputRef.current?.files?.[0];
    if (!file) {
      setLocalError('Выберите PDF-файл.');
      return;
    }
    if (file.size > MAX_FILE_SIZE_BYTES) {
      setLocalError('Файл превышает допустимый размер (50 МиБ).');
      return;
    }
    upload.mutate(file, {
      onSuccess: () => {
        if (inputRef.current) {
          inputRef.current.value = '';
        }
      },
    });
  }

  const uploadError = upload.isError ? upload.error : localError ? new Error(localError) : null;

  return (
    <form className="upload-form" onSubmit={handleSubmit}>
      <div className="upload-form__controls">
        <input
          ref={inputRef}
          type="file"
          accept="application/pdf,.pdf"
          className="upload-form__input"
          aria-label="PDF-файл"
          disabled={upload.isPending}
        />
        <button type="submit" className="btn btn--primary" disabled={upload.isPending}>
          {upload.isPending ? 'Загрузка…' : 'Загрузить PDF'}
        </button>
      </div>
      {uploadError ? <ErrorMessage error={uploadError} /> : null}
      {upload.isSuccess ? (
        <p className="upload-form__success" role="status">
          Документ загружен и поставлен в очередь обработки.
        </p>
      ) : null}
    </form>
  );
}