-- HokieFit (CS4604 Group 12) - database schema exported from Supabase (PostgreSQL)
-- Tables are listed in an order that respects foreign keys, so this file can be run top to bottom.

CREATE TABLE gym_user (
  user_id uuid DEFAULT gen_random_uuid() NOT NULL,
  first_name character varying(50) NOT NULL,
  last_name character varying(50) NOT NULL,
  email character varying(100) NOT NULL,
  phone_number character varying(20),
  date_joined date DEFAULT CURRENT_DATE NOT NULL,
  role character varying(20) NOT NULL,
  CONSTRAINT gym_user_email_key UNIQUE (email),
  CONSTRAINT gym_user_pkey PRIMARY KEY (user_id),
  CONSTRAINT ck_gym_user_email_nonempty CHECK ((length(btrim((email)::text)) > 0)),
  CONSTRAINT ck_gym_user_first_name_nonempty CHECK ((length(btrim((first_name)::text)) > 0)),
  CONSTRAINT ck_gym_user_last_name_nonempty CHECK ((length(btrim((last_name)::text)) > 0)),
  CONSTRAINT ck_gym_user_role CHECK (((role)::text = ANY ((ARRAY['gym_user'::character varying, 'instructor'::character varying, 'staff'::character varying])::text[])))
);

CREATE TABLE location (
  location_id uuid DEFAULT gen_random_uuid() NOT NULL,
  name character varying(100) NOT NULL,
  address character varying(200) NOT NULL,
  capacity integer NOT NULL,
  CONSTRAINT location_pkey PRIMARY KEY (location_id),
  CONSTRAINT ck_location_capacity CHECK ((capacity > 0))
);

CREATE TABLE location_hours (
  location_id uuid NOT NULL,
  day_of_week character varying(6) NOT NULL,
  open_time time without time zone,
  close_time time without time zone,
  is_closed boolean DEFAULT false NOT NULL,
  CONSTRAINT location_hours_pkey PRIMARY KEY (location_id, day_of_week),
  CONSTRAINT fk_location_hours_location FOREIGN KEY (location_id) REFERENCES location(location_id) ON DELETE CASCADE,
  CONSTRAINT ck_location_hours_day CHECK (((day_of_week)::text = ANY ((ARRAY['mon'::character varying, 'tue'::character varying, 'wed'::character varying, 'thu'::character varying, 'fri'::character varying, 'sat'::character varying, 'sun'::character varying])::text[]))),
  CONSTRAINT ck_location_hours_times CHECK ((((is_closed = true) AND (open_time IS NULL) AND (close_time IS NULL)) OR ((is_closed = false) AND (open_time IS NOT NULL) AND (close_time IS NOT NULL) AND (close_time > open_time))))
);

CREATE TABLE gym_group (
  group_id uuid DEFAULT gen_random_uuid() NOT NULL,
  instructor_id uuid NOT NULL,
  name character varying(100) NOT NULL,
  description text,
  start_date date,
  CONSTRAINT gym_group_pkey PRIMARY KEY (group_id),
  CONSTRAINT fk_gym_group_instructor FOREIGN KEY (instructor_id) REFERENCES gym_user(user_id)
);

CREATE TABLE gym_group_membership (
  group_id uuid NOT NULL,
  user_id uuid NOT NULL,
  joined_date date DEFAULT CURRENT_DATE NOT NULL,
  CONSTRAINT gym_group_membership_pkey PRIMARY KEY (group_id, user_id),
  CONSTRAINT fk_membership_group FOREIGN KEY (group_id) REFERENCES gym_group(group_id) ON DELETE CASCADE,
  CONSTRAINT fk_membership_user FOREIGN KEY (user_id) REFERENCES gym_user(user_id) ON DELETE CASCADE
);

