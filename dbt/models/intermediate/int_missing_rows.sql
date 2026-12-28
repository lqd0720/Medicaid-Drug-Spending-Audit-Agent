-- Large rows that were in the file last quarter and are gone now: one row per state, drug and quarter.
-- A row is one drug code and payment type. A hidden row is still there, so it doesn't count.
with present as (
    select s.state, d.drug, s.ndc, s.utilization_type, s.quarter_start, s.spend
    from {{ ref('stg_sdud') }} s join {{ ref('int_drugs') }} d using (ndc)
    where s.version_recency = 1
),
gone as (
    select a.state, a.drug, a.ndc, (a.quarter_start + interval 3 month)::date as quarter_start, a.spend
    from present a
    left join present b on b.state = a.state and b.ndc = a.ndc and b.utilization_type = a.utilization_type
        and b.quarter_start = a.quarter_start + interval 3 month
    where a.spend >= {{ var('min_dollars') }} and b.ndc is null
        and a.quarter_start < (select max(quarter_start) from present)
),
-- Did the code go from other states too, as when a drug leaves the market?
states as (select distinct ndc, quarter_start, state from present),
elsewhere as (
    select g.ndc, g.quarter_start, count(*) as had, count(n.state) as kept
    from (select distinct ndc, quarter_start from gone) g
    join states b on b.ndc = g.ndc and b.quarter_start = g.quarter_start - interval 3 month
    left join states n on n.ndc = g.ndc and n.quarter_start = g.quarter_start and n.state = b.state
    group by all
)
select g.state, g.drug, g.quarter_start,
    count(*) as missing_rows, sum(g.spend) as missing_spend,
    -- Weighted by dollars, over the codes that are gone
    sum(g.spend * (1 - e.kept / e.had)) / sum(g.spend) as states_that_lost_it
from gone g join elsewhere e using (ndc, quarter_start)
group by all
