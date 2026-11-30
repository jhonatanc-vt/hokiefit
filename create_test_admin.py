# Creates the FIRST admin (staff) account. Run it once, from this folder:
#     python create_first_admin.py
# It asks for the name, email and password, so no password is written in the code.
# After this, log in to the website and make every other admin from the Admins page.

import getpass

import psycopg
from werkzeug.security import generate_password_hash

from db import get_conn

MIN_PASSWORD_LENGTH = 8


def main():
    first_name = input("First name: ").strip()
    last_name = input("Last name: ").strip()
    email = input("Email (this is the username): ").strip().lower()
    password = getpass.getpass(f"Password (at least {MIN_PASSWORD_LENGTH} characters): ")
    if password != getpass.getpass("Type the password again: "):
        print("Passwords do not match. Nothing was created.")
        return
    if not (first_name and last_name and email) or len(password) < MIN_PASSWORD_LENGTH:
        print("Name and email are required and the password must be at least 8 characters.")
        return

    try:
        # One transaction: the user and their login are created together or not at all
        with get_conn() as conn:
            user_id = conn.execute(
                "INSERT INTO gym_user (first_name, last_name, email, role) "
                "VALUES (%s, %s, %s, 'staff') RETURNING user_id",
                (first_name, last_name, email),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO user_login (user_id, password_hash) VALUES (%s, %s)",
                (user_id, generate_password_hash(password)),  # stored hashed, never as plain text
            )
    except psycopg.errors.UniqueViolation:
        print(f"A user with email {email} already exists; nothing was created.")
        return
    print(f"Created admin {email}. Log in at http://127.0.0.1:5000 and change the password any time.")


if __name__ == "__main__":
    main()
