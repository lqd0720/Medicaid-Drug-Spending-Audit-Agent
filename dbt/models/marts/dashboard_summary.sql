-- Everything the dashboard draws, in one shape: the state total, each drug type and each drug.
-- Charts pick rows by level and rank, never by name, so the layout stays the same whatever is in the news.
--
-- The checks hold the biggest movers on purpose, so a change in approved numbers alone can point the
-- wrong way. Every change therefore comes in parts:
--   reported_change  everything CMS reported, checked or not
--   change           drugs approved in both quarters: the only part the insight agent may explain
--   held_change      drugs held in either quarter, still waiting for review
-- What is left over comes from drugs CMS hid in one of the two quarters, which can't be compared.
--
-- The typical state is the middle one of what every other state reported, checked or not. Nobody reviews the
-- other states, so counting only their approved numbers would leave out exactly the drugs that moved everywhere.
{% set periods = {'quarter': '3 month', 'year': '1 year'} %}
with numbers as (
    select m.state, m.drug, m.drug_type, m.quarter_start, m.quarter, m.spend, m.prescriptions, m.price_effect, s.status
    from {{ ref('metrics_state_drug_quarter') }} m
    join {{ ref('number_status') }} s using (state, drug, quarter_start)
),
paired as (
    select n.*,
        {% for p, length in periods.items() %}
        -- No row at all means the drug hadn't appeared yet, so its spending was zero
        case when b_{{ p }}.drug is not null then b_{{ p }}.spend
             when n.quarter_start - interval {{ length }} >= f.first_quarter then 0 end as base_{{ p }},
        case when n.quarter_start - interval {{ length }} < f.first_quarter then null
             when n.spend is null or (b_{{ p }}.drug is not null and b_{{ p }}.spend is null) then 'hidden'
             when n.status = 'held' or b_{{ p }}.status = 'held' then 'held'
             else 'approved' end as pair_{{ p }}{{ ',' if not loop.last }}
        {% endfor %}
    from numbers n
    cross join (select min(quarter_start) as first_quarter from numbers) f
    {% for p, length in periods.items() %}
    left join numbers b_{{ p }} on b_{{ p }}.state = n.state and b_{{ p }}.drug = n.drug
        and b_{{ p }}.quarter_start = n.quarter_start - interval {{ length }}
    {% endfor %}
),
totals as (
    select
        state, quarter_start, quarter,
        case when grouping(drug) = 0 then 'drug' when grouping(drug_type) = 0 then 'type' else 'state' end as level,
        coalesce(drug, drug_type, 'All drugs') as name,
        sum(spend) as spend,
        coalesce(sum(spend) filter (status = 'approved'), 0) as approved_spend,
        coalesce(sum(spend) filter (status = 'held'), 0) as held_spend,
        count(*) filter (status = 'held') as held_numbers,
        sum(prescriptions) filter (status = 'approved') as prescriptions,
        {% for p in periods %}
        sum(spend) - sum(base_{{ p }}) as reported_change_from_last_{{ p }},
        (sum(spend) - sum(base_{{ p }})) / nullif(sum(base_{{ p }}), 0) as reported_change_from_last_{{ p }}_pct,
        sum(spend - base_{{ p }}) filter (pair_{{ p }} = 'approved') as change_from_last_{{ p }},
        sum(base_{{ p }}) filter (pair_{{ p }} = 'approved') as base_last_{{ p }},
        coalesce(sum(spend - base_{{ p }}) filter (pair_{{ p }} = 'held'), 0) as held_change_from_last_{{ p }},
        coalesce(sum(abs(spend - base_{{ p }})) filter (pair_{{ p }} = 'held'), 0) as held_moves_{{ p }},
        {% endfor %}
        coalesce(sum(price_effect) filter (pair_quarter = 'approved'), 0) as price_effect
    from paired
    group by grouping sets ((state, quarter_start, quarter), (state, quarter_start, quarter, drug_type),
                            (state, quarter_start, quarter, drug))
),
compared as (
    select * exclude (price_effect, held_moves_quarter, held_moves_year),
        case when change_from_last_quarter is not null then price_effect end as price_effect,
        change_from_last_quarter - price_effect as volume_effect,
        {% for p in periods %}
        change_from_last_{{ p }} / nullif(base_last_{{ p }}, 0) as change_from_last_{{ p }}_pct,
        -- Safe to say "up" or "down": the held moves, added together, are too small to turn it around,
        -- and the reported totals point the same way.
        coalesce(held_moves_{{ p }} < abs(change_from_last_{{ p }})
            and sign(change_from_last_{{ p }}) = sign(reported_change_from_last_{{ p }}), false)
            as last_{{ p }}_direction_is_clear,
        {% endfor %}
        approved_spend / nullif(spend, 0) as approved_share,
        -- For the trend: the first quarter is 100
        case when level = 'state' then
            100 * spend / first_value(spend) over (partition by state, level order by quarter_start) end as spend_index
    from totals
),
typical as (
    select level, name, quarter_start,
        {% for p in periods %}
        case when count(reported_change_from_last_{{ p }}_pct) >= {{ var('min_peers') }}
             then median(reported_change_from_last_{{ p }}_pct) end as typical_change_from_last_{{ p }}_pct,
        {% endfor %}
        median(spend_index) as typical_spend_index
    from compared where state <> '{{ var("focus_state") }}'
    group by all
)
select c.*, t.typical_change_from_last_quarter_pct, t.typical_change_from_last_year_pct, t.typical_spend_index,
    -- "All other drugs" always comes last: it is a remainder, not a finding
    rank() over (w order by name = 'All other drugs', approved_spend desc, name) as rank_by_spend,
    rank() over (w order by name = 'All other drugs', change_from_last_year desc nulls last, name) as rank_by_increase,
    rank() over (w order by name = 'All other drugs', change_from_last_year nulls last, name) as rank_by_decrease,
    -- Moves still waiting for review, shown beside the ranked ones so a big one is never missing
    rank() over (w order by name = 'All other drugs', abs(held_change_from_last_year) desc, name) as rank_by_held_change
from compared c
left join typical t using (level, name, quarter_start)
where c.state = '{{ var("focus_state") }}'
window w as (partition by level, quarter_start)
