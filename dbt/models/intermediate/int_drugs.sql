-- The drugs each report follows: any drug that reached the minimum spend in the focus state in some
-- quarter. The rest are added up as "All other drugs", so totals are always complete.
with followed as (
    select drug
    from (
        select d.drug, n.quarter_start, sum(n.spend) as spend
        from {{ ref('int_ndc_quarter') }} n join {{ ref('int_drug_names') }} d using (ndc)
        where n.state = '{{ var("focus_state") }}' and n.version_recency = 1
        group by all
    )
    group by drug having max(spend) >= {{ var('followed_min') }}
)
select d.ndc, d.unit_type,
    case when f.drug is null then 'All other drugs' else d.drug end as drug,
    case when f.drug is null then 'All other drugs' else d.drug_type end as drug_type
from {{ ref('int_drug_names') }} d
left join followed f using (drug)
