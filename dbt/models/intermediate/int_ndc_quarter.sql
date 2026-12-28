-- One row per state, drug code, quarter and file version (payment types combined).
select
    version_recency, state, ndc, quarter_start,
    sum(units) as units,
    sum(prescriptions) as prescriptions,
    sum(spend) as spend,
    count(*) as row_count,
    count(*) filter (is_hidden) as hidden_rows,
    -- Values that can't be right, plus rows that repeat the same payment type
    count(*) filter (not is_hidden and (
        units is null or prescriptions is null or spend is null
        or least(units, prescriptions, spend, medicaid_spend, other_spend) < 0
        or spend > 0 and (units = 0 or prescriptions = 0)
        or abs(medicaid_spend + other_spend - spend) > 1))
        + count(*) - count(distinct utilization_type) as invalid_rows,
    -- Common in the CMS files, so doubtful rather than wrong
    count(*) filter (not is_hidden and spend = 0 and (units > 0 or prescriptions > 0)) as zero_spend_rows
from {{ ref('stg_sdud') }}
group by all
