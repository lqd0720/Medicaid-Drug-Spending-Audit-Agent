-- Rows and prescriptions a state reported for ALL drugs. A sharp move suggests a problem with the
-- state's data: rows can go missing, or stay while the amounts inside them shrink.
with counts as (
    select state, make_date(year::int, quarter::int * 3 - 2, 1) as quarter_start,
           utilization_type, count(*) as n,
           sum(number_of_prescriptions::bigint) as rx
    from {{ source('raw', 'sdud') }}
    join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
    where v.recency = 1 and state <> 'XX'
    group by all
),
quarters as (select distinct quarter_start from counts),
spine as (
    select s.state, s.utilization_type, q.quarter_start, coalesce(c.n, 0) as n, coalesce(c.rx, 0) as rx
    from (select distinct state, utilization_type from counts) s
    cross join quarters q
    left join counts c using (state, utilization_type, quarter_start)
),
compared as (
    select *, lag(n) over w as prev_n, lag(rx) over w as prev_rx
    from spine
    window w as (partition by state, utilization_type order by quarter_start)
)
select
    state, quarter_start,
    sum(n) as state_rows,
    -- worst change among payment types that make up at least 10% of the state's rows
    min(n / prev_n - 1) filter (prev_n >= 0.1 * state_prev) as worst_rows_change,
    sum(rx) as state_prescriptions,
    sum(rx) / nullif(sum(prev_rx), 0) - 1 as state_prescriptions_change
from (select *, sum(prev_n) over (partition by state, quarter_start) as state_prev from compared)
group by all
