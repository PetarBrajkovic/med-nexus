CREATE TABLE search_history (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT UNSIGNED NOT NULL,
    kind ENUM('search', 'answer') NOT NULL,
    question TEXT NOT NULL,
    abstained BOOLEAN NOT NULL,
    response JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT (UTC_TIMESTAMP(6)),
    INDEX idx_search_history_owner_recent (user_id, created_at DESC, id DESC),
    CONSTRAINT fk_search_history_user FOREIGN KEY (user_id) REFERENCES users (id)
);
