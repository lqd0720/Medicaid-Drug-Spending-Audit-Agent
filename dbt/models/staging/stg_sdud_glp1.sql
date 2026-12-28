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
    s.total_amount_reimbursed::decimal(18, 2) as spend,
    -- Nothing about a hidden row can be checked, except that it isn't there twice.
    coalesce(count(*) over (partition by s.dataset, s.version_id, s.state, s.utilization_type, s.ndc, s.year, s.quarter) > 1
        or not is_hidden and (
            units is null or prescriptions is null or spend is null
            or least(units, prescriptions, spend, s.medicaid_amount_reimbursed::double, s.non_medicaid_amount_reimbursed::double) < 0
            or spend > 0 and (units = 0 or prescriptions = 0)
            or abs(s.medicaid_amount_reimbursed::double + s.non_medicaid_amount_reimbursed::double - spend) > 1
        ), false) as is_invalid,
    -- Common in the CMS files, so doubtful rather than wrong
    coalesce(not is_hidden and spend = 0 and (units > 0 or prescriptions > 0), false) as is_zero_spend
from {{ source('raw', 'sdud') }} s
join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
join {{ ref('glp1_drugs') }} d using (ndc)
