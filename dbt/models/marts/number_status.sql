-- The gate: every state number, approved or held. A flagged number is held until the audit agent
-- or a person approves it. A number with no visible value has nothing to approve.
select
    m.state, m.drug, m.quarter_start, m.quarter, m.spend,
    count(f.check_name) as flags,
    case when count(f.check_name) > 0 then 'held'
         when m.spend is null then 'hidden by CMS'
         else 'approved' end as status
from {{ ref('metrics_state_drug_quarter') }} m
left join {{ ref('flags') }} f using (state, drug, quarter_start)
where not m.is_national
group by m.state, m.drug, m.quarter_start, m.quarter, m.spend
