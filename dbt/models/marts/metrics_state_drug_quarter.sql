-- The core metrics: one row per state, drug and quarter.
-- state = 'XX' is CMS's own national total. Never add it to the states.
with quarters as (select distinct quarter_start from {{ ref('int_ndc_quarter') }}),

totals as (
    select
        n.state, n.drug, n.quarter_start,
        sum(n.units) as units, sum(n.prescriptions) as prescriptions, sum(n.spend) as spend,
        sum(n.row_count) as row_count, sum(n.hidden_rows) as hidden_rows,
        sum(n.invalid_rows) as invalid_rows, sum(n.zero_spend_rows) as zero_spend_rows,
        sum(n.spend) filter (c.nadac_per_unit is not null and n.units > 0) as spend_with_nadac,
        sum(n.units * c.nadac_per_unit) as cost_at_nadac
    from {{ ref('int_ndc_quarter') }} n
    left join {{ ref('stg_nadac_glp1') }} c using (ndc, quarter_start)
    group by all
),

-- Keep a row for quarters after a drug first appears, so a drug that vanishes is still seen.
spine as (
    select f.state, f.drug, q.quarter_start
    from (select state, drug, min(quarter_start) as first_quarter from totals group by all) f
    join quarters q on q.quarter_start >= f.first_quarter
),

metrics as (
    select
        s.state, s.state = 'XX' as is_national, s.drug, s.quarter_start,
        year(s.quarter_start) || '-Q' || quarter(s.quarter_start) as quarter,
        -- no rows at all is zero; rows with every value hidden is unknown (null)
        case when t.row_count is null then 0 else t.spend end as spend,
        case when t.row_count is null then 0 else t.units end as units,
        case when t.row_count is null then 0 else t.prescriptions end as prescriptions,
        t.spend / nullif(t.units, 0) as price_per_unit,
        t.units / nullif(t.prescriptions, 0) as units_per_prescription,
        t.spend / nullif(t.prescriptions, 0) as cost_per_prescription,
        t.spend_with_nadac,
        t.cost_at_nadac,
        t.spend_with_nadac / nullif(t.cost_at_nadac, 0) as price_vs_nadac,
        coalesce(t.row_count, 0) as row_count,
        coalesce(t.hidden_rows, 0) as hidden_rows,
        t.hidden_rows / t.row_count as hidden_row_share,
        coalesce(t.invalid_rows, 0) as invalid_rows,
        coalesce(t.zero_spend_rows, 0) as zero_spend_rows,
        e.enrollment,
        -- null for Puerto Rico and the national total, which are not in the enrollment file
        1000 * (case when t.row_count is null then 0 else t.prescriptions end) / e.enrollment
            as prescriptions_per_1000_enrollees
    from spine s
    left join totals t using (state, drug, quarter_start)
    left join {{ ref('stg_enrollment') }} e using (state, quarter_start)
),

compared as (
    select
        m.*,
        p.spend as spend_last_quarter,
        y.spend as spend_last_year,
        m.spend - p.spend as spend_change,
        (m.spend - p.spend) / nullif(p.spend, 0) as spend_change_pct,
        (m.spend - y.spend) / nullif(y.spend, 0) as spend_change_yoy_pct,
        m.prescriptions / nullif(p.prescriptions, 0) - 1 as prescriptions_change_pct,
        m.enrollment / p.enrollment - 1 as enrollment_change_pct,
        m.hidden_row_share - p.hidden_row_share as hidden_row_share_change,
        case when m.spend is not null and p.spend is not null then v.price_effect end as price_effect,
        case when m.spend is not null and p.spend is not null then v.volume_effect end as volume_effect,
        v.price_effect / nullif(v.matched_spend, 0) as price_change_pct
    from metrics m
    left join metrics p on p.state = m.state and p.drug = m.drug
        and p.quarter_start = m.quarter_start - interval 3 month
    left join metrics y on y.state = m.state and y.drug = m.drug
        and y.quarter_start = m.quarter_start - interval 1 year
    left join {{ ref('int_price_volume') }} v on v.state = m.state and v.drug = m.drug
        and v.quarter_start = m.quarter_start
)

select
    *,
    median(spend_change_pct) filter (not is_national) over w as peer_spend_change_pct,
    median(units_per_prescription) filter (not is_national) over w as peer_units_per_prescription,
    median(cost_per_prescription) filter (not is_national) over w as peer_cost_per_prescription,
    median(price_vs_nadac) filter (not is_national) over w as peer_price_vs_nadac
from compared
window w as (partition by drug, quarter_start)
