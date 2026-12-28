-- Rows a state reported for ALL drugs, by payment type. A sharp fall suggests missing data.
with counts as (
    select state, make_date(year::int, quarter::int * 3 - 2, 1) as quarter_start,
           utilization_type, count(*) as n
    from {{ source('raw', 'sdud') }}
    join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
    where v.recency = 1
    group by all
),
quarters as (select distinct quarter_start from counts),
spine as (
    select s.state, s.utilization_type, q.quarter_start, coalesce(c.n, 0) as n
    from (select distinct state, utilization_type from counts) s
    cross join quarters q
    left join counts c using (state, utilization_type, quarter_start)
),
compared as (
    select *, lag(n) over (partition by state, utilization_type order by quarter_start) as prev_n
    from spine
)
select
    state, quarter_start,
    sum(n) as state_rows,
    -- worst change among payment types that make up at least 10% of the state's rows
    min(n / prev_n - 1) filter (prev_n >= 0.1 * state_prev) as worst_rows_change
from (select *, sum(prev_n) over (partition by state, quarter_start) as state_prev from compared)
group by all
