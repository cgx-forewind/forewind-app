# Model card — rul

- **Status**: not_trained (unavailable)
- **Reason**: 6 bearing episodes with short prediction windows and unverified failure timestamps cannot support a validated turbine RUL model (minimum 20 independent lifecycles). remaining_useful_life_days is returned as null.
- **Requirement to enable**: `{"min_independent_lifecycles": 20, "also_required": ["verified failure timestamps", "the full degradation period before the failure (CARE prediction windows cover days to weeks only)", "lifecycle-level train/validation/test split"]}`
- **API behaviour**: the corresponding fields are returned as `null` with an explicit limitation note.
