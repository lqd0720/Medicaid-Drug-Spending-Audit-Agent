-- Warns when CMS data has a GLP-1 drug code that is not in seeds/glp1_drugs.csv yet.
{{ config(severity='warn') }}
select distinct ndc, product_name from {{ source('raw', 'sdud') }}
where regexp_matches(upper(product_name),
    'OZEMPIC|WEGOVY|RYBELSUS|MOUNJARO|ZEPBOUND|TRULICITY|VICTOZA|SAXENDA|BYDUREON|BYETTA|LIRAGLUT|SEMAGLUT|TIRZEP|EXENAT|EXANAT|SOLIQUA|XULTOPHY|FOUNDAYO')
    and ndc not in (select ndc from {{ ref('glp1_drugs') }})
