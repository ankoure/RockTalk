"""Per-publisher catalog extractors and matchers (see issue #9).

A catalog page is a shared destination that lists many publications.
Running `generic_html` on one would attach every file on the page to
every record that links it, so instead each publisher gets an extractor
that turns the page into entries, and a matcher that picks the entry
belonging to one NGMDB record.
"""
