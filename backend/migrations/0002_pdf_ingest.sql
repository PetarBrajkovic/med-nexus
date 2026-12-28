ALTER TABLE ingest_jobs
    MODIFY status ENUM('running', 'completed', 'interrupted', 'queued') NOT NULL DEFAULT 'running';

CREATE TABLE section_summaries (
    document_id BINARY(16) NOT NULL,
    section_index INT UNSIGNED NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    PRIMARY KEY (document_id, section_index),
    CONSTRAINT fk_section_summaries_document FOREIGN KEY (document_id)
        REFERENCES documents (id) ON DELETE CASCADE
);
