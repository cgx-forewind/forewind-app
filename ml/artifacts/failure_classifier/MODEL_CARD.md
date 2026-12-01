# Model card — failure_classifier

- **Status**: not_trained (unavailable)
- **Reason**: Only 7 independent documented bearing-failure episodes exist across the available real datasets (minimum 30). A classifier trained on this would be uncalibratable and misleading, so none is trained. failure_probability and failure_horizon_days are returned as null.
- **Requirement to enable**: `{"min_independent_failures": 30, "min_per_partition": 10, "horizon_days": 7, "also_required": ["failure timestamps confirmed by maintenance records (CARE event_end marks the end of the labelled anomaly, not a verified failure time)", "comparable sensor definitions across the failures", "censoring information (maintenance interventions, observation end)"]}`
- **API behaviour**: the corresponding fields are returned as `null` with an explicit limitation note.
