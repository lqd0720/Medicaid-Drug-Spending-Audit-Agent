-- One row per drug code: which drug it is and what type. Nothing here is set by hand.
-- 1. The longest name on the state's drug list that starts the product's name.
-- 2. Otherwise the product's own name, cut before its strength or pack size.
with codes as (
    -- Cut to 10 characters by CMS, and spelled differently by some states: take the most common
    select distinct on (ndc) ndc, product_name as short_name
    from (select ndc, product_name, count(*) as n from {{ source('raw', 'sdud') }} group by all)
    order by ndc, n desc, product_name
),
products as (
    -- the file holds a snapshot for every quarter, so take the newest
    select ndc, arg_max(fda_product_name, year || quarter) as full_name,
           arg_max(nullif(trim(unit_type), ''), year || quarter) as unit_type
    from {{ source('raw', 'drug_products') }} p
    join {{ source('ops', 'file_versions') }} v using (dataset, version_id)
    where v.recency = 1
    group by ndc
),
named as (
    select ndc, unit_type, {{ clean_name("coalesce(nullif(trim(full_name), ''), short_name)") }} as product,
           regexp_extract(product, '^[^ ]+') as first_word
    from codes left join products using (ndc)
),
listed as (
    select distinct listed_name, drug_name, main_type, regexp_extract(listed_name, '^[^ ]+') as first_word
    from {{ ref('stg_drug_list') }}
),
matched as (
    select n.ndc, arg_max(l.drug_name, length(l.listed_name)) as drug_name,
           arg_max(l.main_type, length(l.listed_name)) as drug_type
    from named n
    join listed l on l.first_word = n.first_word
        and (n.product = l.listed_name or starts_with(n.product, l.listed_name || ' '))
    group by n.ndc
),
own_name as (
    select ndc, coalesce(
        nullif(regexp_replace(regexp_replace(product, '[ ,/-]*[(,0-9].*$', ''),
            ' (TABLETS?|TABS?|CAPSULES?|CAPS?|INJECTION|INJ|VIALS?|KIT|SYRINGE)$', ''), ''),
        product) as drug_name
    from named
)
select n.ndc, n.unit_type,
    {{ title_case('coalesce(m.drug_name, o.drug_name)') }} as drug,
    -- One type per drug, so it can't move between types from one quarter or state to the next
    coalesce(max({{ title_case('m.drug_type') }}) over (partition by coalesce(m.drug_name, o.drug_name)),
             'Not on the state''s drug list') as drug_type
from named n
join own_name o using (ndc)
left join matched m using (ndc)
