select state, drug, quarter_start, check_name from {{ ref('flags') }} group by all having count(*) > 1
