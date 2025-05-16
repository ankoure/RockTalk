-- ==========================
-- Scrapy Crawl Schema for PostgreSQL
-- ==========================

-- Enable UUID extension
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ==========================
-- CrawlRun Table
-- Logs each crawl session
-- ==========================
CREATE TABLE CrawlRun (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    start_time TIMESTAMP DEFAULT NOW(),
    end_time TIMESTAMP NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    seed_metadata JSONB,
    created_at TIMESTAMP DEFAULT NOW()
);

-- ==========================
-- Page Table
-- Stores crawled page data
-- ==========================
CREATE TABLE Page (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    url VARCHAR(2048) UNIQUE NOT NULL,
    title VARCHAR(512),
    content TEXT,
    crawl_run_id UUID REFERENCES CrawlRun(id) ON DELETE CASCADE,
    is_seed BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_page_url ON Page(url);
CREATE INDEX idx_page_crawl_run_id ON Page(crawl_run_id);

-- ==========================
-- Link Table
-- Represents graph edges
-- ==========================
CREATE TABLE Link (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    source_page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    destination_page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    anchor_text VARCHAR(512),
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_link_source ON Link(source_page_id);
CREATE INDEX idx_link_destination ON Link(destination_page_id);
CREATE UNIQUE INDEX idx_link_source_destination ON Link(source_page_id, destination_page_id);

-- ==========================
-- Metadata Table
-- Key-value store for pages
-- ==========================
CREATE TABLE Metadata (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    key VARCHAR(255) NOT NULL,
    value TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_metadata_page_id ON Metadata(page_id);
CREATE UNIQUE INDEX idx_metadata_key_page_id ON Metadata(page_id, key);

-- ==========================
-- FileReference Table
-- Tracks links that point to external files
-- ==========================
CREATE TABLE FileReference (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    url VARCHAR(2048) NOT NULL,
    source_page_id UUID REFERENCES Page(id) ON DELETE CASCADE,
    file_type VARCHAR(255),
    file_size BIGINT,
    checksum VARCHAR(128),
    downloaded_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE INDEX idx_filereference_source ON FileReference(source_page_id);
CREATE UNIQUE INDEX idx_filereference_url ON FileReference(url);

-- ==========================
-- Foreign Key Constraints
-- ==========================
ALTER TABLE Link
    ADD CONSTRAINT fk_link_source FOREIGN KEY (source_page_id) REFERENCES Page(id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_link_destination FOREIGN KEY (destination_page_id) REFERENCES Page(id) ON DELETE CASCADE;

ALTER TABLE Metadata
    ADD CONSTRAINT fk_metadata_page FOREIGN KEY (page_id) REFERENCES Page(id) ON DELETE CASCADE;

ALTER TABLE FileReference
    ADD CONSTRAINT fk_filereference_page FOREIGN KEY (source_page_id) REFERENCES Page(id) ON DELETE CASCADE;

-- ==========================
-- Completed Schema
-- ==========================
COMMENT ON TABLE CrawlRun IS 'Logs each individual crawl session';
COMMENT ON TABLE Page IS 'Stores crawled page data';
COMMENT ON TABLE Link IS 'Represents relationships between pages as graph edges';
COMMENT ON TABLE Metadata IS 'Stores key-value metadata for each page';
COMMENT ON TABLE FileReference IS 'Tracks links pointing to external files';
