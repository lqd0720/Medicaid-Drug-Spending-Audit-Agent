-- No spending gained or lost between the raw files, the metrics and the dashboard.
with raw_total as (
    select s.state, sum(s.total_amount_reimbursed::decimal(18, 2)) as t
    from {{ source('raw', 'sdud') }} s
    join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
    where v.recency = 1 and s.state <> 'XX' group by s.state
),
metric_total as (select state, sum(spend) as t from {{ ref('metrics_state_drug_quarter') }} group by state),
levels as (select level, sum(spend) as t from {{ ref('dashboard_summary') }} group by level)
select r.state, r.t, m.t as other from raw_total r full join metric_total m using (state) where r.t is distinct from m.t
union all
select l.level, r.t, l.t from levels l join raw_total r on r.state = '{{ var("focus_state") }}' where r.t is distinct from l.t
