-- Current version, one row per state, drug code and quarter (payment types combined).
select
    state, is_national, drug, ndc, quarter_start,
    sum(units) as units,
    sum(prescriptions) as prescriptions,
    sum(spend) as spend,
    count(*) as row_count,
    count(*) filter (is_hidden) as hidden_rows,
    count(*) filter (is_invalid) as invalid_rows,
    count(*) filter (is_zero_spend) as zero_spend_rows
from {{ ref('stg_sdud_glp1') }}
where version_recency = 1
group by all
