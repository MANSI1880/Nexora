import sys
sys.path.insert(0, 'backend')
import asyncio
import asyncpg
from app.auth.security import hash_password

async def setup():
    conn = await asyncpg.connect('postgresql://user:password@127.0.0.1:5432/nexora_db')
    pw_hash = hash_password('Admin@123456')
    
    # 1. Update adminuser
    await conn.execute("""
        UPDATE users 
        SET hashed_password = $1, role = 'admin', is_active = true 
        WHERE username = 'adminuser'
    """, pw_hash)

    # 2. Insert admin if not exists, else update
    admin = await conn.fetchrow("SELECT * FROM users WHERE username = 'admin'")
    if admin:
        await conn.execute("""
            UPDATE users 
            SET hashed_password = $1, role = 'admin', is_active = true 
            WHERE username = 'admin'
        """, pw_hash)
    else:
        await conn.execute("""
            INSERT INTO users (username, email, hashed_password, role, is_active)
            VALUES ($1, $2, $3, $4, $5)
        """, 'admin', 'admin@nexora.com', pw_hash, 'admin', True)

    # 3. Clear rate limits
    await conn.execute("DELETE FROM rate_limit_counters")

    users = await conn.fetch("SELECT id, username, email, role, is_active FROM users")
    print("Users in DB now:")
    for u in users:
        print(dict(u))
        
    await conn.close()

if __name__ == '__main__':
    asyncio.run(setup())

