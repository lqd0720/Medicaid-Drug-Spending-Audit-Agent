-- The SQL checks: one row per odd number and check, with the cause simple rules suggest.
-- The rule columns are the baseline the audit agent has to beat; it must not see them.
-- The codes are explained in agent/causes.py.
with m as (
    select m.*, m.drug = 'All other drugs' as is_rest,
        -- With only a few states to compare, the typical state is mostly this state itself
        m.peer_states < {{ var('min_peers') }} as few_peers, r.worst_rows_change, r.state_prescriptions_change, v.revision, v.revision_pct,
        g.missing_rows, g.missing_spend, g.states_that_lost_it
    from {{ ref('metrics_state_drug_quarter') }} m
    left join {{ ref('int_state_rows') }} r using (state, quarter_start)
    left join {{ ref('revisions') }} v using (state, drug, quarter_start)
    left join {{ ref('int_missing_rows') }} g using (state, drug, quarter_start)
),

checks as (
    -- 1. Values that are wrong or doubtful by themselves
    select *, 'invalid_values' as check_name, invalid_rows as observed, 0 as typical, abs(spend) as dollars,
        printf('%d rows have values that cannot be right: negative, blank, duplicated, not adding up, or spending without units or prescriptions',
               invalid_rows::int) as reason
    from m
    where invalid_rows > 0

    union all
    select *, 'zero_spend', zero_spend_rows, 0, coalesce(cost_at_nadac, 0),
        printf('%d rows report units or prescriptions but $0 of spending', zero_spend_rows::int)
    from m
    where zero_spend_rows > 0 and not is_rest

    union all
    select *, 'cost_per_prescription', cost_per_prescription, peer_cost_per_prescription, spend,
        printf('$%.0f per prescription; other states pay $%.0f', cost_per_prescription, peer_cost_per_prescription)
    from m
    where (cost_per_prescription > {{ var('cost_per_rx_times') }} * peer_cost_per_prescription
           or cost_per_prescription < peer_cost_per_prescription / {{ var('cost_per_rx_times') }})
        and greatest(spend, prescriptions * peer_cost_per_prescription) >= {{ var('min_dollars') }}
        and not few_peers and not is_rest

    union all
    -- Cheap generics cost more than the national price everywhere, because pharmacies are also paid a
    -- fee for each prescription. So the price must be odd against the typical state as well.
    -- Size is judged by the larger of actual spend and cost at the national price. Otherwise a price
    -- that is far too low would make the number look too small to check.
    select *, 'price_vs_nadac', price_vs_nadac, peer_price_vs_nadac, abs(spend_with_nadac - cost_at_nadac),
        printf('Price is %.2f times the national average cost; other states pay %.2f times',
               price_vs_nadac, peer_price_vs_nadac)
    from m
    where abs(price_vs_nadac - 1) > {{ var('price_vs_nadac') }}
        and (few_peers or abs(price_vs_nadac / nullif(peer_price_vs_nadac, 0) - 1) > {{ var('price_vs_nadac') }})
        and greatest(spend, cost_at_nadac) >= {{ var('min_dollars') }} and not is_rest

    union all
    select *, 'units_per_prescription', units_per_prescription, peer_units_per_prescription, spend,
        printf('%.2f units per prescription; other states have %.2f for the same products',
               units_per_prescription, peer_units_per_prescription)
    from m
    where abs(units_per_prescription / peer_units_per_prescription - 1) > {{ var('units_per_rx') }}
        and greatest(spend, prescriptions * peer_cost_per_prescription) >= {{ var('min_dollars') }}
        and not few_peers and not is_rest

    -- 3. Values that moved sharply from last quarter
    union all
    select *, 'spend_change', spend_change_pct, peer_spend_change_pct, abs(spend_change),
        printf('Spend moved %+.0f%% from last quarter; other states moved %+.0f%%',
               100 * spend_change_pct, 100 * peer_spend_change_pct)
    from m
    -- A large percentage, a move big enough to shift the state's total whatever the percentage,
    -- or a smaller one that other states don't share
    where (abs(spend_change_pct) > {{ var('spend_change') }}
           or abs(spend_change) >= {{ var('state_spend_share') }} * state_spend_last_quarter
           or (not few_peers and abs(spend_change_pct) > {{ var('spend_change_vs_peers') }}
               and abs(spend_change_pct - peer_spend_change_pct) > {{ var('spend_change_vs_peers') }}))
        and abs(spend_change) >= {{ var('min_dollars') }} and spend_last_quarter > 0

    union all
    -- No percentage exists when last quarter was zero, hidden or absent, so spend_change can't see these.
    select *, 'spend_from_nothing', spend, 0, spend,
        printf('$%.0f of spending after a quarter with none visible', spend::double)
    from m
    where coalesce(spend_last_quarter, 0) = 0 and spend >= {{ var('min_dollars') }}
        and quarter_start > (select min(quarter_start) from m)

    union all
    select *, 'price_change', price_change_pct, peer_price_change_pct, abs(price_effect),
        printf('Price of the same products moved %+.0f%% from last quarter; other states moved %+.0f%%',
               100 * price_change_pct, 100 * peer_price_change_pct)
    from m
    where abs(price_change_pct) > {{ var('price_change') }}
        and (few_peers or abs(price_change_pct - peer_price_change_pct) > {{ var('price_change') }})
        and greatest(spend, spend_last_quarter) >= {{ var('min_dollars') }} and not is_rest

    union all
    select *, 'hidden_rows', hidden_row_share, hidden_row_share - hidden_row_share_change, spend_last_quarter,
        printf('Hidden rows went from %.0f%% to %.0f%%',
               100 * (hidden_row_share - hidden_row_share_change), 100 * hidden_row_share)
    from m
    -- Only when visible spending fell with it
    where hidden_row_share_change > {{ var('hidden_share_change') }}
        and spend_last_quarter - coalesce(spend, 0) >= {{ var('min_dollars') }} and not is_rest

    union all
    -- Holds every number in a state whose total moved, however normal each one looks by itself.
    select *, 'state_prescriptions', state_prescriptions_change, 0, coalesce(abs(spend_change), spend),
        printf('Prescriptions for all drugs in this state moved %+.0f%% from last quarter',
               100 * state_prescriptions_change)
    from m
    where abs(state_prescriptions_change) > {{ var('state_rx_change') }}
        and spend is not null and greatest(spend, spend_last_quarter) > 0

    union all
    select *, 'missing_row', missing_rows, 0, missing_spend,
        printf('%d large rows from last quarter are gone, worth $%.0f then', missing_rows::int, missing_spend::double)
    from m
    where missing_rows > 0

    -- 4. Values CMS changed later
    union all
    select *, 'revision', revision_pct, 0, abs(revision),
        printf('CMS revised this number by %+.0f%%', 100 * revision_pct)
    from m
    where abs(revision_pct) > {{ var('revision_change') }} and abs(revision) >= {{ var('min_dollars') }}
),

