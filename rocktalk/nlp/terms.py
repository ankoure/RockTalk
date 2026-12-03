"""Which text the hand-labelled training dataset may carry (#233, epic #232).

The labels are RockTalk's; the text belongs to its publishers, under the
terms #182 recorded (``dataset_terms``, ``publisher_terms``). The decisions,
taken 2026-12-03, are in docs/data_terms.md under "Datasets and models":

* The **private** dataset (S3, a private Hugging Face repo, Label Studio)
  carries every unit's text, whatever its class: the same text RockTalk
  already stores and shows behind its login. It is the default.
* A **public** release carries a unit's text only if its source allows it:
  a ``public_domain`` or ``attribution`` dataset, unless its publisher
  refused dataset use, or any dataset whose publisher agreed to it
  (``publisher_terms.dataset_use = 'permitted'``). A unit with no
  ``dataset_terms`` row isn't public: the rule fails closed.
* The labels are licensed CC BY 4.0 (``LABEL_LICENSE``). Each row's text
  keeps its own source's terms.
* Model weights may be published only when the model was trained on public
  rows alone.

The corpus (#234), the Label Studio tasks (``ls_tasks.py``, #244) and the
packaged dataset (#243) all filter with this module, so the rule lives in
one place.
"""

from __future__ import annotations

CLASSES = ("public_domain", "attribution", "restricted", "unknown")
# Classes that are public unless the publisher refused dataset use.
PUBLIC_CLASSES = ("public_domain", "attribution")
RELEASES = ("private", "public")
DEFAULT_RELEASE = "private"
LABEL_LICENSE = "CC-BY-4.0"

# A SQL boolean over ``dataset_terms t`` and ``publisher_terms p``, both
# LEFT JOINed to the unit's dataset: may the unit's text go in a public
# release? Never NULL. ``is_public`` is the same rule in Python.
PUBLIC_SQL = """(t.dataset_id IS NOT NULL AND coalesce(
        p.dataset_use = 'permitted'
        OR (t.terms_class IN ('public_domain', 'attribution')
            AND p.dataset_use IS DISTINCT FROM 'refused'),
        false))"""


def is_public(terms_class: str | None, dataset_use: str | None) -> bool:
    """May text from a dataset of this class, by a publisher with this
    ``dataset_use``, go in a public release? ``terms_class`` None means the
    dataset has no class yet."""
    if terms_class is None:
        return False
    if dataset_use == "permitted":
        return True
    return terms_class in PUBLIC_CLASSES and dataset_use != "refused"


def in_release(release: str, public: bool) -> bool:
    """Whether a row belongs in ``release``: every row is private, and only
    public rows are public."""
    if release not in RELEASES:
        raise ValueError(f"release {release!r} is not one of {RELEASES}")
    return release == "private" or public
