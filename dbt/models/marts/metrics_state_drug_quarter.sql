-- The core metrics: one row per state, drug and quarter.
with codes as (
    select n.*, d.drug, d.drug_type, d.unit_type
    from {{ ref('int_ndc_quarter') }} n join {{ ref('int_drugs') }} d using (ndc)
    where n.version_recency = 1
),
quarters as (select distinct quarter_start from codes),

totals as (
    select
        n.state, n.drug, n.quarter_start, min(n.drug_type) as drug_type,
        -- Units can only be added up when every product is counted the same way (tablets, mL)
        count(distinct n.unit_type) = 1 and count(n.unit_type) = count(*) as same_unit,
        sum(n.units) as units, sum(n.prescriptions) as prescriptions, sum(n.spend) as spend,
        sum(n.row_count) as row_count, sum(n.hidden_rows) as hidden_rows,
        sum(n.invalid_rows) as invalid_rows, sum(n.zero_spend_rows) as zero_spend_rows,
        sum(n.spend) filter (c.nadac_per_unit is not null and n.units > 0) as spend_with_nadac,
        sum(n.units * c.nadac_per_unit) as cost_at_nadac,
        -- The units these prescriptions would have in the typical state, code by code
        sum(n.prescriptions * u.typical_units_per_prescription) as typical_units,
        sum(n.prescriptions) filter (u.states is not null) as typical_prescriptions
    from codes n
    left join {{ ref('stg_nadac') }} c using (ndc, quarter_start)
    left join {{ ref('int_code_units') }} u using (ndc, quarter_start)
    group by n.state, n.drug, n.quarter_start
),

-- Keep a row for quarters after a drug first appears, so a drug that vanishes is still seen.
spine as (
    select f.state, f.drug, f.drug_type, q.quarter_start
    from (select state, drug, min(drug_type) as drug_type, min(quarter_start) as first_quarter
          from totals group by state, drug) f
    join quarters q on q.quarter_start >= f.first_quarter
),

metrics as (
    select
        s.state, s.drug, s.drug_type, s.quarter_start,
        year(s.quarter_start) || '-Q' || quarter(s.quarter_start) as quarter,
        -- no rows at all is zero; rows with every value hidden is unknown (null)
        case when t.row_count is null then 0 else t.spend end as spend,
        case when t.row_count is null then 0 else t.units end as units,
        case when t.row_count is null then 0 else t.prescriptions end as prescriptions,
        case when t.same_unit then t.spend / nullif(t.units, 0) end as price_per_unit,
        case when t.same_unit then t.units / nullif(t.prescriptions, 0) end as units_per_prescription,
        t.spend / nullif(t.prescriptions, 0) as cost_per_prescription,
        t.spend_with_nadac,
        t.cost_at_nadac,
        t.spend_with_nadac / nullif(t.cost_at_nadac, 0) as price_vs_nadac,
        t.typical_units, t.typical_prescriptions,
        coalesce(t.row_count, 0) as row_count,
        coalesce(t.hidden_rows, 0) as hidden_rows,
        t.hidden_rows / t.row_count as hidden_row_share,
        coalesce(t.invalid_rows, 0) as invalid_rows,
        coalesce(t.zero_spend_rows, 0) as zero_spend_rows,
        e.enrollment,
        -- null for Puerto Rico, which is not in the enrollment file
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
        v.price_effect / nullif(v.at_last_price, 0) as price_change_pct,
        -- Against the average of the two quarters, so that a rise and the fall that undoes it count the same.
        -- Only for deciding what to flag: it isn't the change in price, and it can pass -100%
        v.price_effect / nullif(v.matched_spend, 0) as price_shift
    from metrics m
    left join metrics p on p.state = m.state and p.drug = m.drug
        and p.quarter_start = m.quarter_start - interval 3 month
    left join metrics y on y.state = m.state and y.drug = m.drug
        and y.quarter_start = m.quarter_start - interval 1 year
    left join {{ ref('int_price_volume') }} v on v.state = m.state and v.drug = m.drug
        and v.quarter_start = m.quarter_start
)

select
    * exclude (typical_units, typical_prescriptions),
    -- The typical state: a middle value, so a few bad states can't move it
    median(spend_change_pct) over w as peer_spend_change_pct,
    median(price_change_pct) over w as peer_price_change_pct,
    median(price_shift) over w as peer_price_shift,
    -- For the same drug codes. A code too few states report counts as the typical state's whole drug
    case when units_per_prescription is not null then
        (coalesce(typical_units, 0) + (prescriptions - coalesce(typical_prescriptions, 0)) * median(units_per_prescription) over w)
        / nullif(prescriptions, 0) end as peer_units_per_prescription,
    median(cost_per_prescription) over w as peer_cost_per_prescription,
    median(price_vs_nadac) over w as peer_price_vs_nadac,
    count(cost_per_prescription) over w as peer_states,
    sum(spend_last_quarter) over (partition by state, quarter_start) as state_spend_last_quarter,
    -- When any state first had a row for it, hidden or not. The first quarter in the files can't show that a drug is new
    min(quarter_start) over (partition by drug) as first_reported,
    min(quarter_start) over (partition by drug) > min(quarter_start) over ()
        and min(quarter_start) over (partition by drug) >= quarter_start - interval {{ var('new_drug_months') }} month as is_new
from compared
window w as (partition by drug, quarter_start)
