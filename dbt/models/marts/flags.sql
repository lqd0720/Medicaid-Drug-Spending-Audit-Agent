-- The SQL checks: one row per odd number and check, with the cause simple rules suggest.
-- rule_cause is the baseline the audit agent has to beat.
with m as (
    select m.*, r.worst_rows_change, r.state_prescriptions_change, v.revision, v.revision_pct
    from {{ ref('metrics_state_drug_quarter') }} m
    left join {{ ref('int_state_rows') }} r using (state, quarter_start)
    left join {{ ref('revisions') }} v using (state, drug, quarter_start)
    where not m.is_national
),

checks as (
    select *, 'spend_change' as check_name, spend_change_pct as observed, peer_spend_change_pct as typical,
        abs(spend_change) as dollars,
        printf('Spend moved %+.0f%% from last quarter; other states moved %+.0f%%',
               100 * spend_change_pct, 100 * peer_spend_change_pct) as reason
    from m
    where abs(spend_change_pct) > {{ var('spend_change') }} and abs(spend_change) >= {{ var('spend_change_min') }}

    union all
    select *, 'price_change', price_change_pct, 0, abs(price_effect),
        printf('Price of the same products moved %+.0f%% from last quarter', 100 * price_change_pct)
    from m
    where abs(price_change_pct) > {{ var('price_change') }} and greatest(spend, spend_last_quarter) >= {{ var('min_spend') }}

    union all
    select *, 'price_vs_nadac', price_vs_nadac, peer_price_vs_nadac, abs(spend - spend / price_vs_nadac),
        printf('Price is %.2f times the national average cost; other states pay %.2f times',
               price_vs_nadac, peer_price_vs_nadac)
    from m
    where abs(price_vs_nadac - 1) > {{ var('price_vs_nadac') }} and spend >= {{ var('min_spend') }}

    union all
    select *, 'units_per_prescription', units_per_prescription, peer_units_per_prescription, spend,
        printf('%.2f units per prescription; other states have %.2f',
               units_per_prescription, peer_units_per_prescription)
    from m
    where abs(units_per_prescription / peer_units_per_prescription - 1) > {{ var('units_per_rx') }}
        and spend >= {{ var('min_spend') }}

    union all
    select *, 'hidden_rows', hidden_row_share, hidden_row_share - hidden_row_share_change, spend_last_quarter,
        printf('Hidden rows went from %.0f%% to %.0f%%',
               100 * (hidden_row_share - hidden_row_share_change), 100 * hidden_row_share)
    from m
    where hidden_row_share_change > {{ var('hidden_share_change') }} and spend_last_quarter >= {{ var('min_spend') }}

    union all
    select *, 'revision', revision_pct, 0, abs(revision),
        printf('CMS revised this number by %+.0f%%', 100 * revision_pct)
    from m
    where abs(revision_pct) > {{ var('revision_change') }} and abs(revision) >= {{ var('min_spend') }}

    -- Holds every number in a state whose total moved, however normal each one looks by itself.
    union all
    select *, 'state_prescriptions', state_prescriptions_change, 0, coalesce(abs(spend_change), spend),
        printf('Prescriptions for all drugs in this state moved %+.0f%% from last quarter',
               100 * state_prescriptions_change)
    from m
    where abs(state_prescriptions_change) > {{ var('state_rx_change') }}
        and spend is not null and greatest(spend, spend_last_quarter) > 0
)

select
    state, drug, quarter_start, quarter, check_name, observed, typical,
    dollars::double as dollars_affected, reason,
    case
        when worst_rows_change < -{{ var('state_rows_drop') }} and spend_change < 0 then 'data error'
        when state_prescriptions_change < -{{ var('state_rx_change') }} and spend_change < 0 then 'data error'
        when abs(revision_pct) > {{ var('revision_change') }} then 'data error'
        when check_name in ('price_vs_nadac', 'price_change', 'units_per_prescription') then 'data error'
        when check_name = 'spend_change' and abs(volume_effect) > 0.8 * abs(spend_change)
            and coalesce(hidden_row_share_change, 0) <= {{ var('hidden_share_change') }} then 'real change'
        else 'unclear'
    end as rule_cause,
    case
        when worst_rows_change < -{{ var('state_rows_drop') }} and spend_change < 0
            then printf('Rows for this state fell %.0f%% across all drugs', -100 * worst_rows_change)
        when state_prescriptions_change < -{{ var('state_rx_change') }} and spend_change < 0
            then 'Prescriptions fell across all drugs, not just this one'
        when abs(revision_pct) > {{ var('revision_change') }} then 'The number changed between file versions'
        when check_name = 'price_vs_nadac' then 'Price is far from the national average cost'
        when check_name = 'price_change' then 'Price jumped for the same products'
        when check_name = 'units_per_prescription' then 'Quantity is out of line with other states'
        when check_name = 'spend_change' and abs(volume_effect) > 0.8 * abs(spend_change)
            and coalesce(hidden_row_share_change, 0) <= {{ var('hidden_share_change') }}
            then 'Volume moved while row counts and price look normal'
        else 'No rule matches'
    end as rule_reason
from checks
