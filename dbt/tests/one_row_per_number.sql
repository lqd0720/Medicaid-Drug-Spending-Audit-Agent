select state, drug, quarter_start from {{ ref('metrics_state_drug_quarter') }} group by all having count(*) > 1
union all
select state, drug, quarter_start from {{ ref('number_status') }} group by all having count(*) > 1
