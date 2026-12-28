-- How much CMS changed each number between the last two versions of a file.
-- Empty until CMS publishes a second version of something we have saved.
with by_version as (
    select n.state, d.drug, n.quarter_start, n.version_recency, sum(n.spend) as spend
    from {{ ref('int_ndc_quarter') }} n join {{ ref('int_drugs') }} d using (ndc)
    group by all
),
revised_files as (
    select distinct quarter_start from by_version where version_recency = 2
)
select
    state, drug, quarter_start,
    max(spend) filter (version_recency = 2) as spend_before,
    max(spend) filter (version_recency = 1) as spend_now,
    coalesce(spend_now, 0) - coalesce(spend_before, 0) as revision,
    revision / nullif(spend_before, 0) as revision_pct
from by_version
join revised_files using (quarter_start)
group by all
