-- The state's Preferred Drug List, every saved version, with names cleaned and grouped.
-- "HUMIRA PEN" and "HUMIRA" share a heading, so both become HUMIRA, the shortest name.
with listed as (
    select distinct effective, url, drug_type, drug_class, note, form, status,
           {{ clean_name('drug') }} as listed_name
    from {{ source('raw', 'drug_list') }}
    where state = '{{ var("focus_state") }}'
),
-- A name can sit under several headings. Use the latest list, then the heading with most rows.
headings as (
    select listed_name, drug_type, drug_class
    from listed
    group by listed_name, drug_type, drug_class, effective
    qualify row_number() over (
        partition by listed_name order by effective desc, count(*) desc, drug_type, drug_class) = 1
),
grouped as (
    select n.listed_name, min(n.drug_type) as main_type,
           coalesce(arg_min(s.listed_name, length(s.listed_name)), n.listed_name) as drug_name
    from headings n
    left join headings s on s.drug_type = n.drug_type and s.drug_class = n.drug_class
        and starts_with(n.listed_name, s.listed_name || ' ')
    group by n.listed_name
)
select l.*, g.drug_name, g.main_type
from listed l join grouped g using (listed_name)
