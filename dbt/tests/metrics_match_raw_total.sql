-- No spending gained or lost between the raw files and the metrics.
with raw_total as (
    select sum(s.total_amount_reimbursed::decimal(18, 2)) as t
    from {{ source('raw', 'sdud') }} s
    join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
    where v.recency = 1 and s.ndc in (select ndc from {{ ref('glp1_drugs') }})
),
metric_total as (select sum(spend) as t from {{ ref('metrics_state_drug_quarter') }})
select * from raw_total, metric_total where raw_total.t is distinct from metric_total.t
