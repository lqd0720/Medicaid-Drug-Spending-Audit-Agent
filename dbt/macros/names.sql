{# Upper case, single spaces, and salts written out so "HCL" matches "HYDROCHLORIDE". #}
{% macro clean_name(column) -%}
trim(regexp_replace(regexp_replace(regexp_replace(upper({{ column }}),
    '\bHCL\b', 'HYDROCHLORIDE', 'g'), '\bSOD\b', 'SODIUM', 'g'), '\s+', ' ', 'g'))
{%- endmacro %}

{% macro title_case(column) -%}
array_to_string(list_transform(string_split(lower({{ column }}), ' '), lambda w: if(w in ('and', 'of', 'or', 'with', 'for'), w, upper(w[1]) || w[2:])), ' ')
{%- endmacro %}
