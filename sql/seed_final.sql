
BEGIN;

-- Past gym visits
INSERT INTO session (user_id, location_id, date, check_in, check_out, is_active)
SELECT v.user_id, v.location_id, v.check_in::date, v.check_in,
       v.check_in + v.minutes * INTERVAL '1 minute', false
FROM (
    SELECT u.user_id,
           l.location_id,
           (CURRENT_DATE - d)::timestamp
             + (6 + abs(hashtext(u.user_id::text || d)) % 14) * INTERVAL '1 hour'
             + (abs(hashtext(d || u.user_id::text)) % 60) * INTERVAL '1 minute' AS check_in,
           30 + abs(hashtext(u.email || d)) % 91 AS minutes
    FROM gym_user u
    CROSS JOIN generate_series(1, 56) AS d
    JOIN LATERAL (
        SELECT location_id FROM location
        ORDER BY name
        OFFSET abs(hashtext(u.user_id::text)) % 4 + (d % 3)
        LIMIT 1
    ) l ON true
    WHERE u.role = 'gym_user'
      AND abs(hashtext(u.user_id::text || 'visit' || d)) % 4 = 0
) v
WHERE (SELECT count(*) FROM session) < 100;

-- A few members checked in right now, so occupancy is not zero
INSERT INTO session (user_id, location_id, date, check_in, is_active)
SELECT u.user_id, l.location_id,
       ((now() AT TIME ZONE 'America/New_York') - (10 + u.rn * 7) * INTERVAL '1 minute')::date,
       (now() AT TIME ZONE 'America/New_York') - (10 + u.rn * 7) * INTERVAL '1 minute',
       true
FROM (SELECT user_id, row_number() OVER (ORDER BY email) AS rn
      FROM gym_user WHERE role = 'gym_user') u
JOIN LATERAL (SELECT location_id FROM location ORDER BY name OFFSET u.rn % 3 LIMIT 1) l ON true
WHERE u.rn <= 6
  AND NOT EXISTS (SELECT 1 FROM session WHERE is_active);

--  Membership history: older memberships that expired or were cancelled,
--  plus a few day passes
INSERT INTO subscription (user_id, subscription_type, start_date, end_date, status, price)
SELECT u.user_id,
       CASE WHEN u.rn % 4 = 0 THEN 'daily' ELSE 'monthly' END,
       CASE WHEN u.rn % 4 = 0 THEN DATE '2026-09-12' ELSE DATE '2026-07-01' END,
       CASE WHEN u.rn % 4 = 0 THEN DATE '2026-09-12' ELSE DATE '2026-07-31' END,
       CASE WHEN u.rn % 5 = 0 THEN 'cancelled' ELSE 'expired' END,
       CASE WHEN u.rn % 4 = 0 THEN 5.00 ELSE 25.00 END
FROM (SELECT user_id, row_number() OVER (ORDER BY email) AS rn
      FROM gym_user WHERE role = 'gym_user') u
WHERE NOT EXISTS (SELECT 1 FROM subscription WHERE status IN ('expired', 'cancelled'));

-- Upcoming classes: two December classes for every group
INSERT INTO activity (group_id, location_id, name, description, start_time, end_time, capacity)
SELECT g.group_id, l.location_id,
       g.name || ' - ' || to_char(s.start_time, 'Mon DD'),
       'Weekly ' || lower(g.name) || ' class. ' || coalesce(g.description, ''),
       s.start_time, s.start_time + INTERVAL '1 hour',
       15 + (g.rn % 4) * 5
FROM (SELECT group_id, name, description, row_number() OVER (ORDER BY name) AS rn FROM gym_group) g
CROSS JOIN LATERAL (
    VALUES (TIMESTAMP '2026-12-01 07:00' + (g.rn % 10) * INTERVAL '1 day' + (g.rn % 5) * INTERVAL '2 hours'),
           (TIMESTAMP '2026-12-08 07:00' + (g.rn % 10) * INTERVAL '1 day' + (g.rn % 5) * INTERVAL '2 hours')
) s(start_time)
JOIN LATERAL (SELECT location_id FROM location ORDER BY name OFFSET g.rn % 6 LIMIT 1) l ON true
WHERE NOT EXISTS (SELECT 1 FROM activity WHERE start_time >= TIMESTAMP '2026-12-01');

-- Sign-ups for the upcoming classes (a few spots left in each)
INSERT INTO registration (user_id, activity_id, registration_date)
SELECT u.user_id, a.activity_id, DATE '2026-11-25' + (u.rn % 5)::int
FROM (SELECT activity_id, capacity, row_number() OVER (ORDER BY start_time) AS an
      FROM activity WHERE start_time >= TIMESTAMP '2026-12-01') a
JOIN (SELECT user_id, row_number() OVER (ORDER BY email) AS rn
      FROM gym_user WHERE role = 'gym_user') u
  ON abs(hashtext(u.user_id::text || a.activity_id::text)) % 3 = 0
WHERE NOT EXISTS (SELECT 1 FROM registration r JOIN activity x USING (activity_id)
                  WHERE x.start_time >= TIMESTAMP '2026-12-01')
ON CONFLICT DO NOTHING;

COMMIT;

-- Row counts after loading
SELECT 'gym_user' AS table_name, count(*) FROM gym_user
UNION ALL SELECT 'location', count(*) FROM location
UNION ALL SELECT 'gym_group', count(*) FROM gym_group
UNION ALL SELECT 'activity', count(*) FROM activity
UNION ALL SELECT 'registration', count(*) FROM registration
UNION ALL SELECT 'subscription', count(*) FROM subscription
UNION ALL SELECT 'session', count(*) FROM session;
