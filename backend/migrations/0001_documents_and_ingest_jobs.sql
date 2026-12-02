CREATE TABLE ingest_jobs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    kind ENUM('pubmed', 'pdf') NOT NULL,
    params JSON NOT NULL,
    status ENUM('running', 'completed', 'interrupted') NOT NULL DEFAULT 'running',
    total INT UNSIGNED NOT NULL DEFAULT 0,
    indexed INT UNSIGNED NOT NULL DEFAULT 0,
    failed INT UNSIGNED NOT NULL DEFAULT 0,
    skipped INT UNSIGNED NOT NULL DEFAULT 0,
    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP NULL
);

CREATE TABLE documents (
    id BINARY(16) PRIMARY KEY,
    source ENUM('pubmed', 'pdf') NOT NULL,
    title TEXT NOT NULL,
    status ENUM('pending', 'indexed', 'failed') NOT NULL DEFAULT 'pending',
    error TEXT NULL,
    ingest_job_id BIGINT UNSIGNED NULL,
    pmid VARCHAR(20) NULL UNIQUE,
    journal VARCHAR(512) NULL,
    year SMALLINT UNSIGNED NULL,
    authors JSON NULL,
    mesh_terms JSON NULL,
    file_path VARCHAR(1024) NULL,
    original_filename VARCHAR(255) NULL,
    page_count INT UNSIGNED NULL,
    summary TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_documents_ingest_job FOREIGN KEY (ingest_job_id) REFERENCES ingest_jobs (id)
);
