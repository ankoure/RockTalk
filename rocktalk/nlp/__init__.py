"""Hand-labelled training dataset from map-unit descriptions (#232).

* :mod:`nlp.rules`: regex pre-annotations (suggested spans) for labelling (#245).
* :mod:`nlp.labelstudio`: the Label Studio labelling config and the task /
  prediction JSON it imports (#244).
* :mod:`nlp.record`: a record (#241) checked against its text: quotes found,
  terms in their vocabularies, thickness and age read by code (#236).
* :mod:`nlp.artifacts`: trained models' versions, files and cards in S3 (#236).
* :mod:`nlp.extract`: the pipeline step that runs a model over map units,
  stores its records and writes GeoMaterial and age back (#236).

docs/nlp/models.md describes the last three.
"""
