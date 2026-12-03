"""Hand-labelled training dataset from map-unit descriptions (#232).

* :mod:`nlp.rules`: regex pre-annotations (suggested spans) for labelling (#245).
* :mod:`nlp.labelstudio`: the Label Studio labelling config, the task /
  prediction JSON it imports (#244), and reading annotations back.
* :mod:`nlp.bio`: character spans <-> per-label BIO token tags, and windows
  over long texts (#239).
* :mod:`nlp.encoder`: the encoder span tagger in the labelling loop (#239);
  needs the ``encoder`` dependency group.
* :mod:`nlp.score`: span and per-span choice scores, per stratum (#235, #239).
* :mod:`nlp.ls_export`: reading Label Studio results, tasks and exports.
* :mod:`nlp.near_dup`: near-duplicate clusters of texts (interim, #234).
* :mod:`nlp.order`: the labelling order: tiers, priority, batches, blind
  re-labels (#245).
* :mod:`nlp.transfer`: sibling transfer of labels to near-duplicates (#245).
* :mod:`nlp.ls_checks`: checks on labelled tasks, acceptance of suggestions.
* :mod:`nlp.ls_progress`: the progress report (pace, acceptance, checks).
* :mod:`nlp.build_dataset`: a Label Studio export -> the versioned dataset, with
  spans, provenance, splits, the card and hosting (#243).
* :mod:`nlp.dataset_card`: fills in the card, docs/nlp/dataset_card.md.
* :mod:`nlp.export_bio`: token-level BIO tags from a dataset version (#243, #239).
* :mod:`nlp.record`: a record (#241) checked against its text: quotes found,
  terms in their vocabularies, thickness and age read by code (#236).
* :mod:`nlp.artifacts`: trained models' versions, files and cards in S3 (#236).
* :mod:`nlp.extract`: the pipeline step that runs a model over map units,
  stores its records and writes GeoMaterial and age back (#236).

docs/nlp/labelling_plan.md describes the labelling plan, which ``ls_tasks.py``
runs. docs/nlp/models.md describes record, artifacts and extract.
"""
