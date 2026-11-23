"""Seed script to create or update demo users in the database.

Uses AsyncSessionLocal from app.database.connection to respect DATABASE_URL
from .env.
"""

import asyncio
import os
from pathlib import Path
import sys

# Add backend directory to sys.path so app modules can be imported
backend_dir = Path(__file__).resolve().parent.parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from sqlalchemy import or_, select
from app.auth.security import hash_password
from app.database.connection import AsyncSessionLocal
from app.models.user import User

DEMO_PASSWORD = os.getenv("DEMO_USER_PASSWORD", "NexoraDemo@2026")

DEMO_USERS = [
    {
        "username": "employee",
        "email": "employee@nexora.com",
        "role": "user",
        "is_active": True,
    },
    {
        "username": "it_support",
        "email": "support@nexora.com",
        "role": "it_support",
        "is_active": True,
    },
    {
        "username": "admin",
        "email": "admin@nexora.com",
        "role": "admin",
        "is_active": True,
    },
]


async def seed_users():
    pw_hash = hash_password(DEMO_PASSWORD)
    print("Seeding demo users with password policy compliant credentials...")

    async with AsyncSessionLocal() as session:
        async with session.begin():
            for user_data in DEMO_USERS:
                # Upsert by username or email
                stmt = select(User).where(
                    or_(
                        User.username == user_data["username"],
                        User.email == user_data["email"],
                    )
                )
                result = await session.execute(stmt)
                user = result.scalars().first()

                if user:
                    user.username = user_data["username"]
                    user.email = user_data["email"]
                    user.role = user_data["role"]
                    user.is_active = user_data["is_active"]
                    user.hashed_password = pw_hash
                    print(
                        f"Updated user: {user.username} ({user.email}) -> role:"
                        f" {user.role}"
                    )
                else:
                    new_user = User(
                        username=user_data["username"],
                        email=user_data["email"],
                        role=user_data["role"],
                        is_active=user_data["is_active"],
                        hashed_password=pw_hash,
                    )
                    session.add(new_user)
                    print(
                        f"Created user: {new_user.username}"
                        f" ({new_user.email}) -> role: {new_user.role}"
                    )

        # Verification query in a fresh read transaction
        stmt_all = select(
            User.id, User.username, User.email, User.role, User.is_active
        ).order_by(User.id)
        result_all = await session.execute(stmt_all)
        seeded_users = result_all.fetchall()

        print("\n--- Verified Users in Database ---")
        for u in seeded_users:
            print(
                f"ID {u.id}: username='{u.username}', email='{u.email}',"
                f" role='{u.role}', active={u.is_active}"
            )


if __name__ == "__main__":
    asyncio.run(seed_users())
