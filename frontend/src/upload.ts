export type PdfUploadJob = { job_id: number; document_id: string };

export type PdfUploadResult =
  | { kind: "completed" }
  | { kind: "failed"; message: string; retryJob?: PdfUploadJob };

export type UploadFormProps = {
  onSubmit: (file: File, signal: AbortSignal) => Promise<PdfUploadResult>;
  onRetry: (job: PdfUploadJob, signal: AbortSignal) => Promise<PdfUploadResult>;
};
