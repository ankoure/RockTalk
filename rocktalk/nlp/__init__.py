"""Hand-labelled training dataset from map-unit descriptions (#232).

* :mod:`nlp.rules`: regex pre-annotations (suggested spans) for labelling (#245).
* :mod:`nlp.labelstudio`: the Label Studio labelling config and the task /
  prediction JSON it imports (#244).
* :mod:`nlp.ls_export`: reading Label Studio results, tasks and exports.
* :mod:`nlp.near_dup`: near-duplicate clusters of texts (interim, #234).
* :mod:`nlp.order`: the labelling order: tiers, priority, batches, blind
  re-labels (#245).
* :mod:`nlp.transfer`: sibling transfer of labels to near-duplicates (#245).
* :mod:`nlp.ls_checks`: checks on labelled tasks, acceptance of suggestions.
* :mod:`nlp.ls_progress`: the progress report (pace, acceptance, checks).

docs/nlp/labelling_plan.md describes the plan; ``ls_tasks.py`` runs it.
"""
