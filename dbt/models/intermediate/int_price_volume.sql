-- Splits each quarter-on-quarter spending change into price and volume.
-- Worked out per drug code, so a shift between strengths counts as volume, not price.
with codes as (
    select n.*, d.drug from {{ ref('int_ndc_quarter') }} n join {{ ref('int_drugs') }} d using (ndc)
    where n.version_recency = 1
),
pairs as (
    select
        coalesce(a.state, b.state) as state,
        coalesce(a.drug, b.drug) as drug,
        coalesce(a.quarter_start, b.quarter_start + interval 3 month)::date as quarter_start,
        coalesce(a.spend, 0)::double as s1, coalesce(b.spend, 0)::double as s0,
        a.units as u1, b.units as u0
    from codes a
    full join codes b
        on a.state = b.state and a.ndc = b.ndc
        and a.quarter_start = b.quarter_start + interval 3 month
)
select
    state, drug, quarter_start,
    sum(case when u1 > 0 and u0 > 0 then (s1 / u1 - s0 / u0) * (u1 + u0) / 2 else 0 end) as price_effect,
    sum(case when u1 > 0 and u0 > 0 then (u1 - u0) * (s1 / u1 + s0 / u0) / 2 else s1 - s0 end) as volume_effect,
    sum(case when u1 > 0 and u0 > 0 then (s1 + s0) / 2 end) as matched_spend,
    -- The same use at last quarter's prices, so price_effect divided by it is the plain change in price
    sum(case when u1 > 0 and u0 > 0 then s0 / u0 * (u1 + u0) / 2 end) as at_last_price
from pairs
group by all
