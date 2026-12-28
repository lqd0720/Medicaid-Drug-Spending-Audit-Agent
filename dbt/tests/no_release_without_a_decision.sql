-- A flagged number may be approved only by a decision made on the number as it is now
select s.state, s.drug, s.quarter
from {{ ref('number_status') }} s
join {{ ref('flags') }} f using (state, drug, quarter_start)
where s.status = 'approved'
  and (f.check_name = 'state_prescriptions'
       or not exists (select 1 from {{ source('ops', 'decisions') }} d
                      where d.state = s.state and d.drug = s.drug and d.quarter = s.quarter
                        and d.fingerprint = s.fingerprint and d.verdict = 'approve'))
