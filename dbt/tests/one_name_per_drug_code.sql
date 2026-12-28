-- Each drug code belongs to one drug, and each drug to one type.
select ndc as repeated from {{ ref('int_drugs') }} group by ndc having count(*) > 1
union all
select ndc from {{ ref('int_drugs') }} where drug is null or drug_type is null
union all
select any_value(ndc) from {{ ref('int_drugs') }} group by drug having count(distinct drug_type) > 1