CREATE TABLE activity (
  activity_id uuid DEFAULT gen_random_uuid() NOT NULL,
  group_id uuid NOT NULL,
  location_id uuid NOT NULL,
  name character varying(100) NOT NULL,
  description text,
  start_time timestamp without time zone NOT NULL,
  end_time timestamp without time zone NOT NULL,
  capacity integer NOT NULL,
  CONSTRAINT activity_pkey PRIMARY KEY (activity_id),
  CONSTRAINT fk_activity_group FOREIGN KEY (group_id) REFERENCES gym_group(group_id),
  CONSTRAINT fk_activity_location FOREIGN KEY (location_id) REFERENCES location(location_id),
  CONSTRAINT ck_activity_capacity CHECK ((capacity > 0)),
  CONSTRAINT ck_activity_time CHECK ((end_time > start_time))
);

CREATE TABLE registration (
  user_id uuid NOT NULL,
  activity_id uuid NOT NULL,
  registration_date date DEFAULT CURRENT_DATE NOT NULL,
  CONSTRAINT registration_pkey PRIMARY KEY (user_id, activity_id),
  CONSTRAINT fk_registration_activity FOREIGN KEY (activity_id) REFERENCES activity(activity_id) ON DELETE CASCADE,
  CONSTRAINT fk_registration_user FOREIGN KEY (user_id) REFERENCES gym_user(user_id) ON DELETE CASCADE
);

CREATE TABLE subscription (
  subscription_id uuid DEFAULT gen_random_uuid() NOT NULL,
  user_id uuid NOT NULL,
  subscription_type character varying(20) NOT NULL,
  start_date date NOT NULL,
  end_date date NOT NULL,
  status character varying(20) NOT NULL,
  price numeric(5,2) NOT NULL,
  CONSTRAINT subscription_pkey PRIMARY KEY (subscription_id),
  CONSTRAINT fk_subscription_user FOREIGN KEY (user_id) REFERENCES gym_user(user_id),
  CONSTRAINT ck_subscription_dates CHECK ((end_date >= start_date)),
  CONSTRAINT ck_subscription_price CHECK ((price >= (0)::numeric)),
  CONSTRAINT ck_subscription_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'expired'::character varying, 'cancelled'::character varying])::text[]))),
  CONSTRAINT ck_subscription_type CHECK (((subscription_type)::text = ANY ((ARRAY['daily'::character varying, 'monthly'::character varying, 'student'::character varying, 'staff'::character varying])::text[])))
);

CREATE TABLE session (
  session_id uuid DEFAULT gen_random_uuid() NOT NULL,
  user_id uuid NOT NULL,
  location_id uuid NOT NULL,
  date date DEFAULT CURRENT_DATE NOT NULL,
  check_in timestamp without time zone NOT NULL,
  check_out timestamp without time zone,
  is_active boolean DEFAULT true NOT NULL,
  duration interval GENERATED ALWAYS AS ((check_out - check_in)) STORED,
  CONSTRAINT session_pkey PRIMARY KEY (session_id),
  CONSTRAINT fk_session_location FOREIGN KEY (location_id) REFERENCES location(location_id),
  CONSTRAINT fk_session_user FOREIGN KEY (user_id) REFERENCES gym_user(user_id),
  CONSTRAINT ck_session_active_status CHECK ((((is_active = true) AND (check_out IS NULL)) OR ((is_active = false) AND (check_out IS NOT NULL)))),
  CONSTRAINT ck_session_checkout_after_checkin CHECK (((check_out IS NULL) OR (check_out > check_in))),
  CONSTRAINT ck_session_date_matches_checkin CHECK ((date = (check_in)::date))
);

CREATE TABLE user_login (
  user_id uuid NOT NULL,
  password_hash text NOT NULL,
  last_login_at timestamp with time zone,
  created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
  updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
  CONSTRAINT user_login_pkey PRIMARY KEY (user_id),
  CONSTRAINT fk_user_login_gym_user FOREIGN KEY (user_id) REFERENCES gym_user(user_id) ON DELETE CASCADE
);
