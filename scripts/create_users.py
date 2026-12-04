"""Seed script to create or update demo users in the database."""

import asyncio
import os
from pathlib import Path
import sys

backend_dir = Path(__file__).resolve().parent.parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from sqlalchemy import or_, select
from app.auth.security import hash_password
from app.database.connection import AsyncSessionLocal
from app.models.user import User

DEMO_PASSWORD = os.getenv("DEMO_USER_PASSWORD", "NexoraDemo@2026")

DEMO_USERS = [
    *[
        {
            "username": f"user{i:04d}",
            "email": f"user{i:04d}@gla.ac.in",
            "role": "it_support" if i >= 9 else "user",
            "is_active": True,
        }
        for i in range(1, 11)
    ],
    {
        "username": "admin0001",
        "email": "admin0001@gla.ac.in",
        "role": "admin",
        "is_active": True,
    },
]


async def seed_users():
    pw_hash = hash_password(DEMO_PASSWORD)
    async with AsyncSessionLocal() as session:
        async with session.begin():
            for user_data in DEMO_USERS:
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
                else:
                    session.add(
                        User(
                            username=user_data["username"],
                            email=user_data["email"],
                            role=user_data["role"],
                            is_active=user_data["is_active"],
                            hashed_password=pw_hash,
                        )
                    )

        result_all = await session.execute(select(User).order_by(User.id))
        for u in result_all.scalars().all():
            print(f"ID {u.id}: user_id='{u.username}', email='{u.email}', role='{u.role}'")


if __name__ == "__main__":
    asyncio.run(seed_users())
