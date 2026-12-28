-- Average monthly Medicaid enrollment (without CHIP): one row per state and quarter.
-- CMS publishes each month twice, early (P) and updated (U). Use the updated figure when there is one.
with months as (
    select
        e.state_abbreviation as state,
        strptime(e.reporting_period, '%Y%m')::date as month_start,
        e.total_medicaid_enrollment::bigint as enrollment
    from {{ source('raw', 'enrollment') }} e
    join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
    where v.recency = 1 and nullif(trim(e.total_medicaid_enrollment), '') is not null
    qualify row_number() over (
        partition by state, month_start order by e.preliminary_or_updated = 'U' desc) = 1
)
select state, date_trunc('quarter', month_start)::date as quarter_start, avg(enrollment) as enrollment
from months
group by all
having count(*) = 3  -- only full quarters
