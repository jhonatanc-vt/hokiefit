"""Statistical reports for each type of user.

Every report uses the aggregate functions MIN, MAX, AVG, COUNT and/or SUM.
  "aggs"  - which aggregates the report uses (shown on the page)
  "chart" - (label column, number column) drawn as a bar chart; None = no chart
Parameters available to every query: %(user_id)s, %(tz)s, %(is_staff)s
"""

# Minutes of a visit (duration is check_out - check_in, an interval)
MIN = "EXTRACT(EPOCH FROM s.duration) / 60"

# Instructors see their own groups; staff see every group
MY_GROUPS = "(%(is_staff)s OR g.instructor_id = %(user_id)s::uuid)"

REPORTS = {
    # ------------------------------------------------------------- members
    "member": [
        {
            "title": "My visits by gym",
            "about": "How often I go to each gym and how long I usually stay.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": ("gym", "visits"),
            "sql": f"""
SELECT l.name AS gym,
       COUNT(*)                                     AS visits,
       ROUND(SUM({MIN}) / 60, 1)                    AS total_hours,
       ROUND(AVG({MIN}))                            AS avg_minutes,
       ROUND(MIN({MIN}))                            AS shortest_minutes,
       ROUND(MAX({MIN}))                            AS longest_minutes
FROM session s JOIN location l ON l.location_id = s.location_id
WHERE s.user_id = %(user_id)s::uuid AND NOT s.is_active
GROUP BY l.name
ORDER BY visits DESC;""",
        },
        {
            "title": "My visits by month",
            "about": "My workout totals for each month.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": ("month", "visits"),
            "sql": f"""
SELECT to_char(date_trunc('month', s.check_in), 'YYYY-MM')  AS month,
       COUNT(*)                                        AS visits,
       ROUND(SUM({MIN}) / 60, 1)                       AS total_hours,
       ROUND(AVG({MIN}))                               AS avg_minutes,
       MIN(s.date)                                     AS first_visit,
       MAX(s.date)                                     AS last_visit
FROM session s
WHERE s.user_id = %(user_id)s::uuid AND NOT s.is_active
GROUP BY 1
ORDER BY 1;""",
        },
        {
            "title": "My visits by day of the week",
            "about": "Which days I work out the most.",
            "aggs": "COUNT, AVG, MAX",
            "chart": ("day", "visits"),
            "sql": f"""
SELECT to_char(s.check_in, 'Dy')     AS day,
       COUNT(*)                      AS visits,
       ROUND(AVG({MIN}))             AS avg_minutes,
       ROUND(MAX({MIN}))             AS longest_minutes
FROM session s
WHERE s.user_id = %(user_id)s::uuid AND NOT s.is_active
GROUP BY EXTRACT(ISODOW FROM s.check_in), 1
ORDER BY EXTRACT(ISODOW FROM s.check_in);""",
        },
        {
            "title": "My membership spending",
            "about": "What I have paid for each kind of plan.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": ("plan", "total_paid"),
            "sql": """
SELECT subscription_type     AS plan,
       COUNT(*)              AS times_bought,
       SUM(price)            AS total_paid,
       ROUND(AVG(price), 2)  AS avg_price,
       MIN(start_date)       AS first_start,
       MAX(end_date)         AS last_end
FROM subscription
WHERE user_id = %(user_id)s::uuid
GROUP BY subscription_type
ORDER BY total_paid DESC;""",
        },
        {
            "title": "My classes by group",
            "about": "Classes I have signed up for, grouped by the group that runs them.",
            "aggs": "COUNT, MIN, MAX, AVG",
            "chart": ("group_name", "classes"),
            "sql": """
SELECT g.name                                                       AS group_name,
       COUNT(*)                                                     AS classes,
       MIN(a.start_time)::date                                      AS first_class,
       MAX(a.start_time)::date                                      AS last_class,
       ROUND(AVG(EXTRACT(EPOCH FROM a.end_time - a.start_time) / 60)) AS avg_class_minutes
FROM registration r
JOIN activity a  ON a.activity_id = r.activity_id
JOIN gym_group g ON g.group_id = a.group_id
WHERE r.user_id = %(user_id)s::uuid
GROUP BY g.name
ORDER BY classes DESC;""",
        },
    ],

    # --------------------------------------------------------- instructors
    "instructor": [
        {
            "title": "Group sizes",
            "about": "How many members each group has and when people joined.",
            "aggs": "COUNT, MIN, MAX",
            "chart": ("group_name", "members"),
            "sql": f"""
SELECT g.name               AS group_name,
       COUNT(m.user_id)     AS members,
       MIN(m.joined_date)   AS first_join,
       MAX(m.joined_date)   AS latest_join
FROM gym_group g
LEFT JOIN gym_group_membership m ON m.group_id = g.group_id
WHERE {MY_GROUPS}
GROUP BY g.group_id, g.name
ORDER BY members DESC, g.name;""",
        },
        {
            "title": "Class sign-ups by group",
            "about": "Number of classes per group, total sign-ups and the average per class.",
            "aggs": "COUNT, SUM, AVG, MAX",
            "chart": ("group_name", "total_signups"),
            "sql": f"""
SELECT g.name                          AS group_name,
       COUNT(*)                        AS classes,
       SUM(c.signups)                  AS total_signups,
       ROUND(AVG(c.signups), 1)        AS avg_per_class,
       MAX(c.signups)                  AS best_class
FROM gym_group g
JOIN (SELECT a.activity_id, a.group_id, COUNT(r.user_id) AS signups
      FROM activity a LEFT JOIN registration r ON r.activity_id = a.activity_id
      GROUP BY a.activity_id) c ON c.group_id = g.group_id
WHERE {MY_GROUPS}
GROUP BY g.name
ORDER BY total_signups DESC;""",
        },
        {
            "title": "How full my classes are",
            "about": "Percent of spots taken (sign-ups / capacity) for each group's classes.",
            "aggs": "AVG, MIN, MAX, SUM",
            "chart": ("group_name", "avg_percent_full"),
            "sql": f"""
SELECT g.name                                    AS group_name,
       ROUND(AVG(100.0 * c.signups / c.capacity), 1)  AS avg_percent_full,
       ROUND(MIN(100.0 * c.signups / c.capacity), 1)  AS emptiest_class,
       ROUND(MAX(100.0 * c.signups / c.capacity), 1)  AS fullest_class,
       SUM(c.capacity)                            AS total_spots
FROM gym_group g
JOIN (SELECT a.activity_id, a.group_id, a.capacity, COUNT(r.user_id) AS signups
      FROM activity a LEFT JOIN registration r ON r.activity_id = a.activity_id
      GROUP BY a.activity_id) c ON c.group_id = g.group_id
WHERE {MY_GROUPS}
GROUP BY g.name
ORDER BY avg_percent_full DESC;""",
        },
        {
            "title": "Classes by gym",
            "about": "Where my classes are held, how many spots and how long they run.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": ("gym", "classes"),
            "sql": f"""
SELECT l.name                                                       AS gym,
       COUNT(*)                                                     AS classes,
       SUM(a.capacity)                                              AS total_spots,
       ROUND(AVG(EXTRACT(EPOCH FROM a.end_time - a.start_time) / 60)) AS avg_minutes,
       MIN(a.start_time)::date                                      AS first_class,
       MAX(a.start_time)::date                                      AS last_class
FROM activity a
JOIN gym_group g ON g.group_id = a.group_id
JOIN location l  ON l.location_id = a.location_id
WHERE {MY_GROUPS}
GROUP BY l.name
ORDER BY classes DESC;""",
        },
        {
            "title": "How active my group members are",
            "about": "Gym visits made by the members of each group.",
            "aggs": "COUNT, SUM, AVG, MAX",
            "chart": ("group_name", "avg_visits_per_member"),
            "sql": f"""
SELECT g.name                         AS group_name,
       COUNT(*)                       AS members,
       SUM(v.visits)                  AS total_visits,
       ROUND(AVG(v.visits), 1)        AS avg_visits_per_member,
       MAX(v.visits)                  AS most_visits
FROM gym_group g
JOIN gym_group_membership m ON m.group_id = g.group_id
JOIN (SELECT u.user_id, COUNT(s.session_id) AS visits
      FROM gym_user u LEFT JOIN session s ON s.user_id = u.user_id
      GROUP BY u.user_id) v ON v.user_id = m.user_id
WHERE {MY_GROUPS}
GROUP BY g.name
ORDER BY avg_visits_per_member DESC;""",
        },
    ],

    # ---------------------------------------------------- staff / managers
    "staff": [
        {
            "title": "Overall statistics",
            "about": "One-line summary of the whole gym system.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": None,
            "sql": f"""
SELECT (SELECT COUNT(*) FROM gym_user)                                   AS users,
       (SELECT COUNT(*) FROM location)                                   AS gyms,
       (SELECT SUM(capacity) FROM location)                              AS total_capacity,
       (SELECT COUNT(*) FROM session)                                    AS visits,
       (SELECT ROUND(AVG({MIN})) FROM session s)                         AS avg_visit_minutes,
       (SELECT SUM(price) FROM subscription)                             AS total_revenue,
       (SELECT MIN(date_joined) FROM gym_user)                           AS first_signup,
       (SELECT MAX(date_joined) FROM gym_user)                           AS latest_signup;""",
        },
        {
            "title": "Revenue by membership plan",
            "about": "How many of each plan were sold and how much money they brought in.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": ("plan", "revenue"),
            "sql": """
SELECT subscription_type       AS plan,
       COUNT(*)                AS sold,
       SUM(price)              AS revenue,
       ROUND(AVG(price), 2)    AS avg_price,
       MIN(price)              AS min_price,
       MAX(price)              AS max_price
FROM subscription
GROUP BY subscription_type
ORDER BY revenue DESC;""",
        },
        {
            "title": "Revenue by month",
            "about": "New memberships and money made each month they started.",
            "aggs": "COUNT, SUM, AVG",
            "chart": ("month", "revenue"),
            "sql": """
SELECT to_char(date_trunc('month', start_date), 'YYYY-MM') AS month,
       COUNT(*)                AS new_plans,
       SUM(price)              AS revenue,
       ROUND(AVG(price), 2)    AS avg_price
FROM subscription
GROUP BY 1
ORDER BY 1;""",
        },
        {
            "title": "Gym usage by location",
            "about": "Visits and time spent at each gym.",
            "aggs": "COUNT, SUM, AVG, MIN, MAX",
            "chart": ("gym", "visits"),
            "sql": f"""
SELECT l.name                       AS gym,
       l.capacity,
       COUNT(s.session_id)          AS visits,
       COUNT(DISTINCT s.user_id)    AS different_people,
       ROUND(SUM({MIN}) / 60, 1)    AS total_hours,
       ROUND(AVG({MIN}))            AS avg_minutes,
       ROUND(MIN({MIN}))            AS shortest,
       ROUND(MAX({MIN}))            AS longest
FROM location l
LEFT JOIN session s ON s.location_id = l.location_id
GROUP BY l.location_id, l.name, l.capacity
ORDER BY visits DESC, l.name;""",
        },
        {
            "title": "Busiest hours of the day",
            "about": "Check-ins by the hour they started (helps with staffing).",
            "aggs": "COUNT, AVG, MAX",
            "chart": ("hour", "check_ins"),
            "sql": f"""
SELECT to_char(date_trunc('hour', s.check_in), 'HH12 AM')  AS hour,
       COUNT(*)                     AS check_ins,
       ROUND(AVG({MIN}))            AS avg_minutes,
       ROUND(MAX({MIN}))            AS longest
FROM session s
GROUP BY EXTRACT(HOUR FROM s.check_in), 1
ORDER BY EXTRACT(HOUR FROM s.check_in);""",
        },
        {
            "title": "Users by type",
            "about": "How many members, instructors and staff there are.",
            "aggs": "COUNT, MIN, MAX",
            "chart": ("role", "users"),
            "sql": """
SELECT CASE u.role WHEN 'gym_user' THEN 'Member' WHEN 'instructor' THEN 'Instructor' ELSE 'Staff' END AS role,
       COUNT(*)                      AS users,
       COUNT(l.user_id)              AS can_log_in,
       MIN(u.date_joined)            AS first_joined,
       MAX(u.date_joined)            AS latest_joined
FROM gym_user u
LEFT JOIN user_login l ON l.user_id = u.user_id
GROUP BY u.role
ORDER BY users DESC;""",
        },
        {
            "title": "Membership status",
            "about": "Active, expired and cancelled memberships (old 'active' plans count as expired).",
            "aggs": "COUNT, SUM, AVG",
            "chart": ("status", "memberships"),
            "sql": """
SELECT CASE WHEN status = 'active' AND end_date < CURRENT_DATE THEN 'expired' ELSE status END AS status,
       COUNT(*)                                       AS memberships,
       SUM(price)                                     AS revenue,
       ROUND(AVG(end_date - start_date + 1), 1)       AS avg_length_days
FROM subscription
GROUP BY 1
ORDER BY memberships DESC;""",
        },
        {
            "title": "Top 10 most active members",
            "about": "Members with the most gym visits.",
            "aggs": "COUNT, SUM, AVG, MAX",
            "chart": ("member", "visits"),
            "sql": f"""
SELECT u.first_name || ' ' || u.last_name   AS member,
       COUNT(*)                             AS visits,
       ROUND(SUM({MIN}) / 60, 1)            AS total_hours,
       ROUND(AVG({MIN}))                    AS avg_minutes,
       MAX(s.date)                          AS last_visit
FROM session s JOIN gym_user u ON u.user_id = s.user_id
GROUP BY u.user_id, u.first_name, u.last_name
ORDER BY visits DESC, total_hours DESC
LIMIT 10;""",
        },
    ],
}
