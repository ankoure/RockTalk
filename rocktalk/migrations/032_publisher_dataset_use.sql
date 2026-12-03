-- 032_publisher_dataset_use.sql
-- Whether each publisher agreed to its text going in a public release of
-- the hand-labelled training dataset (#233, epic #232).
--
-- The private dataset carries every class. A public release carries
-- public_domain and attribution datasets, unless their publisher refused,
-- and any dataset whose publisher agreed (nlp/terms.py, docs/data_terms.md
-- "Datasets and models"). publisher_terms.decision covers RockTalk's map and
-- exports, a different use, so the answer gets a column of its own:
--
--   NULL        not asked, or no answer yet
--   permitted   the publisher agreed, or its published terms allow it
--   refused     the publisher said no
--
-- Loaded from rocktalk/publisher_terms.csv by source_terms.py
-- load-publishers, like the rest of the table.

SET lock_timeout = '5s';

ALTER TABLE publisher_terms ADD COLUMN IF NOT EXISTS dataset_use VARCHAR(16)
    CHECK (dataset_use IN ('permitted', 'refused'));

RESET lock_timeout;
