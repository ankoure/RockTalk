"""Hand-labelled training dataset from map-unit descriptions (#232).

* :mod:`nlp.rules`: regex pre-annotations (suggested spans) for labelling (#245).
* :mod:`nlp.labelstudio`: the Label Studio labelling config and the task /
  prediction JSON it imports (#244).
* :mod:`nlp.build_dataset`: a Label Studio export -> the versioned dataset, with
  spans, provenance, splits, the card and hosting (#243).
* :mod:`nlp.dataset_card`: fills in the card, docs/nlp/dataset_card.md.
* :mod:`nlp.export_bio`: token-level BIO tags from a dataset version (#243, #239).
"""
