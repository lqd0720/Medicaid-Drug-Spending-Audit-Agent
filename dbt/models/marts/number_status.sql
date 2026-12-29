-- The gate: every state number, approved or held. A flagged number is held until the audit agent
-- or a person approves it. A number with no visible value has nothing to approve.
--
-- A decision counts only while its fingerprint matches: if CMS changes the number, or the one before it,
-- or another check flags it, the decision expires and the number is held again. Units are added up with tiny
-- differences from run to run, so they are rounded twice: otherwise a total ending in .5 could go either way.
with numbers as (
    select
        m.state, m.drug, m.quarter_start, m.quarter, m.spend,
        count(f.check_name) as flags,
        coalesce(bool_or(f.check_name = 'state_prescriptions'), false) as whole_state,
        md5(concat_ws('|',
            {% for t in ['m', 'b'] %}
            coalesce({{ t }}.spend::varchar, '-'), coalesce(round(round({{ t }}.units, 3))::varchar, '-'),
            coalesce({{ t }}.prescriptions::varchar, '-'), coalesce({{ t }}.hidden_rows::varchar, '-'),
            {% endfor %}
            coalesce(string_agg(f.check_name, ',' order by f.check_name), '-'))) as fingerprint
    from {{ ref('metrics_state_drug_quarter') }} m
    left join {{ ref('metrics_state_drug_quarter') }} b
        on b.state = m.state and b.drug = m.drug and b.quarter_start = m.quarter_start - interval 3 month
    left join {{ ref('flags') }} f on f.state = m.state and f.drug = m.drug and f.quarter_start = m.quarter_start
    group by m.state, m.drug, m.quarter_start, m.quarter, m.spend, m.units, m.prescriptions, m.hidden_rows,
        b.spend, b.units, b.prescriptions, b.hidden_rows
),
decisions as (
    -- A person's decision beats the agent's, whichever came last
    select * from {{ source('ops', 'decisions') }}
    where drug is not null
    qualify row_number() over (partition by state, drug, quarter, fingerprint
                               order by decided_by = 'person' desc, decided_at desc) = 1
),
decided as (
    select n.*, d.decided_by, d.verdict, d.cause, d.other_drug,
        -- Approving one drug can't release a quarter in which the whole state looks wrong
        n.flags > 0 and not n.whole_state and coalesce(d.verdict = 'approve', false) as is_released
    from numbers n
    left join decisions d using (state, drug, quarter, fingerprint)
),
wrong_before as (
    -- "This number is right; the one before it was wrong" also holds the one before, flagged or not
    select state, drug, quarter_start - interval 3 month as quarter_start
    from decided where is_released and cause = 'earlier_quarter_wrong'
),
judged as (
    select d.*, w.drug is not null and coalesce(d.decided_by, '') <> 'person' as is_wrong_before
    from decided d left join wrong_before w using (state, drug, quarter_start)
)
select
    state, drug, quarter_start, quarter, spend, flags, fingerprint, decided_by, verdict, cause, other_drug,
    case when is_wrong_before or (flags > 0 and not is_released) then 'held'
         when spend is null and flags = 0 then 'hidden by CMS'
         else 'approved' end as status,
    case when whole_state then 'whole state'
         when is_wrong_before then 'next quarter shows it was wrong'
         when flags = 0 or is_released then null
         when verdict is null then 'not reviewed'
         when verdict = 'data error' then 'data error'
         else 'needs a person' end as held_because
from judged
