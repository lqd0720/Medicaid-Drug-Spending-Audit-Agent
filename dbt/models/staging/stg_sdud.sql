-- State rows from the last two file versions, typed. Hidden values stay null.
-- XX is CMS's national total, not a state. Only the health check uses it.
{{ config(materialized='view') }}
select
    v.recency as version_recency,
    s.state,
    s.utilization_type,
    s.ndc,
    make_date(s.year::int, s.quarter::int * 3 - 2, 1) as quarter_start,
    s.suppression_used = 'true' as is_hidden,
    s.units_reimbursed::double as units,
    s.number_of_prescriptions::bigint as prescriptions,
    s.total_amount_reimbursed::decimal(18, 2) as spend,
    s.medicaid_amount_reimbursed::double as medicaid_spend,
    s.non_medicaid_amount_reimbursed::double as other_spend
from {{ source('raw', 'sdud') }} s
join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
where v.recency <= 2 and s.state <> 'XX'
