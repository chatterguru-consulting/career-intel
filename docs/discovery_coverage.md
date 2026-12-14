# Discovery coverage contract

Every automated discovery adapter returns a `DiscoveryCoverage` value from
`career_intel.adapters.base`. It has exactly two fields: `complete` and a
bounded `DiscoveryCoverageCause`.

`complete=True` is valid only with `cause=complete`. Every other cause means
`complete=False`. The provider-neutral causes cover bounded result/page/index
limits, unusable records, detail failures, unstable totals, controlled scan or
state failures, and explicitly non-live cached results.

Adapters must construct typed coverage before returning a discovery result.
Batch scanning and weekly change detection consume `coverage.complete`, not a
free-form reason string. Only complete coverage may infer an absent posting is
possibly closed or advance a weekly baseline.

The persisted and UI-compatible representation remains the stable string cause
value in `coverage_reason`; old valid local preview and weekly state therefore
remain readable. New adapters must select a `DiscoveryCoverageCause` instead of
inventing a string. Invalid causes or inconsistent complete/cause pairs are
rejected at the shared adapter boundary.
