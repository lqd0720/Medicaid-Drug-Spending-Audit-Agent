-- GLP-1 rows from every file version, typed. Hidden values stay null.
select
    v.recency as version_recency,
    s.state,
    s.state = 'XX' as is_national,
    s.utilization_type,
    s.ndc,
    d.drug,
    make_date(s.year::int, s.quarter::int * 3 - 2, 1) as quarter_start,
    s.suppression_used = 'true' as is_hidden,
    s.units_reimbursed::double as units,
    s.number_of_prescriptions::bigint as prescriptions,
    s.total_amount_reimbursed::decimal(18, 2) as spend
from {{ source('raw', 'sdud') }} s
join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
join {{ ref('glp1_drugs') }} d using (ndc)
