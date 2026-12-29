-- How many units the typical state reports per prescription, for each drug code and quarter.
-- One drug can come in codes counted in very different units, such as pens and milliliters. Comparing whole
-- drugs would flag a state that only uses more of one code. The year up to the quarter is added up, because
-- some codes are rarely reported.
with used as (
    select n.state, n.ndc, n.quarter_start, n.units, n.prescriptions
    from {{ ref('int_ndc_quarter') }} n join {{ ref('int_drugs') }} d using (ndc)
    where n.version_recency = 1 and n.units > 0 and n.prescriptions > 0 and d.drug <> 'All other drugs'
),
quarters as (select distinct quarter_start from used),
by_state as (
    select u.ndc, q.quarter_start, u.state, sum(u.units) / sum(u.prescriptions) as units_per_prescription
    from used u join quarters q on u.quarter_start between q.quarter_start - interval 9 month and q.quarter_start
    group by all
)
select ndc, quarter_start, median(units_per_prescription) as typical_units_per_prescription, count(*) as states
from by_state
group by all
having count(*) >= {{ var('min_code_states') }}