-- The simple rules: the first one that fits gives the cause.
ruled as (
    select *,
        case
            when check_name = 'invalid_values'
                then {'cause': 'data error', 'code': 'impossible_values', 'reason': 'The reported values cannot be right'}
            when check_name = 'zero_spend'
                then {'cause': 'unclear', 'code': 'no_explanation', 'reason': 'Drugs were dispensed, but no spending is reported'}
            when worst_rows_change < -{{ var('state_rows_drop') }} and spend_change < 0
                then {'cause': 'data error', 'code': 'incomplete_state', 'reason': printf('Rows for this state fell %.0f%% across all drugs', -100 * worst_rows_change)}
            when state_prescriptions_change < -{{ var('state_rx_change') }} and spend_change < 0
                then {'cause': 'data error', 'code': 'incomplete_state', 'reason': 'Prescriptions fell across all drugs, not just this one'}
            when abs(revision_pct) > {{ var('revision_change') }}
                then {'cause': 'data error', 'code': 'wrong_revision', 'reason': 'The number changed between file versions'}
            when check_name = 'cost_per_prescription'
                then {'cause': 'data error', 'code': 'wrong_price', 'reason': 'Cost per prescription is far from the typical state'}
            when check_name = 'price_vs_nadac'
                then {'cause': 'data error', 'code': 'wrong_price', 'reason': 'Price is far from the national average cost'}
            when check_name = 'price_change'
                then {'cause': 'data error', 'code': 'wrong_price', 'reason': 'Price jumped for the same products, but not in other states'}
            when check_name = 'units_per_prescription'
                then {'cause': 'data error', 'code': 'wrong_units', 'reason': 'Quantity is out of line with other states'}
            -- Checked against other states: a drug that left the market is gone almost everywhere
            when check_name = 'missing_row' and states_that_lost_it > 0.5
                then {'cause': 'real change', 'code': 'left_market', 'reason': 'Most states no longer report these rows'}
            when check_name = 'missing_row'
                then {'cause': 'data error', 'code': 'incomplete_drug', 'reason': 'Large rows are gone here, but not in most other states'}
            when is_new and (check_name = 'spend_from_nothing'
                             or check_name = 'spend_change' and spend_change > 0 and volume_effect > 0.8 * spend_change)
                then {'cause': 'real change', 'code': 'new_drug', 'reason': 'No state reported this drug more than a year ago, and use is growing'}
            when check_name = 'spend_change' and abs(volume_effect) > 0.8 * abs(spend_change)
                and coalesce(hidden_row_share_change, 0) <= {{ var('hidden_share_change') }}
                then {'cause': 'real change', 'code': 'use_change', 'reason': 'Volume moved while row counts and price look normal'}
            else {'cause': 'unclear', 'code': 'no_explanation', 'reason': 'No rule matches'}
        end as rule
    from checks
)

select
    state, drug, quarter_start, quarter, check_name, observed::double as observed, typical::double as typical,
    dollars::double as dollars_affected, reason, rule.cause as rule_cause, rule.code as rule_code, rule.reason as rule_reason
from ruled
