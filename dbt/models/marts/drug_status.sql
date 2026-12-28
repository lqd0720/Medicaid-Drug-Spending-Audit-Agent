-- What the state's drug list says about each followed drug, and when that changed.
-- One row per listed drug, form and period with the same status.
with versions as (
    select effective, row_number() over (order by effective) as v
    from (select distinct effective from {{ ref('stg_drug_list') }})
),
listed as (
    select {{ title_case('l.drug_name') }} as drug, {{ title_case('l.listed_name') }} as listed_name,
           l.form, l.status, l.note, l.effective, l.url, v.v
    from {{ ref('stg_drug_list') }} l join versions v using (effective)
    qualify row_number() over (partition by listed_name, form, effective order by status, note) = 1
),
periods as (
    select *, v - row_number() over (partition by listed_name, form, status, note order by v) as period
    from listed
)
select
    drug, listed_name, form, status, note,
    min(effective) as first_listed,
    max(effective) as last_listed,
    max(v) = (select max(v) from versions) as is_current,
    min(v) = 1 as since_first_saved_list,  -- the status may be older than our first copy
    arg_min(url, effective) as url
from periods
where drug in (select drug from {{ ref('int_drugs') }})
group by drug, listed_name, form, status, note, period
