"""Hand-labelled training dataset from map-unit descriptions (#232).

* :mod:`nlp.rules`: regex pre-annotations (suggested spans) for labelling (#245).
* :mod:`nlp.labelstudio`: the Label Studio labelling config, the task /
  prediction JSON it imports (#244), and reading annotations back.
* :mod:`nlp.bio`: character spans <-> per-label BIO token tags, and windows
  over long texts (#239).
* :mod:`nlp.encoder`: the encoder span tagger in the labelling loop (#239);
  needs the ``encoder`` dependency group.
* :mod:`nlp.score`: span and per-span choice scores, per stratum (#235, #239).
"""
