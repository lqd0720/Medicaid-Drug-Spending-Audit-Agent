select * from {{ ref('metrics_state_drug_quarter') }}
where abs(price_effect + volume_effect - spend_change) > 1
