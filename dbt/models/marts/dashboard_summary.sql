-- Everything the dashboard draws, in one shape: the state total, each drug type and each drug.
-- Charts pick rows by level and rank, never by name, so the layout stays the same whatever is in the news.
with numbers as (
    select m.*, s.status = 'approved' as ok, s.status = 'held' as held
    from {{ ref('metrics_state_drug_quarter') }} m
    join {{ ref('number_status') }} s using (state, drug, quarter_start)
),
totals as (
    select
        state, quarter_start, quarter,
        case when grouping(drug) = 0 then 'drug' when grouping(drug_type) = 0 then 'type' else 'state' end as level,
        coalesce(drug, drug_type, 'All drugs') as name,
        sum(spend) as spend,
        coalesce(sum(spend) filter (ok), 0) as approved_spend,
        coalesce(sum(spend) filter (held), 0) as held_spend,
        count(*) filter (held) as held_numbers,
        sum(prescriptions) filter (ok) as prescriptions,
        -- Changes compare the same approved drugs in both quarters
        sum(spend_change) filter (ok) as change_from_last_quarter,
        sum(spend_last_quarter) filter (ok and spend_change is not null) as base_last_quarter,
        sum(spend - spend_last_year) filter (ok) as change_from_last_year,
        sum(spend_last_year) filter (ok and spend is not null) as base_last_year,
        sum(price_effect) filter (ok) as price_effect,
        sum(volume_effect) filter (ok) as volume_effect
    from numbers
    group by grouping sets ((state, quarter_start, quarter), (state, quarter_start, quarter, drug_type),
                            (state, quarter_start, quarter, drug))
),
compared as (
    select *,
        change_from_last_quarter / nullif(base_last_quarter, 0) as change_from_last_quarter_pct,
        change_from_last_year / nullif(base_last_year, 0) as change_from_last_year_pct,
        approved_spend / nullif(spend, 0) as approved_share
    from totals
),
typical as (
    select level, name, quarter_start,
        median(change_from_last_quarter_pct) as typical_change_from_last_quarter_pct,
        median(change_from_last_year_pct) as typical_change_from_last_year_pct
    from compared where state <> '{{ var("focus_state") }}'
    group by all
)
select c.*, t.typical_change_from_last_quarter_pct, t.typical_change_from_last_year_pct,
    -- "All other drugs" always comes last: it is a remainder, not a finding
    rank() over (w order by name = 'All other drugs', approved_spend desc, name) as rank_by_spend,
    rank() over (w order by name = 'All other drugs', change_from_last_year desc nulls last, name) as rank_by_increase,
    rank() over (w order by name = 'All other drugs', change_from_last_year nulls last, name) as rank_by_decrease
from compared c
left join typical t using (level, name, quarter_start)
where c.state = '{{ var("focus_state") }}'
window w as (partition by level, quarter_start)
