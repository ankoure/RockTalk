-- 025_source_terms.sql
-- Each source's use constraints and attribution terms (#182).
--
-- A paid product that serves the corpus needs to know which sources allow
-- it. USGS data is public domain; state surveys' terms vary, and some
-- reserve their copyright. source_terms.py fills three tables:
--
--   metadata_terms   what each downloaded metadata file says: FGDC useconst,
--                    accconst, distliab and datacred, ISO 19115 legal
--                    constraints, or their ArcGIS item-metadata equivalents.
--                    One row per file read, also when it states no terms
--                    (standard NULL) or couldn't be read (read_error).
--   publisher_terms  each publisher's website terms, researched by hand
--                    (rocktalk/publisher_terms.csv), with the URL, the date
--                    checked, and the decision for publishers whose terms
--                    restrict use.
--   dataset_terms    one class per ingested dataset: the stricter of its
--                    metadata's class and its publisher's.

CREATE TABLE metadata_terms (
    filereference_id UUID NOT NULL REFERENCES FileReference(id) ON DELETE CASCADE,
    member_path VARCHAR(2048) NOT NULL,      -- archive_member.path of the metadata file
    standard VARCHAR(16)
        CHECK (standard IN ('fgdc', 'iso19115', 'arcgis')),  -- NULL: states no terms
    use_constraints TEXT,
    access_constraints TEXT,
    distribution_liability TEXT,
    data_credit TEXT,
    read_error TEXT,                         -- set when the file wasn't read
    read_at TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (filereference_id, member_path)
);

CREATE TABLE publisher_terms (
    publisher VARCHAR(512) PRIMARY KEY,      -- dataset.publisher, exactly
    terms_class VARCHAR(16) NOT NULL
        CHECK (terms_class IN ('public_domain', 'attribution', 'restricted', 'unknown')),
    terms_url VARCHAR(2048),                 -- where the terms were read
    checked_on DATE,                         -- when
    summary TEXT NOT NULL,                   -- what they say, quoted or paraphrased
    -- For publishers with restricted datasets: ask for permission, keep the
    -- source out of paid features, drop it, or 'permitted' (its terms allow
    -- RockTalk's use, or the publisher granted it; decision_note says which).
    -- 'pending' until decided.
    decision VARCHAR(16) NOT NULL DEFAULT 'none'
        CHECK (decision IN ('none', 'pending', 'ask_permission', 'permitted',
                            'exclude_paid', 'drop')),
    decision_note TEXT,
    loaded_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE TABLE dataset_terms (
    dataset_id UUID PRIMARY KEY REFERENCES Dataset(id) ON DELETE CASCADE,
    terms_class VARCHAR(16) NOT NULL
        CHECK (terms_class IN ('public_domain', 'attribution', 'restricted', 'unknown')),
    metadata_class VARCHAR(16)               -- NULL: no metadata file states terms
        CHECK (metadata_class IN ('public_domain', 'attribution', 'restricted')),
    publisher_class VARCHAR(16)              -- NULL: publisher not in publisher_terms
        CHECK (publisher_class IN ('public_domain', 'attribution', 'restricted', 'unknown')),
    basis VARCHAR(16) NOT NULL
        CHECK (basis IN ('metadata', 'publisher', 'both', 'none')),
    evidence TEXT,                           -- the sentence that decided terms_class
    filereference_id UUID,                   -- the metadata file it came from, if any
    member_path VARCHAR(2048),
    classified_at TIMESTAMP NOT NULL DEFAULT NOW(),
    FOREIGN KEY (filereference_id, member_path)
        REFERENCES metadata_terms(filereference_id, member_path) ON DELETE SET NULL
);

CREATE INDEX idx_dataset_terms_class ON dataset_terms(terms_class);

COMMENT ON TABLE metadata_terms IS 'Use and access constraints stated by each downloaded metadata file (issue #182)';
COMMENT ON TABLE publisher_terms IS 'Each publisher''s website terms and the decision for restricted ones (issue #182)';
COMMENT ON TABLE dataset_terms IS 'Terms class per ingested dataset: public_domain, attribution, restricted or unknown (issue #182)';
