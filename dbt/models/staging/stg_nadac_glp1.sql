-- Average of the weekly national average costs in each quarter: one row per drug code and quarter.
select
    n.ndc,
    date_trunc('quarter', strptime(n.as_of_date, '%m/%d/%Y'))::date as quarter_start,
    avg(n.nadac_per_unit::double) as nadac_per_unit,
    count(*) as weeks
from {{ source('raw', 'nadac') }} n
join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
join {{ ref('glp1_drugs') }} d using (ndc)
where v.recency = 1
group by all
