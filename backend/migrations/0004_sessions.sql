CREATE TABLE sessions (
    id CHAR(22) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    data JSON NOT NULL,
    expires_at BIGINT NOT NULL,
    INDEX (expires_at)
);
