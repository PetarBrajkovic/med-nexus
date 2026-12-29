CREATE TABLE users (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    email VARCHAR(254) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    role ENUM('user', 'admin') NOT NULL DEFAULT 'user',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE admin_seed (
    id TINYINT UNSIGNED PRIMARY KEY CHECK (id = 1),
    completed BOOLEAN NOT NULL DEFAULT FALSE
);

INSERT INTO admin_seed (id) VALUES (1);

ALTER TABLE documents
    ADD COLUMN uploaded_by BIGINT UNSIGNED NULL,
    ADD CONSTRAINT fk_documents_uploaded_by FOREIGN KEY (uploaded_by) REFERENCES users (id);

ALTER TABLE ingest_jobs
    ADD COLUMN started_by BIGINT UNSIGNED NULL,
    ADD CONSTRAINT fk_ingest_jobs_started_by FOREIGN KEY (started_by) REFERENCES users (id);
